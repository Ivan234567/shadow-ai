import io
import json
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image

from shadow_ai.features.live import LiveRequestError, LiveRequestService
from shadow_ai.features.live import requests as live_requests


def _tiny_png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 6), (24, 72, 120)).save(buffer, format="PNG")
    return buffer.getvalue()


PNG_BYTES = _tiny_png()
DEFAULT_PLAN = {
    "summary": "Открыть Блокнот",
    "steps": ["Нажать «Пуск»", "Ввести «Блокнот»"],
    "clarification": "",
}
FAKE_API_KEY = "sk-fake-secret-123456"


def _plan_json(plan=None) -> str:
    return json.dumps(plan if plan is not None else DEFAULT_PLAN, ensure_ascii=False)


class FakeCapture:
    def __init__(self, png=PNG_BYTES, error=None):
        self.png = png
        self.error = error
        self.calls = []

    def __call__(self, monitor_id=None):
        self.calls.append(monitor_id)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(png=self.png, width=8, height=6)


class FakeProviders:
    def __init__(
        self,
        response=None,
        error=None,
        resolve_error=None,
        on_complete=None,
        api_key=FAKE_API_KEY,
    ):
        self.response = _plan_json() if response is None else response
        self.error = error
        self.resolve_error = resolve_error
        self.on_complete = on_complete
        self.api_key = api_key
        self.resolve_calls = []
        self.calls = []

    def resolve_chain(self, role):
        self.resolve_calls.append(role)
        if self.resolve_error is not None:
            raise self.resolve_error
        profile = SimpleNamespace(
            id="fake", label="Fake", kind="fake", default_model="fake-vision"
        )
        return [
            SimpleNamespace(
                profile=profile, model="fake-vision", api_key=self.api_key
            )
        ]

    def complete(self, role, messages, timeout=120.0, max_tokens=None):
        self.calls.append(
            {
                "role": role,
                "messages": messages,
                "timeout": timeout,
                "max_tokens": max_tokens,
                "thread": threading.current_thread(),
            }
        )
        if self.on_complete is not None:
            self.on_complete()
        if self.error is not None:
            raise self.error
        return self.response, {"total_tokens": 7}


def _stored_record(request_id, workspace_id="ws-a", status="queued", **overrides):
    record = {
        "id": request_id,
        "workspace_id": workspace_id,
        "text": "Запрос",
        "status": status,
        "created_at": "2026-01-01T00:00:00+00:00",
        "created_by": "",
        "monitor_id": None,
        "reply": None,
        "error": "",
    }
    record.update(overrides)
    return record


class LiveRequestServiceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "v2"
        self.providers = FakeProviders()
        self.capture = FakeCapture()

    def _make_service(
        self, providers=None, capture=None, *, start_thread=False, data_root=None
    ):
        return LiveRequestService(
            data_root if data_root is not None else self.root,
            providers if providers is not None else self.providers,
            capture if capture is not None else self.capture,
            start_thread=start_thread,
        )

    def _read_store(self, data_root=None):
        path = (data_root if data_root is not None else self.root) / "live" / "requests.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def _write_store(self, records, data_root=None):
        path = (data_root if data_root is not None else self.root) / "live" / "requests.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")

    def _wait_for_status(self, service, workspace_id, request_id, timeout=5.0):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            for record in service.list(workspace_id):
                if record["id"] == request_id:
                    last = record
                    if record["status"] in ("ready", "failed", "cancelled"):
                        return record
            time.sleep(0.01)
        self.fail(f"Запрос {request_id} не завершился вовремя; последний статус: {last!r}")

    # ------------------------------------------------------------------ submit
    def test_submit_validates_text_and_returns_queued_record(self):
        service = self._make_service()
        for bad in ("", "   \n\t  ", "x" * 2001, None, 123):
            with self.subTest(bad=repr(bad)[:30]):
                with self.assertRaises(LiveRequestError):
                    service.submit("ws", bad)
        self.assertEqual(service.list("ws"), [])
        self.assertFalse((self.root / "live" / "requests.json").exists())

        record = service.submit(
            "ws", "  Открой блокнот  ", created_by="user-1", monitor_id="monitor-1"
        )
        self.assertRegex(record["id"], r"^lr-[0-9a-f]+$")
        self.assertEqual(
            set(record),
            {
                "id", "workspace_id", "text", "status", "created_at",
                "created_by", "monitor_id", "reply", "error",
            },
        )
        self.assertEqual(record["workspace_id"], "ws")
        self.assertEqual(record["text"], "Открой блокнот")
        self.assertEqual(record["status"], "queued")
        self.assertEqual(record["created_by"], "user-1")
        self.assertEqual(record["monitor_id"], "monitor-1")
        self.assertIsNone(record["reply"])
        self.assertEqual(record["error"], "")
        created = datetime.fromisoformat(record["created_at"])
        self.assertIsNotNone(created.tzinfo)
        self.assertEqual(created.utcoffset().total_seconds(), 0)

        on_disk = self._read_store()
        self.assertEqual([item["id"] for item in on_disk], [record["id"]])
        self.assertEqual(on_disk[0]["status"], "queued")

        boundary = service.submit("ws-limit", "x" * 2000)
        self.assertEqual(len(boundary["text"]), 2000)
        self.assertEqual(boundary["status"], "queued")

    def test_success_persists_ready_plan_and_sends_prompt_with_screen(self):
        plan = {
            "summary": "Открыть Блокнот",
            "steps": ["Нажать «Пуск»", "Ввести «Блокнот»"],
            "clarification": "Какой текст ввести?",
        }
        raw = (
            "Вот предварительный план:\n```json\n"
            + json.dumps(plan, ensure_ascii=False)
            + "\n```\nГотово."
        )
        providers = FakeProviders(response=raw)
        capture = FakeCapture(png=PNG_BYTES)
        service = self._make_service(providers, capture)

        queued = service.submit(
            "ws-1", "  Открой Блокнот и напиши привет  ",
            created_by="u1", monitor_id="monitor-1",
        )
        self.assertEqual(queued["status"], "queued")
        self.assertEqual(self._read_store()[0]["status"], "queued")

        final = service.process_now(queued["id"])
        self.assertEqual(final["status"], "ready")
        self.assertEqual(final["error"], "")
        self.assertEqual(final["reply"], plan)
        self.assertEqual(final["created_by"], "u1")
        self.assertEqual(final["monitor_id"], "monitor-1")
        self.assertRegex(final["created_at"], r"\+00:00$")

        self.assertEqual(capture.calls, ["monitor-1"])
        self.assertEqual(len(providers.calls), 1)
        call = providers.calls[0]
        self.assertEqual(call["role"], "vision")
        self.assertIn("vision", providers.resolve_calls)
        self.assertGreater(call["timeout"], 0)
        self.assertIsNotNone(call["max_tokens"])
        messages = call["messages"]
        self.assertEqual(len(messages), 1)
        content = messages[0]["content"]
        self.assertIsInstance(content, list)
        text_parts = [part["text"] for part in content if part["type"] == "text"]
        image_parts = [part for part in content if part["type"] == "image_url"]
        self.assertEqual(len(text_parts), 1)
        self.assertEqual(len(image_parts), 1)
        prompt = text_parts[0]
        self.assertIn("Открой Блокнот и напиши привет", prompt)
        self.assertIn("текущий экран", prompt)
        for phrase in (
            "не выполняй", "не утверждай", "уже выполнены",
            "предварительн", "Live", '"summary"', '"steps"', '"clarification"',
        ):
            self.assertIn(phrase, prompt)
        self.assertTrue(
            image_parts[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
        )

        listed = service.list("ws-1")
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0], final)
        self.assertEqual(service.list("other-workspace"), [])
        on_disk = self._read_store()
        self.assertEqual(len(on_disk), 1)
        self.assertEqual(on_disk[0]["status"], "ready")
        self.assertEqual(on_disk[0]["reply"], plan)
        self.assertEqual(on_disk[0]["error"], "")
        self.assertEqual(
            sorted(path.name for path in (self.root / "live").iterdir()),
            ["requests.json"],
        )

        reloaded = self._make_service()
        self.assertEqual(reloaded.list("ws-1"), listed)
        self.assertEqual(reloaded.list("other-workspace"), [])

        listed[0]["status"] = "mutated"
        listed[0]["reply"]["steps"].append("mutated")
        again = service.list("ws-1")[0]
        self.assertEqual(again["status"], "ready")
        self.assertEqual(again["reply"]["steps"], plan["steps"])

    def test_submit_starts_daemon_thread_that_finishes_plan(self):
        service = self._make_service(start_thread=True)
        queued = service.submit("ws", "Открой блокнот")
        self.assertEqual(queued["status"], "queued")

        final = self._wait_for_status(service, "ws", queued["id"])
        self.assertEqual(final["status"], "ready")
        self.assertEqual(final["reply"]["summary"], "Открыть Блокнот")
        self.assertEqual(len(self.providers.calls), 1)
        worker = self.providers.calls[0]["thread"]
        self.assertIsNot(worker, threading.current_thread())
        self.assertTrue(worker.daemon)
        worker.join(timeout=5.0)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self._read_store()[0]["status"], "ready")

    def test_duplicate_pending_in_same_workspace_is_rejected(self):
        service = self._make_service()
        first = service.submit("ws-a", "Первый запрос")
        with self.assertRaises(LiveRequestError):
            service.submit("ws-a", "Второй запрос")
        other = service.submit("ws-b", "Запрос в другом пространстве")
        self.assertEqual(other["status"], "queued")
        self.assertEqual(len(service.list("ws-a")), 1)
        self.assertEqual(len(service.list("ws-b")), 1)

        self.assertEqual(service.process_now(first["id"])["status"], "ready")
        again = service.submit("ws-a", "Теперь можно")
        self.assertEqual(again["status"], "queued")
        self.assertEqual(len(service.list("ws-a")), 2)

    def test_missing_vision_role_marks_failed(self):
        providers = FakeProviders(resolve_error=RuntimeError("Роль модели не назначена"))
        service = self._make_service(providers)
        record = service.submit("ws", "Запрос")
        final = service.process_now(record["id"])
        self.assertEqual(final["status"], "failed")
        self.assertIsNone(final["reply"])
        self.assertTrue(final["error"].startswith("Не удалось получить план:"))
        self.assertIn("Роль модели не назначена", final["error"])
        self.assertEqual(providers.calls, [])

    # ---------------------------------------------------------------- failures
    def test_provider_failure_marks_failed_and_redacts_secrets(self):
        secret = FAKE_API_KEY
        providers = FakeProviders(
            error=RuntimeError(
                "HTTP 401 Authorization: Bearer "
                + secret
                + "; api_key="
                + secret
                + "; "
                + "x" * 2000
            ),
            api_key=secret,
        )
        service = self._make_service(providers)
        record = service.submit("ws", "Сделай что-нибудь")
        final = service.process_now(record["id"])

        self.assertEqual(final["status"], "failed")
        self.assertIsNone(final["reply"])
        self.assertTrue(final["error"])
        self.assertIn("Не удалось получить план", final["error"])
        self.assertIn("HTTP 401", final["error"])
        self.assertNotIn(secret, final["error"])
        self.assertNotIn("Bearer " + secret, final["error"])
        self.assertLessEqual(len(final["error"]), 500)

        on_disk = self._read_store()[0]
        self.assertEqual(on_disk["status"], "failed")
        self.assertIsNone(on_disk["reply"])
        self.assertNotIn(secret, on_disk["error"])
        self.assertLessEqual(len(on_disk["error"]), 500)

        providers.error = None
        providers.response = _plan_json()
        retry = service.submit("ws", "Попробуй ещё раз")
        self.assertEqual(service.process_now(retry["id"])["status"], "ready")

    def test_capture_failure_marks_failed_without_calling_provider(self):
        capture = FakeCapture(error=RuntimeError("дисплей недоступен"))
        service = self._make_service(self.providers, capture)
        record = service.submit("ws", "Покажи рабочий стол", monitor_id="monitor-x")
        final = service.process_now(record["id"])

        self.assertEqual(final["status"], "failed")
        self.assertIsNone(final["reply"])
        self.assertIn("Не удалось получить снимок экрана", final["error"])
        self.assertIn("дисплей недоступен", final["error"])
        self.assertEqual(capture.calls, ["monitor-x"])
        self.assertEqual(self.providers.calls, [])
        self.assertEqual(self._read_store()[0]["status"], "failed")

        empty_capture = FakeCapture(png=b"")
        empty_providers = FakeProviders()
        empty_service = self._make_service(
            empty_providers, empty_capture, data_root=self.root / "empty-capture"
        )
        empty_record = empty_service.submit("ws", "Запрос")
        empty_final = empty_service.process_now(empty_record["id"])
        self.assertEqual(empty_final["status"], "failed")
        self.assertIn("Не удалось получить снимок экрана", empty_final["error"])
        self.assertEqual(empty_providers.calls, [])

    # --------------------------------------------------------------- JSON reply
    def test_non_json_response_falls_back_to_raw_summary(self):
        cases = [
            ("```\nПросто ответ без JSON\n```", "Просто ответ без JSON"),
            (
                "Вот что я думаю: просто сделайте это.",
                "Вот что я думаю: просто сделайте это.",
            ),
            ("```json\n{это не json}\n```", "{это не json}"),
        ]
        for index, (raw, expected_summary) in enumerate(cases):
            with self.subTest(raw=raw):
                providers = FakeProviders(response=raw)
                service = self._make_service(
                    providers, data_root=self.root / f"fallback-{index}"
                )
                record = service.submit("ws", "Запрос")
                final = service.process_now(record["id"])

                self.assertEqual(final["status"], "ready")
                self.assertEqual(final["error"], "")
                self.assertEqual(
                    final["reply"],
                    {
                        "summary": expected_summary,
                        "steps": [],
                        "clarification": "",
                    },
                )
                self.assertNotIn("```", final["reply"]["summary"])

    def test_json_reply_fields_are_validated_and_capped(self):
        raw_steps = (
            ["x" * 900]
            + [f"  Шаг {index}  " for index in range(1, 12)]
            + [7, None, {"text": "объект"}, "   "]
        )
        payload = {
            "summary": "  Краткий   план  ",
            "steps": raw_steps,
            "clarification": "y" * 2000,
            "extra": "должно быть отброшено",
        }
        service = self._make_service(FakeProviders(response=json.dumps(payload)))
        record = service.submit("ws", "Запрос")
        final = service.process_now(record["id"])

        self.assertEqual(final["status"], "ready")
        reply = final["reply"]
        self.assertEqual(set(reply), {"summary", "steps", "clarification"})
        self.assertEqual(reply["summary"], "Краткий план")
        self.assertEqual(len(reply["steps"]), 8)
        self.assertEqual(reply["steps"][0], "x" * 400)
        self.assertEqual(reply["steps"][1], "Шаг 1")
        self.assertTrue(all(isinstance(step, str) for step in reply["steps"]))
        self.assertTrue(all(len(step) <= 400 for step in reply["steps"]))
        self.assertTrue(all(step == step.strip() for step in reply["steps"]))
        self.assertEqual(len(reply["clarification"]), 800)

        minimal = FakeProviders(response='{"summary": " Только summary "}')
        minimal_service = self._make_service(minimal, data_root=self.root / "minimal")
        minimal_record = minimal_service.submit("ws", "Запрос")
        minimal_reply = minimal_service.process_now(minimal_record["id"])["reply"]
        self.assertEqual(
            minimal_reply,
            {"summary": "Только summary", "steps": [], "clarification": ""},
        )

        invalid_types = FakeProviders(
            response=json.dumps(
                {"summary": "План", "steps": "не список", "clarification": 5}
            )
        )
        invalid_service = self._make_service(
            invalid_types, data_root=self.root / "invalid-types"
        )
        invalid_record = invalid_service.submit("ws", "Запрос")
        invalid_reply = invalid_service.process_now(invalid_record["id"])["reply"]
        self.assertEqual(
            invalid_reply,
            {"summary": "План", "steps": [], "clarification": ""},
        )

    # ---------------------------------------------------------------- cancel
    def test_cancel_queued_prevents_processing_and_saves_reason(self):
        service = self._make_service()
        other = service.submit("ws-other", "Другой запрос")
        record = service.submit("ws", "Не выполняй меня")

        self.assertEqual(service.cancel_pending("ws"), 1)
        self.assertEqual(service.cancel_pending("ws"), 0)
        cancelled = service.list("ws")[0]
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["error"], "Сеанс остановлен")
        self.assertIsNone(cancelled["reply"])
        on_disk = {item["id"]: item for item in self._read_store()}
        self.assertEqual(on_disk[record["id"]]["status"], "cancelled")
        self.assertEqual(on_disk[record["id"]]["error"], "Сеанс остановлен")

        final = service.process_now(record["id"])
        self.assertEqual(final["status"], "cancelled")
        self.assertEqual(self.capture.calls, [])
        self.assertEqual(self.providers.calls, [])
        self.assertEqual(self._read_store()[-1]["status"], "cancelled")

        self.assertEqual(service.process_now(other["id"])["status"], "ready")
        self.assertEqual(service.list("ws-other")[0]["status"], "ready")

        second = service.submit("ws", "Ещё один запрос")
        self.assertEqual(
            service.cancel_pending("ws", reason="Пользователь нажал Стоп"), 1
        )
        cancelled_second = service.list("ws")[-1]
        self.assertEqual(cancelled_second["id"], second["id"])
        self.assertEqual(cancelled_second["status"], "cancelled")
        self.assertEqual(cancelled_second["error"], "Пользователь нажал Стоп")

    def test_cancel_while_planning_is_not_overwritten_by_worker(self):
        for index, outcome_error in enumerate(
            (None, RuntimeError("сбой после отмены"))
        ):
            with self.subTest(error=outcome_error):
                data_root = self.root / f"race-{index}"
                started = threading.Event()
                release = threading.Event()
                self.addCleanup(release.set)

                def block_until_released():
                    started.set()
                    self.assertTrue(release.wait(15.0))

                providers = FakeProviders(
                    error=outcome_error, on_complete=block_until_released
                )
                capture = FakeCapture()
                service = self._make_service(
                    providers, capture, start_thread=True, data_root=data_root
                )
                queued = service.submit("ws", "Отмени меня")
                self.assertTrue(started.wait(10.0), "планировщик не начал работу")
                planning = service.list("ws")[0]
                self.assertEqual(planning["status"], "planning")

                with self.assertRaises(LiveRequestError):
                    service.submit("ws", "Дубликат во время планирования")

                self.assertEqual(
                    service.cancel_pending("ws", "Отменено во время планирования"), 1
                )
                cancelled = service.list("ws")[0]
                self.assertEqual(cancelled["status"], "cancelled")
                self.assertEqual(cancelled["error"], "Отменено во время планирования")
                self.assertIsNone(cancelled["reply"])

                with service._lock:
                    worker = service._threads[queued["id"]]
                release.set()
                worker.join(5.0)
                self.assertFalse(worker.is_alive())

                final = service.list("ws")[0]
                self.assertEqual(final["status"], "cancelled")
                self.assertEqual(final["error"], "Отменено во время планирования")
                self.assertIsNone(final["reply"])
                on_disk = {
                    item["id"]: item for item in self._read_store(data_root)
                }[queued["id"]]
                self.assertEqual(on_disk["status"], "cancelled")
                self.assertEqual(on_disk["error"], "Отменено во время планирования")
                self.assertIsNone(on_disk["reply"])

    # --------------------------------------------------- persistence failures
    def test_worker_final_save_failure_marks_failed_and_unblocks_composer(self):
        providers = FakeProviders()
        service = self._make_service(providers, start_thread=True)
        original_save = service._save_locked
        save_attempts = []

        def fail_ready_save():
            save_attempts.append([record["status"] for record in service._records])
            if any(record["status"] == "ready" for record in service._records):
                raise OSError("диск переполнен")
            return original_save()

        # Inject after submit (the queued save) and while the worker is inside
        # the provider call, so only the final ready-state save fails.
        providers.on_complete = lambda: setattr(
            service, "_save_locked", fail_ready_save
        )
        with self.assertLogs("shadow_ai.features.live.requests", level="WARNING"):
            queued = service.submit("ws", "Построй план")
            final = self._wait_for_status(service, "ws", queued["id"])

        self.assertEqual(final["status"], "failed")
        self.assertIsNone(final["reply"])
        self.assertIn("Не удалось сохранить план запроса Live", final["error"])
        self.assertIn("диск переполнен", final["error"])
        self.assertTrue(any("ready" in statuses for statuses in save_attempts))
        self.assertEqual(len(providers.calls), 1)
        worker = providers.calls[0]["thread"]
        worker.join(5.0)
        self.assertFalse(worker.is_alive())

        # The best-effort second save persisted the failed state instead of
        # leaving "planning" on disk.
        on_disk = self._read_store()[0]
        self.assertEqual(on_disk["status"], "failed")
        self.assertIsNone(on_disk["reply"])
        self.assertIn("Не удалось сохранить план", on_disk["error"])
        self.assertFalse(
            any(item["status"] in ("queued", "planning") for item in service.list("ws"))
        )

    def test_worker_survives_save_failure_on_planning_and_failure_paths(self):
        def always_fail():
            raise OSError("диск недоступен")

        service = self._make_service()
        queued = service.submit("ws", "Запрос")
        service._save_locked = always_fail
        with self.assertLogs("shadow_ai.features.live.requests", level="WARNING"):
            final = service.process_now(queued["id"])

        self.assertEqual(final["status"], "failed")
        self.assertIsNone(final["reply"])
        self.assertIn("Не удалось сохранить план запроса Live", final["error"])
        self.assertIn("диск недоступен", final["error"])
        self.assertTrue(service.last_persistence_error)
        self.assertIn("диск недоступен", service.last_persistence_error)
        self.assertEqual(len(self.providers.calls), 1)
        self.assertEqual(service.list("ws")[0]["status"], "failed")
        self.assertEqual(self._read_store()[0]["status"], "queued")

        # A provider failure combined with a failing save must not escape the
        # planner either; both the provider error and storage warning remain.
        failing_providers = FakeProviders(error=RuntimeError("провайдер недоступен"))
        failing_service = self._make_service(
            failing_providers, data_root=self.root / "provider-failure-save"
        )
        failed_record = failing_service.submit("ws", "Запрос")
        failing_service._save_locked = always_fail
        with self.assertLogs("shadow_ai.features.live.requests", level="WARNING"):
            failed_final = failing_service.process_now(failed_record["id"])

        self.assertEqual(failed_final["status"], "failed")
        self.assertIsNone(failed_final["reply"])
        self.assertIn("Не удалось получить план", failed_final["error"])
        self.assertIn("Не удалось сохранить", failed_final["error"])
        self.assertTrue(failing_service.last_persistence_error)
        self.assertEqual(failing_service.list("ws")[0]["status"], "failed")

    def test_cancel_pending_keeps_cancelled_state_when_save_fails(self):
        service = self._make_service()
        record = service.submit("ws", "Отмени меня")
        original_save = service._save_locked

        def always_fail():
            raise OSError("диск недоступен")

        service._save_locked = always_fail
        # Must not raise into the server's Stop handler.
        with self.assertLogs("shadow_ai.features.live.requests", level="WARNING"):
            self.assertEqual(service.cancel_pending("ws", "Сеанс остановлен"), 1)

        listed = service.list("ws")[0]
        self.assertEqual(listed["status"], "cancelled")
        self.assertIsNone(listed["reply"])
        self.assertTrue(listed["error"].startswith("Сеанс остановлен"))
        self.assertIn("Не удалось сохранить", listed["error"])
        self.assertIn("диск недоступен", listed["error"])
        self.assertTrue(service.last_persistence_error)
        self.assertIn("диск недоступен", service.last_persistence_error)
        self.assertEqual(self._read_store()[0]["status"], "queued")
        self.assertEqual(service.cancel_pending("ws"), 0)

        final = service.process_now(record["id"])
        self.assertEqual(final["status"], "cancelled")
        self.assertEqual(self.capture.calls, [])
        self.assertEqual(self.providers.calls, [])

        # Once saving works again, the next save persists the cancellation
        # (with its warning) and clears the last-persistence-error marker.
        service._save_locked = original_save
        next_record = service.submit("ws-other", "Новый запрос")
        self.assertEqual(next_record["status"], "queued")
        self.assertEqual(service.last_persistence_error, "")
        on_disk = {item["id"]: item for item in self._read_store()}
        self.assertEqual(on_disk[record["id"]]["status"], "cancelled")
        self.assertIn("Сеанс остановлен", on_disk[record["id"]]["error"])
        self.assertIn("Не удалось сохранить", on_disk[record["id"]]["error"])

    def test_submit_save_failure_rolls_back_and_raises_live_request_error(self):
        service = self._make_service()
        original_save = service._save_locked

        def always_fail():
            raise OSError("диск недоступен")

        service._save_locked = always_fail
        with self.assertLogs("shadow_ai.features.live.requests", level="WARNING"):
            with self.assertRaises(LiveRequestError) as caught:
                service.submit("ws", "Запрос")
        self.assertIn("Не удалось сохранить запрос Live", str(caught.exception))
        self.assertIn("диск недоступен", str(caught.exception))
        self.assertEqual(service.list("ws"), [])
        self.assertTrue(service.last_persistence_error)
        self.assertFalse((self.root / "live" / "requests.json").exists())

        service._save_locked = original_save
        record = service.submit("ws", "Запрос")
        self.assertEqual(record["status"], "queued")
        self.assertEqual(len(service.list("ws")), 1)
        self.assertEqual(service.last_persistence_error, "")

    def test_leftover_cleanup_save_failure_does_not_abort_startup(self):
        self._write_store([_stored_record("lr-planning", "ws", "planning")])
        with mock.patch.object(
            LiveRequestService,
            "_save_locked",
            side_effect=OSError("диск недоступен"),
        ), self.assertLogs("shadow_ai.features.live.requests", level="WARNING"):
            service = self._make_service()

        listed = service.list("ws")
        self.assertEqual(listed[0]["status"], "failed")
        self.assertEqual(listed[0]["error"], "Сервер был перезапущен")
        self.assertTrue(service.last_persistence_error)
        self.assertEqual(self._read_store()[0]["status"], "planning")

        record = service.submit("ws-other", "Новый запрос")
        self.assertEqual(record["status"], "queued")
        self.assertEqual(service.last_persistence_error, "")
        on_disk = {item["id"]: item for item in self._read_store()}
        self.assertEqual(on_disk["lr-planning"]["status"], "failed")
        self.assertEqual(on_disk["lr-planning"]["error"], "Сервер был перезапущен")

    def test_submit_rejects_lone_surrogate_text_without_sticking(self):
        service = self._make_service()
        bad_text = "Сделай скриншот " + chr(0xD800)
        with self.assertRaises(LiveRequestError) as caught:
            service.submit("ws", bad_text)
        self.assertIn("недопустимые символы Unicode", str(caught.exception))
        self.assertEqual(service.list("ws"), [])
        self.assertFalse((self.root / "live" / "requests.json").exists())

        record = service.submit("ws", "Обычный запрос")
        self.assertEqual(record["status"], "queued")
        self.assertEqual(service.process_now(record["id"])["status"], "ready")

    def test_final_save_persists_lone_surrogate_in_model_reply(self):
        summary = "План " + chr(0xD800)
        response = json.dumps(
            {"summary": summary, "steps": ["Шаг 1"], "clarification": ""}
        )
        service = self._make_service(FakeProviders(response=response))
        record = service.submit("ws", "Построй план")

        final = service.process_now(record["id"])
        self.assertEqual(final["status"], "ready")
        self.assertEqual(final["error"], "")
        self.assertEqual(final["reply"]["summary"], summary)
        self.assertEqual(final["reply"]["steps"], ["Шаг 1"])

        on_disk = self._read_store()[0]
        self.assertEqual(on_disk["status"], "ready")
        self.assertEqual(on_disk["reply"]["summary"], summary)
        reloaded = self._make_service()
        self.assertEqual(reloaded.list("ws")[0]["status"], "ready")
        self.assertEqual(reloaded.list("ws")[0]["reply"]["summary"], summary)

    def test_submit_non_oserror_save_failure_rolls_back(self):
        service = self._make_service()
        original_save = service._save_locked

        def fail_serialization():
            raise ValueError("сбой сериализации")

        service._save_locked = fail_serialization
        with self.assertLogs("shadow_ai.features.live.requests", level="WARNING"):
            with self.assertRaises(LiveRequestError) as caught:
                service.submit("ws", "Запрос")
        self.assertIn("Не удалось сохранить запрос Live", str(caught.exception))
        self.assertIn("сбой сериализации", str(caught.exception))
        self.assertEqual(service.list("ws"), [])
        self.assertTrue(service.last_persistence_error)
        self.assertIn("сбой сериализации", service.last_persistence_error)
        self.assertFalse((self.root / "live" / "requests.json").exists())

        service._save_locked = original_save
        record = service.submit("ws", "Запрос")
        self.assertEqual(record["status"], "queued")
        self.assertEqual(service.last_persistence_error, "")

    def test_worker_survives_non_oserror_save_failures(self):
        def always_fail():
            raise ValueError("сбой сериализации")

        service = self._make_service()
        record = service.submit("ws", "Запрос")
        service._save_locked = always_fail
        with self.assertLogs("shadow_ai.features.live.requests", level="WARNING"):
            final = service.process_now(record["id"])
        self.assertEqual(final["status"], "failed")
        self.assertIsNone(final["reply"])
        self.assertIn("Не удалось сохранить план запроса Live", final["error"])
        self.assertIn("сбой сериализации", final["error"])
        self.assertTrue(service.last_persistence_error)
        self.assertIn("сбой сериализации", service.last_persistence_error)
        self.assertEqual(len(self.providers.calls), 1)
        self.assertEqual(service.list("ws")[0]["status"], "failed")
        self.assertEqual(self._read_store()[0]["status"], "queued")

        failing_providers = FakeProviders(error=RuntimeError("провайдер недоступен"))
        failing_service = self._make_service(
            failing_providers, data_root=self.root / "non-oserror-provider-failure"
        )
        failed_record = failing_service.submit("ws", "Запрос")
        failing_service._save_locked = always_fail
        with self.assertLogs("shadow_ai.features.live.requests", level="WARNING"):
            failed_final = failing_service.process_now(failed_record["id"])
        self.assertEqual(failed_final["status"], "failed")
        self.assertIsNone(failed_final["reply"])
        self.assertIn("Не удалось получить план", failed_final["error"])
        self.assertIn("Не удалось сохранить", failed_final["error"])
        self.assertTrue(failing_service.last_persistence_error)
        self.assertEqual(failing_service.list("ws")[0]["status"], "failed")

    def test_cancel_pending_survives_non_oserror_save_failure(self):
        service = self._make_service()
        record = service.submit("ws", "Отмени меня")

        def always_fail():
            raise ValueError("сбой сериализации")

        service._save_locked = always_fail
        with self.assertLogs("shadow_ai.features.live.requests", level="WARNING"):
            self.assertEqual(service.cancel_pending("ws", "Сеанс остановлен"), 1)

        listed = service.list("ws")[0]
        self.assertEqual(listed["status"], "cancelled")
        self.assertIsNone(listed["reply"])
        self.assertIn("Сеанс остановлен", listed["error"])
        self.assertIn("сбой сериализации", listed["error"])
        self.assertTrue(service.last_persistence_error)
        self.assertIn("сбой сериализации", service.last_persistence_error)
        self.assertEqual(self._read_store()[0]["status"], "queued")
        self.assertEqual(service.process_now(record["id"])["status"], "cancelled")
        self.assertEqual(self.providers.calls, [])

    # -------------------------------------------------------- load / persistence
    def test_leftovers_become_failed_on_restart_and_are_saved(self):
        ready_reply = {"summary": "Готово", "steps": ["Шаг"], "clarification": ""}
        records = [
            _stored_record(
                "lr-queued", "ws-a", "queued",
                created_at="2026-01-01T00:00:01+00:00",
                reply={"summary": "не должно остаться", "steps": [], "clarification": ""},
                error="",
            ),
            _stored_record(
                "lr-planning", "ws-b", "planning",
                created_at="2026-01-01T00:00:02+00:00",
                reply={"summary": "не должно остаться", "steps": [], "clarification": ""},
                error="",
            ),
            _stored_record(
                "lr-ready", "ws-a", "ready",
                created_at="2026-01-01T00:00:03+00:00",
                reply=ready_reply,
            ),
            _stored_record(
                "lr-failed", "ws-a", "failed",
                created_at="2026-01-01T00:00:04+00:00",
                error="Старая ошибка",
            ),
            _stored_record(
                "lr-cancelled", "ws-b", "cancelled",
                created_at="2026-01-01T00:00:05+00:00",
                error="Отменено",
            ),
        ]
        self._write_store(records)

        service = self._make_service()
        by_id = {
            record["id"]: record
            for record in service.list("ws-a") + service.list("ws-b")
        }
        self.assertEqual(by_id["lr-queued"]["status"], "failed")
        self.assertEqual(by_id["lr-queued"]["error"], "Сервер был перезапущен")
        self.assertIsNone(by_id["lr-queued"]["reply"])
        self.assertEqual(by_id["lr-planning"]["status"], "failed")
        self.assertEqual(by_id["lr-planning"]["error"], "Сервер был перезапущен")
        self.assertIsNone(by_id["lr-planning"]["reply"])
        self.assertEqual(by_id["lr-ready"]["status"], "ready")
        self.assertEqual(by_id["lr-ready"]["reply"], ready_reply)
        self.assertEqual(by_id["lr-failed"]["status"], "failed")
        self.assertEqual(by_id["lr-failed"]["error"], "Старая ошибка")
        self.assertEqual(by_id["lr-cancelled"]["status"], "cancelled")
        self.assertEqual(by_id["lr-cancelled"]["error"], "Отменено")

        on_disk = {item["id"]: item for item in self._read_store()}
        self.assertEqual(len(on_disk), 5)
        for request_id in ("lr-queued", "lr-planning"):
            self.assertEqual(on_disk[request_id]["status"], "failed")
            self.assertEqual(on_disk[request_id]["error"], "Сервер был перезапущен")
            self.assertIsNone(on_disk[request_id]["reply"])
        self.assertEqual(on_disk["lr-ready"]["status"], "ready")
        self.assertEqual(on_disk["lr-cancelled"]["status"], "cancelled")
        self.assertEqual(on_disk["lr-failed"]["error"], "Старая ошибка")
        self.assertEqual(service.cancel_pending("ws-a"), 0)
        self.assertEqual(service.cancel_pending("ws-b"), 0)

    def test_history_is_capped_to_thirty_most_recent_oldest_first(self):
        service = self._make_service()
        ids = []
        for index in range(33):
            record = service.submit("ws", f"Запрос {index}")
            ids.append(record["id"])
            final = service.process_now(record["id"])
            self.assertEqual(final["status"], "ready")

        listed = service.list("ws")
        self.assertEqual(len(listed), 30)
        self.assertEqual([item["id"] for item in listed], ids[-30:])
        self.assertEqual(
            [item["text"] for item in listed],
            [f"Запрос {index}" for index in range(3, 33)],
        )
        self.assertEqual(
            [item["created_at"] for item in listed],
            sorted(item["created_at"] for item in listed),
        )
        self.assertTrue(all(item["status"] == "ready" for item in listed))

        on_disk = self._read_store()
        self.assertEqual(len(on_disk), 30)
        self.assertEqual({item["id"] for item in on_disk}, set(ids[-30:]))
        self.assertEqual(
            sorted(path.name for path in (self.root / "live").iterdir()),
            ["requests.json"],
        )

    # -------------------------------------------------------- workspace / misc
    def test_workspace_isolation_for_listing_and_pending_gate(self):
        service = self._make_service()
        first = service.submit("ws-a", "Первый")
        second = service.submit("ws-b", "Второй")
        self.assertEqual([item["id"] for item in service.list("ws-a")], [first["id"]])
        self.assertEqual([item["id"] for item in service.list("ws-b")], [second["id"]])
        self.assertEqual(service.list("ws-missing"), [])

        self.assertEqual(service.cancel_pending("ws-b"), 1)
        self.assertEqual(service.list("ws-a")[0]["status"], "queued")
        self.assertEqual(service.list("ws-b")[0]["status"], "cancelled")

        self.assertEqual(service.process_now(first["id"])["status"], "ready")
        self.assertEqual(service.process_now(second["id"])["status"], "cancelled")
        self.assertEqual(service.list("ws-b")[0]["status"], "cancelled")

    def test_default_capture_uses_windows_capture_display(self):
        fake_capture = FakeCapture()
        with mock.patch.object(live_requests, "capture_display", fake_capture):
            service = LiveRequestService(self.root, self.providers, start_thread=False)
            queued = service.submit("ws", "Проверь экран")
            final = service.process_now(queued["id"])
        self.assertEqual(final["status"], "ready")
        self.assertEqual(fake_capture.calls, [None])

    def test_corrupt_store_starts_empty_and_is_replaced_on_next_save(self):
        path = self.root / "live" / "requests.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{не json", encoding="utf-8")
        with self.assertLogs("shadow_ai.features.live.requests", level="WARNING"):
            service = self._make_service()
        self.assertEqual(service.list("ws"), [])
        record = service.submit("ws", "Новый запрос")
        self.assertEqual(record["status"], "queued")
        self.assertEqual([item["id"] for item in self._read_store()], [record["id"]])


if __name__ == "__main__":
    unittest.main()
