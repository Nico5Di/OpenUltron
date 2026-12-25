#!/usr/bin/env python3
"""Puente OpenUltron -> OpenCode (Becario).

OpenUltron cree que habla con un proveedor OpenAI-compatible (`custom`).
Este puente traduce cada petición a una sesión de `opencode serve` con el
agente `becario` (Qwen local + herramientas + permisos de OpenCode) y
devuelve el texto final. Las herramientas de Ultron no se anuncian al
Becario: él ya tiene las suyas. Los comandos instantáneos de Ultron
(temporizadores, abrir apps...) siguen funcionando antes de llegar aquí.

Solo escucha en 127.0.0.1 y exige la clave local que genera el instalador.
Sin dependencias: solo la librería estándar de Python.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BRIDGE_PORT = int(os.environ.get("BECARIO_BRIDGE_PORT", "8790"))
OPENCODE_URL = os.environ.get("BECARIO_OPENCODE_URL", "http://127.0.0.1:4096").rstrip("/")
AGENT = os.environ.get("BECARIO_AGENT", "becario")
MODEL_NAME = "becario"
STATE_DIR = Path(
    os.environ.get(
        "BECARIO_BRIDGE_STATE",
        str(Path.home() / "IA-local" / "becario-bridge"),
    )
)
CONFIG_PATH = STATE_DIR / "config.json"
SESSION_PATH = STATE_DIR / "session.json"
PILOT_SESSION_PATH = STATE_DIR / "session-pilot.json"
# Ultron corta la lectura a los 20 s sin datos: mandamos keepalives.
KEEPALIVE_SECONDS = 5
# Qwen pensando + herramientas puede tardar; tope generoso.
REPLY_TIMEOUT = int(os.environ.get("BECARIO_BRIDGE_TIMEOUT", "900"))

_lock = threading.Lock()


def load_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def opencode_headers() -> dict:
    headers = {"Content-Type": "application/json"}
    password = load_config().get("opencode_password", "")
    if password:
        token = base64.b64encode(f"opencode:{password}".encode()).decode()
        headers["Authorization"] = f"Basic {token}"
    return headers


def http_json(method: str, url: str, body: dict | None, timeout: float) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=opencode_headers())
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else {}


def get_session(pilot: bool = False) -> str:
    path = PILOT_SESSION_PATH if pilot else SESSION_PATH
    try:
        session_id = json.loads(path.read_text(encoding="utf-8"))["id"]
        http_json("GET", f"{OPENCODE_URL}/api/session/{session_id}", None, 10)
        return session_id
    except Exception:
        pass
    created = http_json(
        "POST",
        f"{OPENCODE_URL}/api/session",
        {"title": "Becario Pilot" if pilot else "Becario vía Ultron", "agent": AGENT},
        30,
    )
    session_id = (created.get("data") or created)["id"]
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"id": session_id}), encoding="utf-8")
    return session_id


def reject_pending_permissions(session_id: str) -> None:
    """Nunca aprobar permisos por voz: se rechazan y el Becario lo explica."""
    try:
        pending = http_json(
            "GET", f"{OPENCODE_URL}/api/session/{session_id}/permission", None, 5
        )
    except Exception:
        return
    items = pending.get("data") if isinstance(pending, dict) else pending
    if not isinstance(items, list):
        return
    for item in items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        try:
            http_json(
                "POST",
                f"{OPENCODE_URL}/api/session/{session_id}/permission/{item['id']}/reply",
                {"decision": "reject"},
                5,
            )
        except Exception:
            continue


def extract_prompt(messages: list[dict]) -> tuple[str, bool]:
    """(prompt, es_pilot). Pilot pasa tal cual: sus comandos son el texto."""
    system = "\n".join(
        m["content"] for m in messages
        if m.get("role") == "system" and isinstance(m.get("content"), str)
    )
    if "Pilot mode" in system:
        last = next(
            (m["content"] for m in reversed(messages)
             if m.get("role") == "user" and isinstance(m.get("content"), str)),
            "",
        )
        return (
            "[Modo Pilot: responde SOLO con los comandos, uno por línea, "
            "sin usar herramientas ni la herramienta hablar.]\n"
            + system + "\n\n" + last,
            True,
        )
    turns = [
        m
        for m in messages
        if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)
    ]
    # Ultron antepone un ejemplo de persona ("Who are you... I am Ultron"):
    # fuera, que el Becario ya sabe quién es.
    turns = [
        m
        for m in turns
        if "Who are you, and are you Nemotron" not in m["content"]
        and not m["content"].startswith("I am Ultron,")
    ]
    if not turns:
        return "", False
    last = turns[-1]["content"].strip()
    context = turns[-7:-1]
    parts = [
        "[Conversación por voz a través de Ultron. Responde en español de España, "
        "breve y para ser escuchado: nada de markdown, listas ni código salvo que "
        "te lo pidan expresamente. No uses la herramienta hablar: tu respuesta ya "
        "se lee en voz alta con tu voz. Si una acción necesita un permiso que no "
        "puedes obtener por voz, dilo y propón hacerla desde OpenCode.]"
    ]
    if context:
        parts.append("Contexto reciente:")
        for m in context:
            who = "Nico" if m["role"] == "user" else "Tú"
            parts.append(f"{who}: {m['content'].strip()[:500]}")
    parts.append(f"Nico: {last}")
    return "\n".join(parts), False


def clean_reply(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", " ", text, flags=re.S)
    return re.sub(r"\s+", " ", text).strip()


def extract_reply(message: dict, raw: bool = False) -> tuple[str, bool]:
    """Texto final del asistente y si ya sonó por la herramienta hablar."""
    content = message.get("content") or message.get("parts") or []
    texts = [
        item.get("text", "")
        for item in content
        if isinstance(item, dict) and item.get("type") == "text"
    ]
    if raw:  # Pilot: una orden por línea, sin aplastar
        joined = "\n".join(texts)
        joined = re.sub(r"<think>.*?</think>", " ", joined, flags=re.S)
        lines = [ln.strip().strip("`") for ln in joined.splitlines()]
        cmds = [ln for ln in lines if re.match(
            r"(open|click|point|type|press|scroll|wait|say|done)\b", ln, re.I)]
        return "\n".join(cmds), True
    reply = clean_reply(" ".join(texts))
    spoken = ""
    for item in content:
        if not isinstance(item, dict) or item.get("type") != "tool":
            continue
        if (item.get("name") or item.get("tool")) != "hablar":
            continue
        state = item.get("state") or {}
        tool_input = state.get("input") or item.get("input") or {}
        if isinstance(tool_input, dict):
            spoken = clean_reply(
                str(tool_input.get("texto") or tool_input.get("text") or "")
            )
    if reply:
        return reply, bool(spoken)
    return spoken, bool(spoken)


def log_debug(message: dict) -> None:
    """Resumen del mensaje de OpenCode para diagnosticar sin secretos."""
    try:
        content = message.get("content") or message.get("parts") or []
        summary = []
        for item in content:
            if not isinstance(item, dict):
                continue
            entry = {"type": item.get("type")}
            if item.get("type") == "tool":
                entry["tool"] = item.get("name") or item.get("tool")
                entry["status"] = (item.get("state") or {}).get("status")
            if isinstance(item.get("text"), str):
                entry["text_len"] = len(item["text"])
            summary.append(entry)
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with (STATE_DIR / "bridge-debug.log").open("a", encoding="utf-8") as log:
            log.write(
                json.dumps(
                    {
                        "at": int(time.time()),
                        "finish": message.get("finish"),
                        "error": str(message.get("error"))[:300]
                        if message.get("error")
                        else None,
                        "content": summary,
                    }
                )
                + "\n"
            )
    except Exception:
        pass


def log_error(exc: Exception) -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with (STATE_DIR / "bridge-debug.log").open("a", encoding="utf-8") as log:
            log.write(
                json.dumps(
                    {"at": int(time.time()), "bridge_error": f"{type(exc).__name__}: {exc}"[:500]}
                )
                + "\n"
            )
    except Exception:
        pass


def speak_dave(text: str) -> None:
    """Lee la respuesta con Dave (Pocket TTS local), en trozos cortos.

    Solo en Windows y solo si el servidor de voz responde; si falla, la
    respuesta sigue en texto y Ultron puede leerla con su voz del navegador
    cambiando el motor en ajustes.
    """
    if sys.platform != "win32" or os.environ.get("BECARIO_BRIDGE_MUTE"):
        return
    clean = re.sub(r"[*_`#>]|https?://\S+", " ", text)
    clean = re.sub(r"\s+", " ", clean).strip()[:320]
    if not clean:
        return
    sentences = re.findall(r"[^.!?…]+[.!?…]+|[^.!?…]+$", clean)
    chunks: list[str] = []
    for sentence in sentences:
        sentence = sentence.strip()
        while len(sentence) > 60:
            cut = sentence.rfind(",", 0, 60)
            cut = cut + 1 if cut > 20 else 60
            chunks.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if sentence:
            chunks.append(sentence)
    voice_url = os.environ.get("BECARIO_VOICE_URL", "http://127.0.0.1:8765/tts")
    for chunk in chunks:
        audio = b""
        for _ in range(3):  # Pocket TTS a veces corta: regenerar y quedarse el largo
            boundary = f"----becario{uuid.uuid4().hex}"
            body = (
                f"--{boundary}\r\nContent-Disposition: form-data; "
                f'name="text"\r\n\r\n{chunk}\r\n--{boundary}--\r\n'
            ).encode()
            req = urllib.request.Request(
                voice_url,
                data=body,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            )
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    got = resp.read()
            except Exception:
                return
            if len(got) > len(audio):
                audio = got
            if (len(audio) - 44) / 48000 >= len(chunk.replace(" ", "")) / 22:
                break
        if len(audio) < 100:
            return
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp.write(audio)
            wav = tmp.name
        script = (
            "Add-Type -AssemblyName PresentationCore; "
            "$p = New-Object System.Windows.Media.MediaPlayer; "
            f"$p.Open([Uri]'{wav}'); "
            "$d = [DateTime]::UtcNow.AddSeconds(5); "
            "while (-not $p.NaturalDuration.HasTimeSpan -and "
            "[DateTime]::UtcNow -lt $d) { Start-Sleep -Milliseconds 50 }; "
            "$p.Play(); "
            "if ($p.NaturalDuration.HasTimeSpan) { Start-Sleep -Milliseconds "
            "([Math]::Ceiling($p.NaturalDuration.TimeSpan.TotalMilliseconds) + 300) } "
            "else { Start-Sleep -Seconds 10 }; $p.Close()"
        )
        try:
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy",
                 "Bypass", "-Command", script],
                timeout=60,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            return
        finally:
            try:
                os.unlink(wav)
            except OSError:
                pass


def latest_assistant(session_id: str) -> dict:
    data = http_json(
        "GET",
        f"{OPENCODE_URL}/api/session/{session_id}/message?type=assistant&limit=5&order=desc",
        None,
        15,
    )
    items = data.get("data") if isinstance(data, dict) else data
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and item.get("type") == "assistant":
                return item
    return {}


def ask_becario(prompt: str, pilot: bool = False) -> str:
    try:
        session_id = get_session(pilot)
        previous_id = latest_assistant(session_id).get("id")
        http_json(
            "POST",
            f"{OPENCODE_URL}/api/session/{session_id}/prompt",
            {"text": prompt},
            30,
        )
    except Exception as exc:  # noqa: BLE001 - se devuelve como texto
        log_error(exc)
        reply = (
            "No he podido hablar con OpenCode, jefe. Comprueba que el Becario "
            "está arrancado y vuelve a intentarlo."
        )
        if not pilot:
            speak_dave(reply)
        return (
            'say "No he podido hablar con OpenCode, jefe."\ndone "Sin conexión con el Becario."'
            if pilot else reply
        )

    result: dict = {}

    def run() -> None:
        try:
            http_json(
                "POST",
                f"{OPENCODE_URL}/api/experimental/session/{session_id}/wait",
                {},
                REPLY_TIMEOUT,
            )
        except Exception as exc:  # noqa: BLE001
            result["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    deadline = time.time() + REPLY_TIMEOUT
    while worker.is_alive() and time.time() < deadline:
        reject_pending_permissions(session_id)
        worker.join(timeout=2)
    if worker.is_alive():
        try:
            http_json(
                "POST", f"{OPENCODE_URL}/api/session/{session_id}/interrupt", {}, 5
            )
        except Exception:
            pass
        reply = "Me he quedado pensando demasiado, jefe. Inténtalo otra vez o míralo en OpenCode."
        if pilot:
            return 'say "Me he quedado pensando demasiado, jefe."\ndone "Tiempo agotado."'
        speak_dave(reply)
        return reply
    if "error" in result:
        log_error(result["error"])
        reply = (
            "No he podido esperar la respuesta de OpenCode, jefe. "
            "Mira el registro del puente en IA-local, becario-bridge."
        )
        if pilot:
            return 'say "No he podido esperar la respuesta, jefe."\ndone "Error del puente."'
        speak_dave(reply)
        return reply
    try:
        message = latest_assistant(session_id)
        # La espera puede volver justo antes de persistir el mensaje final.
        for _ in range(10):
            if message and message.get("id") != previous_id:
                break
            time.sleep(1)
            message = latest_assistant(session_id)
    except Exception as exc:  # noqa: BLE001
        log_error(exc)
        message = {}
    log_debug(message)
    reply, already_spoken = extract_reply(message, raw=pilot)
    if not reply:
        reply = (
            'say "No sé qué hacer en esta pantalla, jefe."\ndone "Sin comandos."'
            if pilot else
            "Me he quedado sin respuesta que darte, jefe. "
            "Mira el registro del puente en IA-local, becario-bridge."
        )
    if not already_spoken:
        speak_dave(reply)
    return reply


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: ANN001 - firma de la stdlib
        pass

    def _send_json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        expected = load_config().get("bridge_key", "")
        if not expected:
            return True
        return self.headers.get("Authorization", "") == f"Bearer {expected}"

    def do_GET(self) -> None:  # noqa: N802 - firma de la stdlib
        if self.path.rstrip("/") in ("/health", "/v1/health"):
            self._send_json(200, {"ok": True, "model": MODEL_NAME})
        elif self.path.rstrip("/") == "/v1/models":
            self._send_json(
                200,
                {"object": "list", "data": [{"id": MODEL_NAME, "object": "model"}]},
            )
        else:
            self._send_json(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:  # noqa: N802 - firma de la stdlib
        if self.path.rstrip("/") != "/v1/chat/completions":
            self._send_json(404, {"error": {"message": "not found"}})
            return
        if not self._authorized():
            self._send_json(401, {"error": {"message": "bad key"}})
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            request = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            self._send_json(400, {"error": {"message": "bad json"}})
            return
        prompt, pilot = extract_prompt(request.get("messages") or [])
        if request.get("stream"):
            self._stream(prompt, pilot)
        else:
            with _lock:
                reply = ask_becario(prompt, pilot)
            self._send_json(
                200,
                {
                    "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": MODEL_NAME,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": reply},
                            "finish_reason": "stop",
                        }
                    ],
                },
            )

    def _stream(self, prompt: str, pilot: bool = False) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def send(payload: dict) -> None:
            line = f"data: {json.dumps(payload)}\n\n".encode()
            self.wfile.write(f"{len(line):X}\r\n".encode() + line + b"\r\n")
            self.wfile.flush()

        result: dict = {}

        def run() -> None:
            with _lock:
                result["reply"] = ask_becario(prompt, pilot)

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        # Ultron ignora los chunks con model="keepalive": son su propio ping.
        while worker.is_alive():
            send({"model": "keepalive", "choices": []})
            worker.join(timeout=KEEPALIVE_SECONDS)
        reply = result.get("reply") or "Me he quedado sin respuesta que darte, jefe."
        send(
            {
                "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": MODEL_NAME,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": reply},
                        "finish_reason": None,
                    }
                ],
            }
        )
        send(
            {
                "model": MODEL_NAME,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
        )
        done = b"data: [DONE]\n\n"
        self.wfile.write(f"{len(done):X}\r\n".encode() + done + b"\r\n0\r\n\r\n")
        self.wfile.flush()


def main() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", BRIDGE_PORT), Handler)
    print(f"Puente Becario en http://127.0.0.1:{BRIDGE_PORT}/v1 -> {OPENCODE_URL}")
    server.serve_forever()


if __name__ == "__main__":
    main()
