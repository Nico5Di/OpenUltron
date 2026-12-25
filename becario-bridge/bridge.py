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


def get_session() -> str:
    try:
        session_id = json.loads(SESSION_PATH.read_text(encoding="utf-8"))["id"]
        http_json("GET", f"{OPENCODE_URL}/session/{session_id}", None, 10)
        return session_id
    except Exception:
        pass
    created = http_json(
        "POST", f"{OPENCODE_URL}/session", {"title": "Becario vía Ultron"}, 30
    )
    session_id = created["id"]
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    SESSION_PATH.write_text(json.dumps({"id": session_id}), encoding="utf-8")
    return session_id


def reject_pending_permissions(session_id: str) -> None:
    """Nunca aprobar permisos por voz: se rechazan y el Becario lo explica."""
    try:
        pending = http_json("GET", f"{OPENCODE_URL}/permission", None, 5)
    except Exception:
        return
    if not isinstance(pending, list):
        return
    for item in pending:
        if not isinstance(item, dict):
            continue
        if item.get("sessionID") not in (None, session_id):
            continue
        request_id = item.get("id")
        if not request_id:
            continue
        for url, body in (
            (f"{OPENCODE_URL}/permission/{request_id}/reply", {"reply": "reject"}),
            (
                f"{OPENCODE_URL}/session/{session_id}/permissions/{request_id}",
                {"response": "reject"},
            ),
        ):
            try:
                http_json("POST", url, body, 5)
                break
            except Exception:
                continue


def extract_prompt(messages: list[dict]) -> str:
    """Último mensaje del usuario + contexto corto, sin el system de Ultron."""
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
        return ""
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
    return "\n".join(parts)


def clean_reply(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", " ", text, flags=re.S)
    return re.sub(r"\s+", " ", text).strip()


def extract_reply(data: dict) -> tuple[str, bool]:
    """Texto final de OpenCode y si ya sonó por la herramienta hablar.

    La identidad del Becario le manda usar `hablar` en cada turno; aunque el
    puente se lo prohíbe en el prompt, a veces lo usa igual y no deja parte
    de texto. En ese caso el texto bueno es el que pasó a la herramienta y
    ya se ha reproducido: no hay que leerlo otra vez.
    """
    parts = data.get("parts") or []
    texts = [
        p.get("text", "")
        for p in parts
        if isinstance(p, dict) and p.get("type") == "text"
    ]
    reply = clean_reply(" ".join(texts))
    spoken = ""
    for part in parts:
        if not isinstance(part, dict) or part.get("type") != "tool":
            continue
        if (part.get("tool") or part.get("name")) != "hablar":
            continue
        state = part.get("state") or {}
        tool_input = state.get("input") or {}
        if isinstance(tool_input, dict):
            spoken = clean_reply(
                str(tool_input.get("texto") or tool_input.get("text") or "")
            )
    if reply:
        return reply, bool(spoken)
    return spoken, bool(spoken)


def log_debug(data: dict) -> None:
    """Resumen de la respuesta de OpenCode para diagnosticar sin secretos."""
    try:
        parts = data.get("parts") or []
        summary = []
        for part in parts:
            if not isinstance(part, dict):
                continue
            item = {"type": part.get("type")}
            if part.get("type") == "tool":
                item["tool"] = part.get("tool") or part.get("name")
                item["status"] = (part.get("state") or {}).get("status")
            if isinstance(part.get("text"), str):
                item["text_len"] = len(part["text"])
            summary.append(item)
        info = data.get("info") or {}
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with (STATE_DIR / "bridge-debug.log").open("a", encoding="utf-8") as log:
            log.write(
                json.dumps(
                    {
                        "at": int(time.time()),
                        "finish": info.get("finish"),
                        "error": str(info.get("error"))[:300] if info.get("error") else None,
                        "parts": summary,
                    }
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


def ask_becario(prompt: str) -> str:
    session_id = get_session()
    result: dict = {}

    def run() -> None:
        try:
            result["data"] = http_json(
                "POST",
                f"{OPENCODE_URL}/session/{session_id}/message",
                {
                    "agent": AGENT,
                    "parts": [{"type": "text", "text": prompt}],
                },
                REPLY_TIMEOUT,
            )
        except Exception as exc:  # noqa: BLE001 - se devuelve como texto
            result["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    deadline = time.time() + REPLY_TIMEOUT
    while worker.is_alive() and time.time() < deadline:
        reject_pending_permissions(session_id)
        worker.join(timeout=2)
    if worker.is_alive():
        try:
            http_json("POST", f"{OPENCODE_URL}/session/{session_id}/abort", {}, 5)
        except Exception:
            pass
        reply = "Me he quedado pensando demasiado, jefe. Inténtalo otra vez o míralo en OpenCode."
        speak_dave(reply)
        return reply
    if "error" in result:
        reply = (
            "No he podido hablar con OpenCode, jefe. Comprueba que el Becario "
            "está arrancado y vuelve a intentarlo."
        )
        speak_dave(reply)
        return reply
    data = result.get("data") or {}
    log_debug(data)
    reply, already_spoken = extract_reply(data)
    if not reply:
        reply = (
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
        prompt = extract_prompt(request.get("messages") or [])
        if request.get("stream"):
            self._stream(prompt)
        else:
            with _lock:
                reply = ask_becario(prompt)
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

    def _stream(self, prompt: str) -> None:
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
                result["reply"] = ask_becario(prompt)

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
