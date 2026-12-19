"""Deterministic fake agent for UI work and tests without a real desktop."""

from __future__ import annotations

from .contracts import AgentSnapshot, SessionKind
from .controller import SessionController


class FakeAgent(SessionController):
    """State-machine-backed stand-in for the future local agent.

    It emits real contract events but deliberately contains no capture, model,
    input injection or OS access. Tests and the UI prototype can drive review
    and text states explicitly.
    """

    def start_recording(self) -> AgentSnapshot:
        return self.start(SessionKind.RECORDING)

    def start_run(self) -> AgentSnapshot:
        return self.start(SessionKind.RUN)

    def start_live(self) -> AgentSnapshot:
        return self.start(SessionKind.LIVE)

    def simulate_review(self, summary: str) -> AgentSnapshot:
        return self.request_review(summary)

    def simulate_text(self, text: str) -> None:
        self.publish_text(text)

    def simulate_error(
        self, code: str, message: str, *, retryable: bool = False
    ) -> None:
        self.publish_error(code, message, retryable=retryable)
