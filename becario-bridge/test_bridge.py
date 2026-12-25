"""Prueba del puente con un OpenCode falso: python test_bridge.py"""

import json
import os
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ["BECARIO_BRIDGE_STATE"] = "/tmp/becario-bridge-test"
os.environ["BECARIO_BRIDGE_MUTE"] = "1"


class FakeOpenCode(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._json([] if self.path == "/permission" else {"id": "ses_test"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/session":
            self._json({"id": "ses_test"})
        elif self.path.endswith("/message"):
            assert body["agent"] == "becario", body
            assert "pon un temporizador" in body["parts"][0]["text"]
            time.sleep(6)  # fuerza al menos un keepalive
            self._json(
                {
                    "parts": [
                        {"type": "reasoning", "text": "pensando..."},
                        {"type": "text", "text": "Hecho, jefe. Temporizador puesto."},
                    ]
                }
            )
        else:
            self._json({})


fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeOpenCode)
threading.Thread(target=fake.serve_forever, daemon=True).start()
os.environ["BECARIO_OPENCODE_URL"] = f"http://127.0.0.1:{fake.server_address[1]}"

import bridge  # noqa: E402

bridge.OPENCODE_URL = os.environ["BECARIO_OPENCODE_URL"]
server = ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_address[1]}"

payload = {
    "model": "becario",
    "stream": True,
    "tools": [{"type": "function", "function": {"name": "timer"}}],
    "messages": [
        {"role": "system", "content": "You are Ultron..."},
        {"role": "user", "content": "Who are you, and are you Nemotron or made by NVIDIA?"},
        {"role": "assistant", "content": "I am Ultron, sir, an Artificial Intelligence..."},
        {"role": "user", "content": "pon un temporizador de cinco minutos"},
    ],
}
req = urllib.request.Request(
    f"{base}/v1/chat/completions",
    data=json.dumps(payload).encode(),
    headers={"Content-Type": "application/json"},
)
with urllib.request.urlopen(req, timeout=30) as resp:
    body = resp.read().decode()
assert "keepalive" in body, body
assert "Temporizador puesto" in body, body
assert "pensando" not in body, body
assert "[DONE]" in body, body
print("OK: stream con keepalive, respuesta del Becario, sin razonamiento")
