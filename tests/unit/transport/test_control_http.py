from __future__ import annotations

import http.client
import json
import threading
import unittest
from typing import Any

from shadow_ai.agent import AgentState, FakeAgent
from shadow_ai.transport import ControlServer


TOKEN = "test-launch-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class ControlServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.agent = FakeAgent(
            session_id_factory=lambda: "session-1",
            review_id_factory=lambda: "review-1",
        )
        self.server = ControlServer(self.agent, token=TOKEN)
        self.thread = self.server.start_in_thread()
        self.port = self.server.server_port
        self.connections: list[tuple[http.client.HTTPConnection, Any]] = []

    def tearDown(self) -> None:
        for connection, response in self.connections:
            response.close()
            connection.close()
        self.server.stop()
        self.thread.join(timeout=2.0)

    # --------------------------------------------------------------- helpers
    def request(
        self,
        method: str,
        path: str,
        payload: Any = None,
        *,
        token: str | None = TOKEN,
        raw_body: bytes | None = None,
        host: str | None = None,
    ) -> tuple[int, Any, dict[str, str]]:
        body: bytes | None = raw_body
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")

        headers: dict[str, str] = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        if host is not None:
            headers["Host"] = host

        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            data = response.read()
            response_headers = dict(response.getheaders())
            parsed = json.loads(data) if data else None
            return response.status, parsed, response_headers
        finally:
            connection.close()

    def open_sse(self) -> tuple[http.client.HTTPConnection, Any]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.request("GET", "/api/v1/control/events", headers=AUTH)
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(
            response.getheader("Content-Type"), "text/event-stream; charset=utf-8"
        )
        self.connections.append((connection, response))
        return connection, response

    @staticmethod
    def read_sse_event(response: Any) -> dict[str, Any]:
        event: dict[str, Any] = {}
        data_lines: list[str] = []
        while True:
            raw = response.readline()
            if not raw:
                raise EOFError("SSE stream ended before a complete event")
            line = raw.decode("utf-8").rstrip("\r\n")
            if line == "":
                if data_lines or "event" in event:
                    break
                continue
            if line.startswith(":"):
                continue
            field, _, value = line.partition(":")
            value = value.lstrip(" ")
            if field == "event":
                event["event"] = value
            elif field == "data":
                data_lines.append(value)
            elif field == "id":
                event["id"] = value
        event["data"] = json.loads("\n".join(data_lines))
        return event

    # ----------------------------------------------------------------- tests
    def test_foreign_host_header_is_rejected(self) -> None:
        status, body, _ = self.request(
            "GET", "/api/v1/control/status", host="evil.example"
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "forbidden_host")

    def test_health_is_public_and_control_requires_the_launch_token(self) -> None:
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

        status, health, _ = self.request("GET", "/health", token=None)
        self.assertEqual(status, 200)
        self.assertTrue(health["ok"])

        status, error, _ = self.request("GET", "/api/v1/control/status", token=None)
        self.assertEqual(status, 401)
        self.assertEqual(error["error"]["code"], "unauthorized")

        status, error, _ = self.request("GET", "/api/v1/control/status", token="wrong")
        self.assertEqual(status, 401)

        status, body, _ = self.request("GET", "/api/v1/control/status")
        self.assertEqual(status, 200)
        self.assertEqual(body["snapshot"]["state"], "idle")
        self.assertEqual(body["snapshot"]["revision"], 0)

    def test_commands_change_state_and_return_snapshots(self) -> None:
        status, started, _ = self.request(
            "POST",
            "/api/v1/control/commands",
            {"request_id": "r1", "command": "start", "kind": "live"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(started["snapshot"]["state"], "live")
        self.assertEqual(started["snapshot"]["session"]["id"], "session-1")

        for request_id, command, expected in (
            ("r2", "pause", "paused"),
            ("r3", "resume", "live"),
            ("r4", "stop", "stopped"),
            ("r5", "reset", "idle"),
        ):
            status, body, _ = self.request(
                "POST",
                "/api/v1/control/commands",
                {"request_id": request_id, "command": command},
            )
            self.assertEqual(status, 200)
            self.assertEqual(body["snapshot"]["state"], expected)

    def test_duplicate_request_id_is_idempotent(self) -> None:
        payload = {"request_id": "same-request", "command": "start", "kind": "recording"}
        first_status, first, _ = self.request(
            "POST", "/api/v1/control/commands", payload
        )
        second_status, second, _ = self.request(
            "POST", "/api/v1/control/commands", payload
        )

        self.assertEqual(first_status, 200)
        self.assertEqual(second_status, 200)
        self.assertEqual(second, first)

        status, current, _ = self.request("GET", "/api/v1/control/status")
        self.assertEqual(status, 200)
        self.assertEqual(current["snapshot"]["session"]["id"], "session-1")
        self.assertEqual(current["snapshot"]["revision"], 1)

    def test_request_id_cannot_be_reused_for_another_command(self) -> None:
        self.request(
            "POST",
            "/api/v1/control/commands",
            {"request_id": "r1", "command": "start", "kind": "live"},
        )

        status, body, _ = self.request(
            "POST",
            "/api/v1/control/commands",
            {"request_id": "r1", "command": "pause"},
        )

        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "request_id_conflict")
        status, current, _ = self.request("GET", "/api/v1/control/status")
        self.assertEqual(current["snapshot"]["state"], "live")

    def test_second_session_and_local_review_commands_are_rejected(self) -> None:
        self.request(
            "POST",
            "/api/v1/control/commands",
            {"request_id": "r1", "command": "start", "kind": "live"},
        )
        status, body, _ = self.request(
            "POST",
            "/api/v1/control/commands",
            {"request_id": "r2", "command": "start", "kind": "live"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "invalid_state")

        status, body, _ = self.request(
            "POST",
            "/api/v1/control/commands",
            {"request_id": "r3", "command": "confirm", "review_id": "review-1"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "invalid_request")
        self.assertIn("local-only", body["error"]["message"])

    def test_invalid_payloads_do_not_change_state(self) -> None:
        status, body, _ = self.request(
            "POST",
            "/api/v1/control/commands",
            raw_body=b"{not-json",
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "invalid_request")

        for payload in (
            {"command": "start", "kind": "live"},
            {"request_id": "r1", "command": "start"},
            {"request_id": "r2", "command": "start", "kind": "macro"},
            {"request_id": "r3", "command": "take_over"},
        ):
            status, body, _ = self.request(
                "POST", "/api/v1/control/commands", payload
            )
            self.assertEqual(status, 400)
            self.assertEqual(body["error"]["code"], "invalid_request")

        status, current, _ = self.request("GET", "/api/v1/control/status")
        self.assertEqual(current["snapshot"]["state"], "idle")

    def test_unknown_endpoint_and_wrong_method(self) -> None:
        status, body, _ = self.request("GET", "/api/v1/control/nope")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "not_found")

        status, _, headers = self.request(
            "GET", "/api/v1/control/commands"
        )
        self.assertEqual(status, 405)
        self.assertEqual(headers.get("Allow"), "POST")

        status, _, headers = self.request(
            "POST", "/api/v1/control/status", {"request_id": "r1"}
        )
        self.assertEqual(status, 405)
        self.assertEqual(headers.get("Allow"), "GET")

    def test_sse_sends_a_snapshot_and_then_live_events(self) -> None:
        _, response = self.open_sse()

        first = self.read_sse_event(response)
        self.assertEqual(first["event"], "snapshot")
        self.assertEqual(first["id"], "0")
        self.assertEqual(first["data"]["type"], "snapshot")
        self.assertEqual(first["data"]["snapshot"]["state"], "idle")

        status, _, _ = self.request(
            "POST",
            "/api/v1/control/commands",
            {"request_id": "sse-start", "command": "start", "kind": "live"},
        )
        self.assertEqual(status, 200)

        state_event = self.read_sse_event(response)
        self.assertEqual(state_event["event"], "state_changed")
        self.assertEqual(state_event["id"], "1")
        self.assertEqual(state_event["data"]["snapshot"]["state"], "live")

        self.agent.simulate_text("hello")
        text_event = self.read_sse_event(response)
        self.assertEqual(text_event["event"], "text_delta")
        self.assertEqual(text_event["id"], "2")
        self.assertEqual(text_event["data"]["text"], "hello")

        self.agent.simulate_review("Send the form?")
        review_event = self.read_sse_event(response)
        self.assertEqual(review_event["event"], "state_changed")
        self.assertEqual(review_event["data"]["snapshot"]["state"], "reviewing")
        self.assertEqual(
            review_event["data"]["snapshot"]["review"]["summary"], "Send the form?"
        )

        response.close()

    def test_sse_requires_auth(self) -> None:
        status, body, _ = self.request(
            "GET", "/api/v1/control/events", token=None
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["error"]["code"], "unauthorized")

    def test_status_shows_review_state_but_transport_cannot_confirm_it(self) -> None:
        self.agent.start_live()
        self.agent.simulate_review("Approve payment?")

        status, body, _ = self.request("GET", "/api/v1/control/status")
        self.assertEqual(status, 200)
        self.assertEqual(body["snapshot"]["state"], "reviewing")
        self.assertEqual(body["snapshot"]["review"]["id"], "review-1")

        status, error, _ = self.request(
            "POST",
            "/api/v1/control/commands",
            {"request_id": "confirm-1", "command": "confirm"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(error["error"]["code"], "invalid_request")
        status, current, _ = self.request("GET", "/api/v1/control/status")
        self.assertEqual(current["snapshot"]["state"], "reviewing")


if __name__ == "__main__":
    unittest.main()
