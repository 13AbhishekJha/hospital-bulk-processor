import asyncio
import time

import pytest

from app.models import HospitalInput, JobStatus, RowStatus
from app.services.job_store import JobStore
from app.services.processor import BulkProcessor, JobConflictError
from tests.conftest import FakeHospitalAPI


def inputs(n):
    return [HospitalInput(row=i, name="H{}".format(i), address="{} St".format(i)) for i in range(1, n + 1)]


def make(settings, api):
    return BulkProcessor(api, JobStore(), settings)


@pytest.mark.asyncio
async def test_happy_path_creates_and_activates(settings):
    api = FakeHospitalAPI()
    p = make(settings, api)
    job = await p.run(p.create_job(inputs(5)))
    assert job.status == JobStatus.COMPLETED and job.batch_activated
    assert all(r.status == RowStatus.CREATED_AND_ACTIVATED and r.hospital_id for r in job.rows)
    assert all(h["active"] and h["creation_batch_id"] == job.batch_id for h in api.hospitals)
    resp = job.to_response()
    assert resp.processed_hospitals == 5 and resp.failed_hospitals == 0 and resp.progress.percent == 100


@pytest.mark.asyncio
async def test_partial_failure_does_not_activate(settings):
    api = FakeHospitalAPI()
    api.fail_names = {"H2", "H4"}
    p = make(settings, api)
    job = await p.run(p.create_job(inputs(5)))
    assert job.status == JobStatus.PARTIALLY_FAILED and not job.batch_activated
    assert job.failed == 2 and job.succeeded == 3
    assert not any(h["active"] for h in api.hospitals)
    assert job.to_response().resumable


@pytest.mark.asyncio
async def test_all_fail_is_failed(settings):
    api = FakeHospitalAPI()
    api.fail_names = {"H1", "H2"}
    p = make(settings, api)
    job = await p.run(p.create_job(inputs(2)))
    assert job.status == JobStatus.FAILED and job.succeeded == 0


@pytest.mark.asyncio
async def test_resume_retries_only_failed_rows_same_batch(settings):
    api = FakeHospitalAPI()
    api.fail_names = {"H3"}
    p = make(settings, api)
    job = await p.run(p.create_job(inputs(4)))
    calls_before = api.create_calls
    api.fail_names = set()
    await p.resume(job)
    assert api.create_calls == calls_before + 1  # only H3 retried
    assert job.status == JobStatus.COMPLETED and job.batch_activated and job.resume_count == 1
    assert len(api.hospitals) == 4 and all(h["creation_batch_id"] == job.batch_id for h in api.hospitals)
    assert job.rows[2].attempts == 2


@pytest.mark.asyncio
async def test_resume_reconciles_lost_responses_without_duplicates(settings):
    api = FakeHospitalAPI()
    api.lost_response_names = {"H2"}  # created upstream, but client saw a timeout
    p = make(settings, api)
    job = await p.run(p.create_job(inputs(3)))
    assert job.status == JobStatus.PARTIALLY_FAILED and len(api.hospitals) == 3
    calls_before = api.create_calls
    await p.resume(job)
    assert api.create_calls == calls_before  # adopted, not re-created
    assert len(api.hospitals) == 3 and job.status == JobStatus.COMPLETED
    assert job.rows[1].hospital_id == api.hospitals[1]["id"]


@pytest.mark.asyncio
async def test_activation_failure_then_resume_only_activates(settings):
    api = FakeHospitalAPI()
    api.fail_activation = 1
    p = make(settings, api)
    job = await p.run(p.create_job(inputs(3)))
    assert job.status == JobStatus.FAILED and "activation failed" in job.error
    assert all(r.status == RowStatus.CREATED for r in job.rows)
    calls = api.create_calls
    await p.resume(job)
    assert api.create_calls == calls and job.status == JobStatus.COMPLETED and job.batch_activated


@pytest.mark.asyncio
async def test_resume_not_allowed_for_completed(settings):
    p = make(settings, FakeHospitalAPI())
    job = await p.run(p.create_job(inputs(1)))
    with pytest.raises(JobConflictError):
        await p.resume(job)


@pytest.mark.asyncio
async def test_rollback_deletes_upstream(settings):
    api = FakeHospitalAPI()
    p = make(settings, api)
    job = await p.run(p.create_job(inputs(3)))
    await p.rollback(job)
    assert job.status == JobStatus.ROLLED_BACK and api.hospitals == []
    assert all(r.status == RowStatus.ROLLED_BACK for r in job.rows)
    with pytest.raises(JobConflictError):
        await p.rollback(job)


@pytest.mark.asyncio
async def test_concurrency_is_bounded_and_faster_than_sequential(settings):
    api = FakeHospitalAPI(delay=0.05)
    p = make(settings, api)  # max_concurrency=5
    start = time.monotonic()
    job = await p.run(p.create_job(inputs(20)))
    elapsed = time.monotonic() - start
    assert job.status == JobStatus.COMPLETED
    assert api.max_in_flight == settings.max_concurrency
    assert elapsed < 20 * 0.05 / 2  # far quicker than 1s sequential (~0.2s expected)


@pytest.mark.asyncio
async def test_progress_events_published(settings):
    api = FakeHospitalAPI()
    store = JobStore()
    p = BulkProcessor(api, store, settings)
    job = p.create_job(inputs(3))
    q = store.subscribe(job.batch_id)
    await p.run(job)
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    names = [e["event"] for e in events]
    assert names[0] == "started" and names[-1] == "finished" and "activating" in names
    assert events[-1]["job"]["status"] == "completed"


@pytest.mark.asyncio
async def test_processing_time_recorded(settings):
    p = make(settings, FakeHospitalAPI(delay=0.02))
    job = await p.run(p.create_job(inputs(2)))
    assert job.to_response().processing_time_seconds > 0


@pytest.mark.asyncio
async def test_background_run(settings):
    p = make(settings, FakeHospitalAPI(delay=0.01))
    job = p.create_job(inputs(3))
    p.run_in_background(job)
    await asyncio.wait_for(job.task, timeout=2)
    assert job.status == JobStatus.COMPLETED


def test_store_evicts_oldest_terminal_jobs():
    from app.services.job_store import BulkJob

    store = JobStore(max_jobs=2)
    for i in range(3):
        j = BulkJob.from_inputs("b{}".format(i), inputs(1), None)
        j.status = JobStatus.COMPLETED
        store.add(j)
    assert store.get("b0") is None and store.get("b2") is not None
