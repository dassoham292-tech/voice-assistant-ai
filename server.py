"""Local page for the voice assistant. Keys stay in .env on this machine.

Run: python server.py
Open: http://127.0.0.1:8765
"""

import base64
import json
import re
import threading
from http import HTTPStatus
from collections import OrderedDict
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import voice_assistant as va

HOST = "127.0.0.1"
PORT = 8765
_HERE = Path(__file__).parent
PAGE = next((p for p in (_HERE / "index.html", _HERE / "web" / "index.html") if p.exists()), _HERE / "index.html")
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
MAX_AUDIO = 8_000_000
MAX_SESSIONS = 100
SESSIONS = OrderedDict()
SESSION_LOCKS = {}
LOCK = threading.Lock()


def session_lock(session_id):
    with LOCK:
        lock = SESSION_LOCKS.get(session_id)
        if lock is None:
            lock = threading.Lock()
            SESSION_LOCKS[session_id] = lock
        return lock


def session_messages(session_id):
    with LOCK:
        messages = SESSIONS.get(session_id)
        if messages is None:
            messages = [{"role": "system", "content": va.SYSTEM}]
            SESSIONS[session_id] = messages
        else:
            SESSIONS.move_to_end(session_id)
        while len(SESSIONS) > MAX_SESSIONS:
            evicted_id, _ = SESSIONS.popitem(last=False)
            lock = SESSION_LOCKS.get(evicted_id)
            if lock is not None and not lock.locked():
                SESSION_LOCKS.pop(evicted_id, None)
        return messages


def drop_session(session_id):
    with LOCK:
        SESSIONS.pop(session_id, None)
        lock = SESSION_LOCKS.get(session_id)
        if lock is not None and not lock.locked():
            SESSION_LOCKS.pop(session_id, None)


def public_turns(session_id):
    with LOCK:
        messages = list(SESSIONS.get(session_id) or [])
    return [{"role": m["role"], "content": m["content"]} for m in messages if m["role"] != "system"]


def take_turn(session_id, audio, mime):
    el_key = va.env("ELEVENLABS_API_KEY", "")
    llm_key = va.env("GEMINI_API_KEY", "")
    if not el_key or not llm_key:
        raise va.ApiError("Missing API key in .env.", 401)
    voice = va.env("ELEVENLABS_VOICE_ID", "JBFqnCBsd6RMkjVDRZzb")
    kind = mime.split(";", 1)[0].strip().lower() or "application/octet-stream"
    ext = {"audio/webm": "webm", "audio/wav": "wav", "audio/mpeg": "mp3", "audio/mp4": "mp4", "audio/ogg": "ogg"}.get(kind, "webm")
    heard = va.transcribe_audio(audio, el_key, f"speech.{ext}", kind)
    if not heard:
        return {"transcript": "", "reply": "", "audio": None}
    with session_lock(session_id):
        if va.is_quit(heard):
            reply = "Goodbye."
            drop_session(session_id)
            spoken = base64.b64encode(va.synthesize(reply, el_key, voice, "mp3_22050_32")).decode()
            return {"transcript": heard, "reply": reply, "audio": spoken, "ended": True}
        messages = session_messages(session_id)
        with LOCK:
            history = list(messages)
        reply = va.complete(history + [{"role": "user", "content": heard}], llm_key)
        with LOCK:
            if SESSIONS.get(session_id) is not messages:
                # conversation was cleared while this turn was running
                return {"transcript": heard, "reply": "", "audio": None, "cleared": True}
            messages.append({"role": "user", "content": heard})
            messages.append({"role": "assistant", "content": reply})
            del messages[1:-10]
    spoken = base64.b64encode(va.synthesize(reply, el_key, voice, "mp3_22050_32")).decode()
    return {"transcript": heard, "reply": reply, "audio": spoken}


def make_handler():
    """Built only for local runs (python server.py). Kept out of module scope so
    Vercel's Python runtime sees just the WSGI `app` below, not an http.server class."""
    from http.server import BaseHTTPRequestHandler

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            print(f"{self.address_string()} {fmt % args}")
        def _host_ok(self):
            if self.headers.get("Host", "") in ALLOWED_HOSTS:
                return True
            self._json(403, {"error": "Forbidden host."})
            return False
        def do_GET(self):
            if not self._host_ok():
                return
            path, query = self._url()
            if path == "/":
                body = PAGE.read_bytes()
                self._bytes(200, "text/html; charset=utf-8", body)
                return
            if path == "/api/session":
                session_id = self._session(query)
                if not session_id:
                    self._json(400, {"error": "Missing session."})
                    return
                self._json(200, {"turns": public_turns(session_id)})
                return
            self._json(404, {"error": "Not found."})

        def do_DELETE(self):
            if not self._host_ok():
                return
            path, query = self._url()
            if path != "/api/session":
                self._json(404, {"error": "Not found."})
                return
            session_id = self._session(query)
            if not session_id:
                self._json(400, {"error": "Missing session."})
                return
            drop_session(session_id)
            self._json(200, {"ok": True})

        def do_POST(self):
            if not self._host_ok():
                return
            path, _ = self._url()
            if path != "/api/turn":
                self._json(404, {"error": "Not found."})
                return
            session_id = self.headers.get("X-Session-Id", "")
            if not re.fullmatch(r"[A-Za-z0-9-]{8,80}", session_id):
                self._json(400, {"error": "Missing session."})
                return
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
            except ValueError:
                self._json(400, {"error": "Invalid Content-Length."})
                return
            if length <= 0 or length > MAX_AUDIO:
                self._json(400, {"error": "Recording was empty or too long."})
                return
            audio = self.rfile.read(length)
            mime = self.headers.get("Content-Type", "audio/webm")
            try:
                self._json(200, take_turn(session_id, audio, mime))
            except va.ApiError as exc:
                print(f"Error: {exc}")
                code = exc.status if exc.status in (401, 403, 429) else 502
                self._json(code, {"error": str(exc)})
            except Exception as exc:
                print(f"Error: {exc}")
                self._json(502, {"error": str(exc)})

        def _url(self):
            parsed = urlparse(self.path)
            return parsed.path, parse_qs(parsed.query)

        def _session(self, query):
            session_id = (query.get("id") or [""])[0]
            if re.fullmatch(r"[A-Za-z0-9-]{8,80}", session_id):
                return session_id
            return ""

        def _json(self, code, payload):
            self._bytes(code, "application/json", json.dumps(payload).encode())

        def _bytes(self, code, content_type, body):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


def app(environ, start_response):
    """WSGI entry point (used by Vercel). Same routes as Handler."""
    method = environ["REQUEST_METHOD"]
    path = environ.get("PATH_INFO", "/")
    query = parse_qs(environ.get("QUERY_STRING", ""))

    def reply(code, content_type, body):
        start_response(
            f"{code} {HTTPStatus(code).phrase}",
            [("Content-Type", content_type), ("Content-Length", str(len(body)))],
        )
        return [body]

    def js(code, payload):
        return reply(code, "application/json", json.dumps(payload).encode())

    def valid_id(value):
        return value if re.fullmatch(r"[A-Za-z0-9-]{8,80}", value or "") else ""

    if method == "GET" and path == "/":
        if not PAGE.exists():
            return js(500, {"error": f"Missing {PAGE.name}"})
        return reply(200, "text/html; charset=utf-8", PAGE.read_bytes())
    if path == "/api/session" and method in ("GET", "DELETE"):
        session_id = valid_id((query.get("id") or [""])[0])
        if not session_id:
            return js(400, {"error": "Missing session."})
        if method == "DELETE":
            drop_session(session_id)
            return js(200, {"ok": True})
        return js(200, {"turns": public_turns(session_id)})
    if path == "/api/turn" and method == "POST":
        session_id = valid_id(environ.get("HTTP_X_SESSION_ID", ""))
        if not session_id:
            return js(400, {"error": "Missing session."})
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_AUDIO:
            return js(400, {"error": "Recording was empty or too long."})
        audio = environ["wsgi.input"].read(length)
        mime = environ.get("CONTENT_TYPE") or "audio/webm"
        try:
            return js(200, take_turn(session_id, audio, mime))
        except va.ApiError as exc:
            print(f"Error: {exc}")
            return js(exc.status if exc.status in (401, 403, 429) else 502, {"error": str(exc)})
        except Exception as exc:
            print(f"Error: {exc}")
            return js(502, {"error": str(exc)})
    return js(404, {"error": "Not found."})


def main():
    va.load_env()
    va.need("ELEVENLABS_API_KEY")
    va.need("GEMINI_API_KEY")
    if not PAGE.exists():
        raise SystemExit(f"Missing {PAGE}")
    from http.server import ThreadingHTTPServer
    httpd = ThreadingHTTPServer((HOST, PORT), make_handler())
    print(f"Voice assistant at http://{HOST}:{PORT}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
