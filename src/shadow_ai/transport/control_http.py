"""Loopback HTTP + SSE transport for the local control contract.

Only loopback is bound. Every control endpoint requires a per-launch bearer
token. The command endpoint does not expose review confirmation: that remains
a local, trusted-surface operation.
"""

from __future__ import annotations

import hmac
import json
import logging
import queue
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from ..agent import (
    AgentEvent,
    ControlError,
    ControlErrorCode,
    ControlPort,
    SessionKind,
)
from .dto import event_to_sse, snapshot_to_dict

logger = logging.getLogger(__name__)

MAX_BODY_BYTES = 64 * 1024
HEARTBEAT_SECONDS = 15.0
POLL_SECONDS = 0.5
MAX_CACHED_COMMANDS = 512
_MAX_REQUEST_ID = 128
_API_PREFIX = "/api/v1/control"
_COMMANDS = frozenset({"start", "pause", "resume", "stop", "reset"})
_GET_PATHS = frozenset({f"{_API_PREFIX}/status", f"{_API_PREFIX}/events"})
_COMMAND_PATH = f"{_API_PREFIX}/commands"


@dataclass(frozen=True, slots=True)
class _CachedCommand:
    fingerprint: str
    status: int
    body: dict[str, Any]


class _RequestProblem(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class ControlServer(ThreadingHTTPServer):
    """Serves the UI-facing control protocol on 127.0.0.1.

    A new bearer token is generated for each instance. A caller that launches
    the desktop process must pass this token to its trusted WebView surface.
    The command cache makes retries with the same request_id safe; it is
    process-local and deliberately not persisted.
    """

    daemon_threads = True
    allow_reuse_address = True
    block_on_close = False

    def __init__(
        self,
        agent: ControlPort,
        *,
        token: str | None = None,
        port: int = 0,
        max_cached_commands: int = MAX_CACHED_COMMANDS,
    ) -> None:
        if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port <= 65535:
            raise ValueError("port must be an integer between 0 and 65535")
        if max_cached_commands <= 0:
            raise ValueError("max_cached_commands must be positive")
        if token is not None and (not isinstance(token, str) or not token):
            raise ValueError("token must be a non-empty string")

        self.agent = agent
        self.token = token or secrets.token_urlsafe(32)
        self.stop_event = threading.Event()
        self._command_lock = threading.Lock()
        self._commands: OrderedDict[str, _CachedCommand] = OrderedDict()
        self._max_cached_commands = max_cached_commands
        self._thread: threading.Thread | None = None
        super().__init__(("127.0.0.1", port), ControlRequestHandler)
        self.allowed_hosts = frozenset(
            {f"127.0.0.1:{self.server_port}", f"localhost:{self.server_port}"}
        )

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"

    def start_in_thread(self) -> threading.Thread:
        if self._thread is not None:
            raise RuntimeError("control server was already started")
        thread = threading.Thread(
            target=self.serve_forever,
            kwargs={"poll_interval": 0.05},
            name="shadow-control-http",
            daemon=True,
        )
        self._thread = thread
        thread.start()
        return thread

    def stop(self) -> None:
        self.stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self.shutdown()
            self._thread.join(timeout=5.0)
        self.server_close()
        self._thread = None

    # --------------------------------------------------------------- commands
    def execute_command(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        request_id = payload.get("request_id")
        if (
            not isinstance(request_id, str)
            or not request_id.strip()
            or len(request_id) > _MAX_REQUEST_ID
        ):
            return self._problem(400, "invalid_request", "request_id is required")
        if not isinstance(payload.get("command"), str):
            return self._problem(400, "invalid_request", "command is required")
        command = payload["command"]
        if command not in _COMMANDS:
            return self._problem(
                400,
                "invalid_request",
                "unknown command; confirmation is local-only",
                request_id=request_id,
            )

        kind: SessionKind | None = None
        if command == "start":
            raw_kind = payload.get("kind")
            try:
                kind = SessionKind(raw_kind)
            except (TypeError, ValueError):
                return self._problem(
                    400,
                    "invalid_request",
                    "start requires kind: recording, run or live",
                    request_id=request_id,
                )

        fingerprint = self._fingerprint(payload)
        with self._command_lock:
            cached = self._commands.get(request_id)
            if cached is not None:
                if cached.fingerprint != fingerprint:
                    return self._problem(
                        409,
                        "request_id_conflict",
                        "request_id was already used for another command",
                        request_id=request_id,
                        snapshot=self.agent.snapshot(),
                    )
                self._commands.move_to_end(request_id)
                return cached.status, cached.body

            status, body = self._run_command(command, kind, request_id)
            if status != 500:
                self._remember(request_id, fingerprint, status, body)
            return status, body

    def _run_command(
        self,
        command: str,
        kind: SessionKind | None,
        request_id: str,
    ) -> tuple[int, dict[str, Any]]:
        try:
            if command == "start":
                assert kind is not None
                snapshot = self.agent.start(kind)
            elif command == "pause":
                snapshot = self.agent.pause()
            elif command == "resume":
                snapshot = self.agent.resume()
            elif command == "stop":
                snapshot = self.agent.stop()
            elif command == "reset":
                snapshot = self.agent.reset()
            else:  # pragma: no cover - guarded by _COMMANDS
                raise AssertionError(f"unhandled command: {command}")
        except ControlError as error:
            snapshot = self.agent.snapshot()
            status = 400 if error.code is ControlErrorCode.INVALID_REQUEST else 409
            return status, {
                "request_id": request_id,
                "error": {"code": error.code.value, "message": error.message},
                "snapshot": snapshot_to_dict(snapshot),
            }
        except Exception:
            logger.exception("control command %s failed", command)
            return 500, {
                "request_id": request_id,
                "error": {
                    "code": "internal_error",
                    "message": "the agent could not complete the command",
                },
            }

        return 200, {
            "request_id": request_id,
            "snapshot": snapshot_to_dict(snapshot),
        }

    def _remember(
        self,
        request_id: str,
        fingerprint: str,
        status: int,
        body: dict[str, Any],
    ) -> None:
        self._commands[request_id] = _CachedCommand(fingerprint, status, body)
        self._commands.move_to_end(request_id)
        while len(self._commands) > self._max_cached_commands:
            self._commands.popitem(last=False)

    @staticmethod
    def _fingerprint(payload: dict[str, Any]) -> str:
        canonical = {key: value for key, value in payload.items() if key != "request_id"}
        return json.dumps(
            canonical,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )

    @staticmethod
    def _problem(
        status: int,
        code: str,
        message: str,
        *,
        request_id: str | None = None,
        snapshot=None,
    ) -> tuple[int, dict[str, Any]]:
        body: dict[str, Any] = {"error": {"code": code, "message": message}}
        if request_id is not None:
            body["request_id"] = request_id
        if snapshot is not None:
            body["snapshot"] = snapshot_to_dict(snapshot)
        return status, body


class ControlRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ShadowAIControl/0.4"
    server: ControlServer

    def log_message(self, fmt: str, *args: Any) -> None:
        logger.debug("%s %s", self.address_string(), fmt % args)

    # ------------------------------------------------------------------- GET
    def do_GET(self) -> None:
        if not self._check_host():
            return
        path = urlsplit(self.path).path
        if path == "/health":
            self._send_json(
                200,
                {"ok": True, "service": "shadow-ai-control", "api_version": 1},
            )
            return
        if path == _COMMAND_PATH:
            if not self._authorized():
                return
            self._method_not_allowed("POST")
            return
        if path == f"{_API_PREFIX}/status":
            if not self._authorized():
                return
            self._handle_status()
            return
        if path == f"{_API_PREFIX}/events":
            if not self._authorized():
                return
            self._handle_events()
            return
        self._send_error(404, "not_found", "unknown endpoint")

    # ------------------------------------------------------------------ POST
    def do_POST(self) -> None:
        if not self._check_host():
            return
        path = urlsplit(self.path).path
        if path == _COMMAND_PATH:
            if not self._authorized():
                return
            try:
                payload = self._read_json_object()
            except _RequestProblem as problem:
                self._send_error(problem.status, problem.code, problem.message)
                return
            status, body = self.server.execute_command(payload)
            self._send_json(status, body)
            return
        if path in _GET_PATHS or path == "/health":
            if not self._authorized():
                return
            self._method_not_allowed("GET")
            return
        self._send_error(404, "not_found", "unknown endpoint")

    # ---------------------------------------------------------------- helpers
    def _check_host(self) -> bool:
        host = self.headers.get("Host", "").strip().lower()
        if host not in self.server.allowed_hosts:
            self._send_error(
                403,
                "forbidden_host",
                "the Host header is not allowed for this local service",
            )
            return False
        return True

    def _authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        scheme, separator, supplied = header.partition(" ")
        allowed = (
            bool(separator)
            and scheme.lower() == "bearer"
            and bool(supplied.strip())
            and hmac.compare_digest(supplied.strip(), self.server.token)
        )
        if not allowed:
            self._send_error(
                401,
                "unauthorized",
                "missing or invalid bearer token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return allowed

    def _handle_status(self) -> None:
        try:
            snapshot = self.server.agent.snapshot()
        except Exception:
            logger.exception("control status failed")
            self._send_error(500, "internal_error", "the agent could not provide status")
            return
        self._send_json(200, {"snapshot": snapshot_to_dict(snapshot)})

    def _read_json_object(self) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise _RequestProblem(411, "length_required", "Content-Length is required")
        try:
            length = int(raw_length)
        except ValueError:
            raise _RequestProblem(400, "invalid_request", "invalid Content-Length") from None
        if length <= 0:
            raise _RequestProblem(400, "invalid_request", "request body must not be empty")
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            raise _RequestProblem(413, "request_too_large", "request body is too large")
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise _RequestProblem(400, "invalid_request", "body must be valid JSON") from None
        if not isinstance(payload, dict):
            raise _RequestProblem(400, "invalid_request", "body must be a JSON object")
        return payload

    def _method_not_allowed(self, allow: str) -> None:
        self._send_error(
            405,
            "method_not_allowed",
            "method is not allowed for this endpoint",
            headers={"Allow": allow},
        )

    def _send_error(
        self,
        status: int,
        code: str,
        message: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        self._send_json(
            status,
            {"error": {"code": code, "message": message}},
            headers=headers,
        )

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        data = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        # Local control calls are infrequent. Closing each JSON response avoids
        # pushing unread POST bodies and half-used keep-alive sockets into the
        # next request; SSE remains a dedicated streaming connection.
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()

    # ------------------------------------------------------------------- SSE
    def _handle_events(self) -> None:
        subscription: queue.Queue[AgentEvent] = queue.Queue()
        unsubscribe = self.server.agent.subscribe(subscription.put_nowait)
        headers_started = False
        try:
            # Subscribe before taking the snapshot. Any event emitted during
            # that gap is already in the snapshot or in the queue; events with
            # a sequence at or below the snapshot revision are skipped below.
            snapshot = self.server.agent.snapshot()
            self._start_sse()
            headers_started = True
            current_sequence = snapshot.revision
            self._write_sse(
                "snapshot",
                {
                    "type": "snapshot",
                    "sequence": snapshot.revision,
                    "snapshot": snapshot_to_dict(snapshot),
                },
                snapshot.revision,
            )
            last_write = time.monotonic()

            while not self.server.stop_event.is_set():
                try:
                    event = subscription.get(timeout=POLL_SECONDS)
                except queue.Empty:
                    if time.monotonic() - last_write >= HEARTBEAT_SECONDS:
                        self._write_chunk(b": keepalive\n\n")
                        last_write = time.monotonic()
                    continue

                if event.sequence <= current_sequence:
                    continue
                name, data = event_to_sse(event)
                self._write_sse(name, data, event.sequence)
                current_sequence = event.sequence
                last_write = time.monotonic()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            unsubscribe()
            if headers_started:
                try:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
            self.close_connection = True

    def _start_sse(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

    def _write_sse(self, name: str, data: dict[str, Any], event_id: int) -> None:
        message = (
            f"id: {event_id}\n"
            f"event: {name}\n"
            f"data: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"
        )
        self._write_chunk(message.encode("utf-8"))

    def _write_chunk(self, data: bytes) -> None:
        self.wfile.write(f"{len(data):X}\r\n".encode("ascii"))
        self.wfile.write(data)
        self.wfile.write(b"\r\n")
        self.wfile.flush()
