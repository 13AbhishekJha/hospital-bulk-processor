"""In-memory job store + pub/sub for real-time progress.

The store is intentionally behind a small interface (get/add/list) so it can be
swapped for Redis/Postgres without touching the processor or the API layer.
"""
import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from app.models import (
    BulkJobResponse,
    BulkJobSummary,
    HospitalInput,
    HospitalResult,
    JobStatus,
    ProgressInfo,
    RowStatus,
)

_ROW_DONE = {RowStatus.CREATED, RowStatus.FAILED, RowStatus.CREATED_AND_ACTIVATED, RowStatus.ROLLED_BACK}


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class BulkJob:
    batch_id: str
    rows: List[HospitalResult]
    file_name: Optional[str] = None
    status: JobStatus = JobStatus.QUEUED
    batch_activated: bool = False
    error: Optional[str] = None
    resume_count: int = 0
    processing_time_seconds: float = 0.0
    created_at: datetime = field(default_factory=_now)
    updated_at: datetime = field(default_factory=_now)
    # runtime-only
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    task: Optional["asyncio.Task[Any]"] = field(default=None, repr=False)
    _started_monotonic: Optional[float] = field(default=None, repr=False)

    @classmethod
    def from_inputs(cls, batch_id: str, inputs: List[HospitalInput], file_name: Optional[str]) -> "BulkJob":
        rows = [
            HospitalResult(row=h.row, name=h.name, address=h.address, phone=h.phone, status=RowStatus.PENDING)
            for h in inputs
        ]
        return cls(batch_id=batch_id, rows=rows, file_name=file_name)

    # ---- timing -----------------------------------------------------------
    def start_clock(self) -> None:
        self._started_monotonic = time.monotonic()

    def stop_clock(self) -> None:
        if self._started_monotonic is not None:
            self.processing_time_seconds += time.monotonic() - self._started_monotonic
            self._started_monotonic = None

    def elapsed(self) -> float:
        running = 0.0
        if self._started_monotonic is not None:
            running = time.monotonic() - self._started_monotonic
        return round(self.processing_time_seconds + running, 3)

    # ---- derived ------------------------------------------------------------
    @property
    def succeeded(self) -> int:
        return sum(1 for r in self.rows if r.hospital_id is not None and r.status != RowStatus.ROLLED_BACK)

    @property
    def failed(self) -> int:
        return sum(1 for r in self.rows if r.status == RowStatus.FAILED)

    def progress(self) -> ProgressInfo:
        total = len(self.rows)
        completed = sum(1 for r in self.rows if r.status in _ROW_DONE)
        pct = 100.0 * completed / total if total else 100.0
        if self.status in (JobStatus.PROCESSING, JobStatus.ACTIVATING) and pct >= 100:
            pct = 99.0  # activation step still pending
        if self.status == JobStatus.COMPLETED:
            pct = 100.0
        return ProgressInfo(
            total=total, completed=completed, succeeded=self.succeeded, failed=self.failed,
            percent=round(pct, 1),
        )

    def touch(self) -> None:
        self.updated_at = _now()

    def to_response(self) -> BulkJobResponse:
        return BulkJobResponse(
            batch_id=self.batch_id,
            status=self.status,
            total_hospitals=len(self.rows),
            processed_hospitals=self.succeeded,
            failed_hospitals=self.failed,
            processing_time_seconds=self.elapsed(),
            batch_activated=self.batch_activated,
            resumable=self.status.is_resumable,
            resume_count=self.resume_count,
            error=self.error,
            created_at=self.created_at,
            updated_at=self.updated_at,
            progress=self.progress(),
            hospitals=[r.model_copy() for r in self.rows],
        )

    def to_summary(self) -> BulkJobSummary:
        return BulkJobSummary(
            batch_id=self.batch_id, status=self.status, total_hospitals=len(self.rows),
            processed_hospitals=self.succeeded, failed_hospitals=self.failed,
            batch_activated=self.batch_activated, created_at=self.created_at, file_name=self.file_name,
        )


class JobStore:
    def __init__(self, max_jobs: int = 500):
        self._jobs: "OrderedDict[str, BulkJob]" = OrderedDict()
        self._subscribers: Dict[str, Set["asyncio.Queue[Dict[str, Any]]"]] = {}
        self._max_jobs = max_jobs

    def add(self, job: BulkJob) -> None:
        self._jobs[job.batch_id] = job
        self._evict()

    def get(self, batch_id: str) -> Optional[BulkJob]:
        return self._jobs.get(batch_id)

    def list(self) -> List[BulkJob]:
        return list(reversed(self._jobs.values()))

    def _evict(self) -> None:
        while len(self._jobs) > self._max_jobs:
            for bid, job in self._jobs.items():
                if job.status.is_terminal:
                    del self._jobs[bid]
                    self._subscribers.pop(bid, None)
                    break
            else:
                return  # everything is in-flight; don't evict

    # ---- pub/sub ------------------------------------------------------------
    def subscribe(self, batch_id: str) -> "asyncio.Queue[Dict[str, Any]]":
        q: "asyncio.Queue[Dict[str, Any]]" = asyncio.Queue(maxsize=100)
        self._subscribers.setdefault(batch_id, set()).add(q)
        return q

    def unsubscribe(self, batch_id: str, q: "asyncio.Queue[Dict[str, Any]]") -> None:
        subs = self._subscribers.get(batch_id)
        if subs:
            subs.discard(q)

    def publish(self, job: BulkJob, event: str = "progress") -> None:
        job.touch()
        subs = self._subscribers.get(job.batch_id)
        if not subs:
            return
        payload = {"event": event, "job": job.to_response().model_dump(mode="json")}
        for q in list(subs):
            if q.full():  # slow consumer: drop oldest, keep latest snapshot
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(payload)
