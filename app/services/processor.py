"""Bulk processing workflow.

    validate CSV -> new batch UUID -> concurrent POST /hospitals/ (bounded by a
    semaphore) -> if every row succeeded: PATCH /hospitals/batch/{id}/activate

Failure semantics
-----------------
* A failed row never aborts the others; it is recorded with its error.
* If any row failed, the batch is NOT activated (all-or-nothing visibility):
  hospitals stay inactive upstream and the job becomes ``partially_failed``.
* ``resume`` re-runs only the failed rows under the *same* batch id and then
  activates. Before retrying it reconciles with ``GET /hospitals/batch/{id}``
  so a create that succeeded upstream but whose response was lost (timeout)
  is not duplicated.
* ``rollback`` deletes the whole batch upstream.
"""
import asyncio
import logging
import uuid
from typing import List, Optional

from app.clients.hospital_api import HospitalAPIClient, HospitalAPIError
from app.config import Settings
from app.models import HospitalInput, HospitalResult, JobStatus, RowStatus
from app.services.job_store import BulkJob, JobStore

logger = logging.getLogger(__name__)


class JobConflictError(Exception):
    """Operation not allowed in the job's current state."""


class BulkProcessor:
    def __init__(self, client: HospitalAPIClient, store: JobStore, settings: Settings):
        self.client = client
        self.store = store
        self.settings = settings

    # ---- public API ---------------------------------------------------------
    def create_job(self, inputs: List[HospitalInput], file_name: Optional[str] = None) -> BulkJob:
        job = BulkJob.from_inputs(str(uuid.uuid4()), inputs, file_name)
        self.store.add(job)
        return job

    async def run(self, job: BulkJob) -> BulkJob:
        async with job.lock:
            await self._process(job, [r for r in job.rows if r.status == RowStatus.PENDING])
        return job

    def run_in_background(self, job: BulkJob) -> None:
        job.task = asyncio.create_task(self.run(job))

    async def resume(self, job: BulkJob, background: bool = False) -> BulkJob:
        if job.lock.locked():
            raise JobConflictError("Job is currently being processed")
        if not job.status.is_resumable:
            raise JobConflictError("Job in status '{}' cannot be resumed".format(job.status.value))

        async def _do() -> BulkJob:
            async with job.lock:
                job.resume_count += 1
                job.error = None
                for r in job.rows:
                    if r.status == RowStatus.FAILED:
                        r.status = RowStatus.PENDING
                job.status = JobStatus.PROCESSING
                self.store.publish(job, "resumed")
                await self._reconcile(job)
                await self._process(job, [r for r in job.rows if r.status == RowStatus.PENDING])
            return job

        if background:
            job.status = JobStatus.PROCESSING  # reflect immediately for pollers
            job.task = asyncio.create_task(_do())
            return job
        return await _do()

    async def rollback(self, job: BulkJob) -> BulkJob:
        if job.lock.locked() or not job.status.is_terminal:
            raise JobConflictError("Job is currently being processed")
        if job.status == JobStatus.ROLLED_BACK:
            raise JobConflictError("Job already rolled back")
        async with job.lock:
            await self.client.delete_batch(job.batch_id)
            for r in job.rows:
                if r.hospital_id is not None:
                    r.status = RowStatus.ROLLED_BACK
            job.status = JobStatus.ROLLED_BACK
            job.batch_activated = False
            self.store.publish(job, "rolled_back")
        return job

    # ---- internals ----------------------------------------------------------
    async def _process(self, job: BulkJob, rows: List[HospitalResult]) -> None:
        job.status = JobStatus.PROCESSING
        job.start_clock()
        self.store.publish(job, "started")
        try:
            sem = asyncio.Semaphore(max(1, self.settings.max_concurrency))
            await asyncio.gather(*(self._create_row(job, r, sem) for r in rows))
            await self._finalise(job)
        except Exception as exc:  # defensive: never leave a job stuck in 'processing'
            logger.exception("Unexpected error processing batch %s", job.batch_id)
            job.status = JobStatus.FAILED
            job.error = "Unexpected error: {}".format(exc)
        finally:
            job.stop_clock()
            self.store.publish(job, "finished")

    async def _create_row(self, job: BulkJob, row: HospitalResult, sem: asyncio.Semaphore) -> None:
        async with sem:
            row.status = RowStatus.CREATING
            row.attempts += 1
            self.store.publish(job)
            try:
                created = await self.client.create_hospital(row.name, row.address, row.phone, job.batch_id)
                row.hospital_id = created.get("id")
                row.status = RowStatus.CREATED
                row.error = None
            except HospitalAPIError as exc:
                row.status = RowStatus.FAILED
                row.error = str(exc)
            except Exception as exc:  # pragma: no cover - unexpected
                row.status = RowStatus.FAILED
                row.error = "Unexpected error: {}".format(exc)
            self.store.publish(job)

    async def _finalise(self, job: BulkJob) -> None:
        if any(r.status == RowStatus.FAILED for r in job.rows):
            job.status = JobStatus.PARTIALLY_FAILED if job.succeeded else JobStatus.FAILED
            job.error = "{} of {} hospitals failed; batch left inactive. Resume to retry.".format(
                job.failed, len(job.rows)
            )
            return
        job.status = JobStatus.ACTIVATING
        self.store.publish(job, "activating")
        try:
            await self.client.activate_batch(job.batch_id)
        except HospitalAPIError as exc:
            job.status = JobStatus.FAILED
            job.error = "All hospitals created but activation failed: {}. Resume to retry.".format(exc)
            return
        for r in job.rows:
            r.status = RowStatus.CREATED_AND_ACTIVATED
        job.batch_activated = True
        job.status = JobStatus.COMPLETED
        job.error = None

    async def _reconcile(self, job: BulkJob) -> None:
        """Adopt hospitals that exist upstream for pending rows (lost responses)."""
        pending = [r for r in job.rows if r.status == RowStatus.PENDING]
        if not pending:
            return
        try:
            upstream = await self.client.get_batch(job.batch_id)
        except HospitalAPIError as exc:
            logger.warning("Reconcile skipped for %s: %s", job.batch_id, exc)
            return
        known_ids = {r.hospital_id for r in job.rows if r.hospital_id is not None}
        for h in upstream:
            hid = h.get("id")
            if hid in known_ids:
                continue
            for r in pending:
                if (
                    r.status == RowStatus.PENDING
                    and r.name == h.get("name")
                    and r.address == h.get("address")
                ):
                    r.hospital_id = hid
                    r.status = RowStatus.CREATED
                    r.error = None
                    known_ids.add(hid)
                    break
