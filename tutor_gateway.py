"""Serve the local English tutor through a limited OpenAI-compatible endpoint."""

import argparse
import http.client
import json
import secrets
import sys
import threading
from collections import deque
from contextlib import closing
from http import HTTPStatus
from pathlib import Path
from tutor_phrase import prepare_phrase, render_phrase


MODELS = ("english-tutor:3b", "english-tutor:2b", "english-tutor:4b")
CHAT_PATH = "/v1/chat/completions"
OLLAMA_PORT = 11435
MAX_BODY = 512 * 1024
MAX_ACTIVE_CHATS = 3
MAX_WAITING_CHATS = 6
QUEUE_WAIT_SECONDS = 20
# Keep workers available for health, authentication and immediate overload responses.
HTTP_WORKERS = MAX_ACTIVE_CHATS + MAX_WAITING_CHATS + 3
COMMON_HEADERS = [
    ("Access-Control-Allow-Origin", "*"),
    ("Access-Control-Expose-Headers", "Retry-After"),
    ("Cache-Control", "no-store"),
    ("X-Content-Type-Options", "nosniff"),
]
CHAT_PARAMETERS = (
    "temperature", "top_p", "frequency_penalty", "presence_penalty", "seed",
    "stop", "stream", "stream_options", "response_format", "reasoning_effort",
)


class ChatSlots:
    """Bound running and waiting completions and admit waiters in arrival order."""

    def __init__(self, active_limit, waiting_limit, wait_seconds):
        self.active_limit = active_limit
        self.waiting_limit = waiting_limit
        self.wait_seconds = wait_seconds
        self._active = 0
        self._waiting = deque()
        self._changed = threading.Condition()

    def acquire(self):
        with self._changed:
            if self._active < self.active_limit and not self._waiting:
                self._active += 1
                return True
            if len(self._waiting) >= self.waiting_limit:
                return False
            ticket = object()
            self._waiting.append(ticket)
            try:
                def ready():
                    return self._waiting[0] is ticket and self._active < self.active_limit

                if not self._changed.wait_for(ready, timeout=self.wait_seconds):
                    return False
                self._active += 1
                return True
            finally:
                self._waiting.remove(ticket)
                self._changed.notify_all()

    def release(self):
        with self._changed:
            self._active -= 1
            self._changed.notify_all()


CHAT_SLOTS = ChatSlots(MAX_ACTIVE_CHATS, MAX_WAITING_CHATS, QUEUE_WAIT_SECONDS)


def json_response(start_response, status, data, extra=()):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    headers = [("Content-Type", "application/json; charset=utf-8"), ("Content-Length", str(len(body)))]
    start_response(f"{status} {HTTPStatus(status).phrase}", [*headers, *COMMON_HEADERS, *extra])
    return [body]


def error(start_response, status, message, extra=()):
    category = {
        401: "authentication_error", 404: "not_found_error", 429: "rate_limit_error",
        502: "api_error", 504: "api_error",
    }.get(status, "invalid_request_error")
    return json_response(start_response, status, {"error": {"type": category, "message": message}}, extra)


def plain_message(message):
    if not isinstance(message, dict) or message.get("role") not in ("system", "developer", "user", "assistant"):
        raise ValueError("Each message requires a supported text role.")
    content = message.get("content")
    if isinstance(content, list):
        if not all(isinstance(part, dict) and part.get("type") == "text"
                   and isinstance(part.get("text"), str) for part in content):
            raise ValueError("Only text message parts are supported.")
        content = "\n".join(part["text"] for part in content)
    if not isinstance(content, str):
        raise ValueError("Each message must contain text.")
    role = "system" if message["role"] == "developer" else message["role"]
    return {"role": role, "content": content}


def prepare_chat(data):
    if not isinstance(data, dict) or data.get("model") not in MODELS:
        raise ValueError("Supported tutor models: " + ", ".join(MODELS) + ".")
    if not isinstance(data.get("messages"), list) or not data["messages"]:
        raise ValueError("A non-empty messages array is required.")
    if data.get("tools") or data.get("functions") or data.get("n", 1) != 1:
        raise ValueError("This endpoint supports one text completion per request.")
    if "reasoning_effort" in data and data["reasoning_effort"] not in ("none", "low", "medium", "high"):
        raise ValueError("reasoning_effort must be none, low, medium, or high.")
    payload = {key: data[key] for key in CHAT_PARAMETERS if data.get(key) is not None}
    limit = data.get("max_completion_tokens")
    if limit is None:
        limit = data.get("max_tokens")
    if limit is None:
        limit = 2048
    if type(limit) is not int or limit < 1:
        raise ValueError("The output token limit must be a positive integer.")
    payload["max_tokens"] = min(limit, 8192)
    payload["messages"] = [plain_message(message) for message in data["messages"]]
    payload["model"] = data["model"]
    if payload["model"] == "english-tutor:2b":
        payload.setdefault("reasoning_effort", "none")
    return payload


def chat_response(start_response, payload, phrase=None):
    if not CHAT_SLOTS.acquire():
        yield from error(start_response, 429, "The tutor is busy. Try again shortly.", [("Retry-After", "3")])
        return
    try:
        with closing(http.client.HTTPConnection("127.0.0.1", OLLAMA_PORT, timeout=180)) as connection:
            yield from upstream_response(connection, start_response, payload, phrase)
    except TimeoutError:
        yield from error(start_response, 504, "The local model timed out.")
    except (OSError, http.client.HTTPException):
        yield from error(start_response, 502, "The local model service is unavailable.")
    finally:
        CHAT_SLOTS.release()


def upstream_response(connection, start_response, payload, phrase):
    connection.request("POST", CHAT_PATH, body=payload, headers={"Content-Type": "application/json"})
    with connection.getresponse() as response:
        content_type = response.getheader("Content-Type", "application/json")
        if response.status == 200 and content_type.startswith("text/event-stream"):
            headers = [*COMMON_HEADERS, ("Content-Type", "text/event-stream"), ("X-Accel-Buffering", "no")]
            start_response("200 OK", headers)
            try:
                while chunk := response.read1(16384):
                    yield chunk
            except (OSError, http.client.HTTPException):
                yield b'data: {"error":{"type":"api_error","message":"Ollama stream interrupted."}}\n\n'
            return
        body = response.read()
        if not content_type.startswith("application/json"):
            yield from error(start_response, 502, "The local model returned an unexpected response.")
            return
        if phrase is not None and response.status == 200:
            try:
                result = json.loads(body)
                message = result["choices"][0]["message"]
                message["content"] = render_phrase(phrase, message["content"])
                body = json.dumps(result, ensure_ascii=False).encode("utf-8")
            except (ValueError, KeyError, IndexError, TypeError):
                yield from error(start_response, 502, "The model could not form a phrase from the supplied word bank.")
                return
        headers = [*COMMON_HEADERS, ("Content-Type", "application/json"), ("Content-Length", str(len(body)))]
        start_response(f"{response.status} {HTTPStatus(response.status).phrase}", headers)
        yield body


def make_app(secret):
    def app(environ, start_response):
        path, method = environ["PATH_INFO"], environ["REQUEST_METHOD"]
        routes = {CHAT_PATH: "POST", "/v1/models": "GET", "/health": "GET"}
        if path not in routes:
            return error(start_response, 404, "Unknown API route.")
        if method == "OPTIONS":
            requested_headers = environ.get("HTTP_ACCESS_CONTROL_REQUEST_HEADERS", "Authorization, Content-Type, Accept")
            headers = [
                *COMMON_HEADERS, ("Access-Control-Allow-Methods", f"{routes[path]}, OPTIONS"),
                ("Access-Control-Allow-Headers", requested_headers), ("Access-Control-Max-Age", "600"),
                ("Vary", "Access-Control-Request-Headers"),
            ]
            start_response("204 No Content", headers)
            return []
        if method != routes[path]:
            return error(start_response, 405, "Method not allowed.", [("Allow", f"{routes[path]}, OPTIONS")])
        if path == "/health":
            return json_response(start_response, 200, {"service": "english-tutor-gateway", "status": "ok"})
        scheme, _, token = environ.get("HTTP_AUTHORIZATION", "").partition(" ")
        if scheme.lower() != "bearer" or not secrets.compare_digest(token.encode("utf-8"), secret):
            return error(start_response, 401, "Valid Bearer API key required.", [("WWW-Authenticate", "Bearer")])
        if path == "/v1/models":
            models = [{"id": name, "object": "model", "created": 0, "owned_by": "local"} for name in MODELS]
            return json_response(start_response, 200, {"object": "list", "data": models})
        if environ.get("CONTENT_TYPE", "").split(";")[0].strip().lower() != "application/json":
            return error(start_response, 415, "Use application/json.")
        try:
            size = int(environ.get("CONTENT_LENGTH") or 0)
            if size < 0 or size > MAX_BODY:
                return error(start_response, 413, "Request exceeds the body size limit.")
            payload = prepare_chat(json.loads(environ["wsgi.input"].read(size)))
            phrase = prepare_phrase(payload, environ.get("HTTP_X_LLM_TAG", ""))
            body = json.dumps(payload, allow_nan=False).encode("utf-8")
        except (ValueError, RecursionError) as exc:
            return error(start_response, 400, str(exc))
        return chat_response(start_response, body, phrase)
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key-file", type=Path, required=True)
    args = parser.parse_args()
    secret = args.key_file.read_bytes().strip()
    if len(secret) < 32 or not all(33 <= char <= 126 for char in secret):
        parser.error("The key file must contain an ASCII token of at least 32 characters.")
    sys.path.insert(0, str(Path(__file__).resolve().parent / "runtime" / "gateway"))
    from waitress import serve

    serve(make_app(secret), host="127.0.0.1", port=18435, threads=HTTP_WORKERS, connection_limit=80,
          max_request_body_size=MAX_BODY, max_request_header_size=16384, channel_timeout=210)


if __name__ == "__main__":
    main()
