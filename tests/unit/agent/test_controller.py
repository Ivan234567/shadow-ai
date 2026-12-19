from __future__ import annotations

import threading
import unittest
from datetime import datetime, timezone

from shadow_ai.agent import (
    AgentError,
    AgentState,
    ControlError,
    ControlErrorCode,
    ControlPort,
    FakeAgent,
    SessionController,
    SessionKind,
    StateChanged,
    TextDelta,
)


class ControllerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.session_ids = iter(["session-1", "session-2"])
        self.review_ids = iter(["review-1", "review-2"])
        self.started_at = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
        self.controller = SessionController(
            clock=lambda: self.started_at,
            session_id_factory=lambda: next(self.session_ids),
            review_id_factory=lambda: next(self.review_ids),
        )
        self.events = []
        self.unsubscribe = self.controller.subscribe(self.events.append)
        self.addCleanup(self.unsubscribe)


class InitialStateTests(ControllerTestCase):
    def test_initial_state_is_idle_and_has_no_session(self) -> None:
        snapshot = self.controller.snapshot()

        self.assertEqual(snapshot.state, AgentState.IDLE)
        self.assertIsNone(snapshot.session)
        self.assertEqual(snapshot.revision, 0)


class StartTests(ControllerTestCase):
    def test_start_creates_a_session_and_emits_a_state_event(self) -> None:
        snapshot = self.controller.start(SessionKind.RECORDING)

        self.assertEqual(snapshot.state, AgentState.RECORDING)
        self.assertEqual(snapshot.revision, 1)
        self.assertIsNotNone(snapshot.session)
        assert snapshot.session is not None
        self.assertEqual(snapshot.session.id, "session-1")
        self.assertEqual(snapshot.session.kind, SessionKind.RECORDING)
        self.assertEqual(snapshot.session.started_at, self.started_at)
        self.assertEqual(len(self.events), 1)
        event = self.events[0]
        self.assertIsInstance(event, StateChanged)
        assert isinstance(event, StateChanged)
        self.assertEqual(event.sequence, 1)
        self.assertEqual(event.snapshot, snapshot)

    def test_run_maps_to_the_running_state(self) -> None:
        snapshot = self.controller.start(SessionKind.RUN)
        self.assertEqual(snapshot.state, AgentState.RUNNING)

    def test_live_start(self) -> None:
        snapshot = self.controller.start(SessionKind.LIVE)
        self.assertEqual(snapshot.state, AgentState.LIVE)

    def test_second_session_is_rejected(self) -> None:
        self.controller.start(SessionKind.RECORDING)
        before = self.controller.snapshot()

        with self.assertRaises(ControlError) as caught:
            self.controller.start(SessionKind.LIVE)

        self.assertEqual(caught.exception.code, ControlErrorCode.INVALID_STATE)
        self.assertEqual(self.controller.snapshot(), before)
        self.assertEqual(len(self.events), 1)

    def test_unknown_kind_is_rejected_without_consuming_an_id(self) -> None:
        with self.assertRaises(ControlError) as caught:
            self.controller.start("recording")  # type: ignore[arg-type]

        self.assertEqual(caught.exception.code, ControlErrorCode.INVALID_REQUEST)
        self.assertEqual(self.controller.snapshot().state, AgentState.IDLE)

    def test_start_is_rejected_after_stop_until_reset(self) -> None:
        self.controller.start(SessionKind.RECORDING)
        self.controller.stop()

        with self.assertRaises(ControlError) as caught:
            self.controller.start(SessionKind.RECORDING)

        self.assertEqual(caught.exception.code, ControlErrorCode.INVALID_STATE)

    def test_concurrent_starts_create_exactly_one_session(self) -> None:
        controller = SessionController(clock=lambda: self.started_at)
        barrier = threading.Barrier(8)
        outcomes: list[str] = []
        outcome_lock = threading.Lock()

        def attempt() -> None:
            barrier.wait()
            try:
                controller.start(SessionKind.LIVE)
                result = "started"
            except ControlError as error:
                result = error.code.value
            with outcome_lock:
                outcomes.append(result)

        threads = [threading.Thread(target=attempt) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(outcomes.count("started"), 1)
        self.assertEqual(outcomes.count(ControlErrorCode.INVALID_STATE.value), 7)
        self.assertEqual(controller.snapshot().state, AgentState.LIVE)


class PauseResumeTests(ControllerTestCase):
    def test_pause_and_resume_round_trip(self) -> None:
        self.controller.start(SessionKind.RECORDING)

        paused = self.controller.pause()
        self.assertEqual(paused.state, AgentState.PAUSED)
        self.assertEqual(paused.revision, 2)

        resumed = self.controller.resume()
        self.assertEqual(resumed.state, AgentState.RECORDING)
        self.assertEqual(resumed.revision, 3)

    def test_pause_is_idempotent_while_paused(self) -> None:
        self.controller.start(SessionKind.LIVE)
        self.controller.pause()
        before = self.controller.snapshot()

        self.assertEqual(self.controller.pause(), before)
        self.assertEqual(len(self.events), 2)

    def test_resume_requires_a_paused_session(self) -> None:
        with self.assertRaises(ControlError) as caught:
            self.controller.resume()
        self.assertEqual(caught.exception.code, ControlErrorCode.INVALID_STATE)

        self.controller.start(SessionKind.LIVE)
        with self.assertRaises(ControlError):
            self.controller.resume()

    def test_pause_does_not_work_while_reviewing(self) -> None:
        self.controller.start(SessionKind.RUN)
        self.controller.request_review("Submit the form?")

        with self.assertRaises(ControlError) as caught:
            self.controller.pause()

        self.assertEqual(caught.exception.code, ControlErrorCode.INVALID_STATE)


class StopResetTests(ControllerTestCase):
    def test_stop_is_idempotent_in_idle(self) -> None:
        before = self.controller.snapshot()
        self.assertEqual(self.controller.stop(), before)
        self.assertEqual(self.events, [])

    def test_stop_from_paused_and_repeated_stop(self) -> None:
        self.controller.start(SessionKind.RECORDING)
        self.controller.pause()

        stopped = self.controller.stop()
        self.assertEqual(stopped.state, AgentState.STOPPED)
        self.assertEqual(len(self.events), 3)

        self.assertEqual(self.controller.stop(), stopped)
        self.assertEqual(len(self.events), 3)

    def test_reset_returns_to_idle_and_clears_the_finished_session(self) -> None:
        self.controller.start(SessionKind.LIVE)
        self.controller.stop()
        stopped = self.controller.snapshot()
        self.assertIsNotNone(stopped.session)

        idle = self.controller.reset()

        self.assertEqual(idle.state, AgentState.IDLE)
        self.assertIsNone(idle.session)
        self.assertIsNone(idle.review)

    def test_reset_is_idempotent_in_idle_and_rejected_while_active(self) -> None:
        self.assertEqual(self.controller.reset().state, AgentState.IDLE)
        self.controller.start(SessionKind.RUN)

        with self.assertRaises(ControlError) as caught:
            self.controller.reset()

        self.assertEqual(caught.exception.code, ControlErrorCode.INVALID_STATE)


class ReviewTests(ControllerTestCase):
    def _start_review(self):
        self.controller.start(SessionKind.LIVE)
        return self.controller.request_review("  Send the report?  ")

    def test_review_enters_reviewing_with_a_trimmed_summary(self) -> None:
        snapshot = self._start_review()

        self.assertEqual(snapshot.state, AgentState.REVIEWING)
        self.assertIsNotNone(snapshot.review)
        assert snapshot.review is not None
        self.assertEqual(snapshot.review.id, "review-1")
        self.assertEqual(snapshot.review.summary, "Send the report?")

    def test_recordings_cannot_enter_review(self) -> None:
        self.controller.start(SessionKind.RECORDING)

        with self.assertRaises(ControlError) as caught:
            self.controller.request_review("Delete the file?")

        self.assertEqual(caught.exception.code, ControlErrorCode.INVALID_STATE)

    def test_review_summary_must_not_be_empty(self) -> None:
        self.controller.start(SessionKind.LIVE)

        with self.assertRaises(ControlError) as caught:
            self.controller.request_review("   ")

        self.assertEqual(caught.exception.code, ControlErrorCode.INVALID_REQUEST)
        self.assertEqual(self.controller.snapshot().state, AgentState.LIVE)

    def test_confirm_requires_the_current_review_id_and_returns_to_live(self) -> None:
        self._start_review()

        with self.assertRaises(ControlError) as caught:
            self.controller.confirm_review("review-wrong")
        self.assertEqual(caught.exception.code, ControlErrorCode.REVIEW_MISMATCH)
        self.assertEqual(self.controller.snapshot().state, AgentState.REVIEWING)

        snapshot = self.controller.confirm_review("review-1")
        self.assertEqual(snapshot.state, AgentState.LIVE)
        self.assertIsNone(snapshot.review)

    def test_cancel_returns_to_the_previous_state_without_stopping(self) -> None:
        self._start_review()
        snapshot = self.controller.cancel_review("review-1")
        self.assertEqual(snapshot.state, AgentState.LIVE)
        self.assertIsNone(snapshot.review)

    def test_stop_while_reviewing_clears_the_review(self) -> None:
        self._start_review()
        stopped = self.controller.stop()
        self.assertEqual(stopped.state, AgentState.STOPPED)
        self.assertIsNone(stopped.review)

    def test_confirmation_is_not_part_of_the_ui_control_port(self) -> None:
        self.assertFalse(hasattr(ControlPort, "confirm_review"))
        self.assertFalse(hasattr(ControlPort, "cancel_review"))


class EventsAndListenersTests(ControllerTestCase):
    def test_state_events_are_ordered_and_revisions_match(self) -> None:
        self.controller.start(SessionKind.LIVE)
        self.controller.pause()
        self.controller.resume()
        self.controller.stop()

        self.assertEqual(
            [event.sequence for event in self.events], [1, 2, 3, 4]
        )
        self.assertTrue(all(isinstance(event, StateChanged) for event in self.events))
        self.assertEqual(
            [event.snapshot.state for event in self.events],
            [
                AgentState.LIVE,
                AgentState.PAUSED,
                AgentState.LIVE,
                AgentState.STOPPED,
            ],
        )

    def test_unsubscribe_stops_delivery(self) -> None:
        self.controller.start(SessionKind.LIVE)
        self.unsubscribe()
        self.controller.stop()
        self.assertEqual(len(self.events), 1)

    def test_text_and_error_events_increment_the_revision(self) -> None:
        self.controller.start(SessionKind.LIVE)

        self.controller.publish_text("Working on it")
        self.controller.publish_error("MODEL_TIMEOUT", "The provider timed out")

        self.assertEqual(self.controller.snapshot().revision, 3)
        self.assertEqual(len(self.events), 3)
        self.assertIsInstance(self.events[1], TextDelta)
        self.assertIsInstance(self.events[2], AgentError)
        assert isinstance(self.events[1], TextDelta)
        self.assertEqual(self.events[1].text, "Working on it")

    def test_a_broken_listener_does_not_roll_back_the_transition(self) -> None:
        def broken_listener(_event) -> None:
            raise RuntimeError("subscriber failed")

        self.controller.subscribe(broken_listener)
        with self.assertLogs("shadow_ai.agent.controller", level="ERROR"):
            snapshot = self.controller.start(SessionKind.RECORDING)

        self.assertEqual(snapshot.state, AgentState.RECORDING)
        self.assertEqual(len(self.events), 1)


class FakeAgentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.agent = FakeAgent(
            session_id_factory=lambda: "fake-session",
            review_id_factory=lambda: "fake-review",
        )
        self.events = []
        self.unsubscribe = self.agent.subscribe(self.events.append)
        self.addCleanup(self.unsubscribe)

    def test_fake_agent_has_convenience_start_methods(self) -> None:
        self.assertEqual(self.agent.start_recording().state, AgentState.RECORDING)
        self.agent.stop()
        self.agent.reset()
        self.assertEqual(self.agent.start_live().state, AgentState.LIVE)

    def test_fake_agent_can_simulate_review_text_and_error(self) -> None:
        self.agent.start_live()
        self.agent.simulate_text("Hello")
        self.agent.simulate_error("DEMO", "Demo failure", retryable=True)

        reviewing = self.agent.simulate_review("Send the form?")
        self.assertEqual(reviewing.state, AgentState.REVIEWING)
        self.assertEqual(self.agent.confirm_review("fake-review").state, AgentState.LIVE)

        event_types = [type(event) for event in self.events]
        self.assertIn(TextDelta, event_types)
        self.assertIn(AgentError, event_types)
        self.assertIn(StateChanged, event_types)


if __name__ == "__main__":
    unittest.main()
