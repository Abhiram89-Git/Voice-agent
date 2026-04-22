"""
Latency measurement utilities.

The pipeline measures four stages per turn:
  STT  — audio end → transcript ready
  LLM  — transcript → first token
  TTS  — first token → first audio chunk
  E2E  — audio end → first audio chunk (sum of above + overhead)

All values stored per session in Redis and logged as structured JSON.
"""
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, asdict
from typing import Optional

from backend.utils.logger import get_logger
from backend.config import get_settings

log = get_logger(__name__)
settings = get_settings()


@dataclass
class TurnLatency:
    session_id: str
    turn_index: int
    stt_ms: Optional[float] = None
    llm_ms: Optional[float] = None
    tts_ms: Optional[float] = None
    e2e_ms: Optional[float] = None
    within_target: Optional[bool] = None

    def compute_e2e(self):
        if self.stt_ms and self.llm_ms and self.tts_ms:
            self.e2e_ms = self.stt_ms + self.llm_ms + self.tts_ms
            self.within_target = self.e2e_ms <= settings.target_e2e_latency_ms
        return self

    def to_dict(self):
        return asdict(self)


class LatencyTracker:
    """Context-manager based timing."""

    def __init__(self):
        self._marks: dict[str, float] = {}

    def mark(self, label: str):
        self._marks[label] = time.perf_counter()

    def elapsed_ms(self, start_label: str, end_label: str) -> Optional[float]:
        s = self._marks.get(start_label)
        e = self._marks.get(end_label)
        if s is None or e is None:
            return None
        return round((e - s) * 1000, 2)


@asynccontextmanager
async def timed_stage(label: str, tracker: LatencyTracker):
    tracker.mark(f"{label}_start")
    try:
        yield
    finally:
        tracker.mark(f"{label}_end")
        ms = tracker.elapsed_ms(f"{label}_start", f"{label}_end")
        log.debug("stage_timing", stage=label, ms=ms)


def log_latency(latency: TurnLatency):
    latency.compute_e2e()
    status = "✓" if latency.within_target else "✗ OVER TARGET"
    log.info(
        "turn_latency",
        session_id=latency.session_id,
        turn=latency.turn_index,
        stt_ms=latency.stt_ms,
        llm_ms=latency.llm_ms,
        tts_ms=latency.tts_ms,
        e2e_ms=latency.e2e_ms,
        target_ms=settings.target_e2e_latency_ms,
        status=status,
    )
    return latency
