import dataclasses
import time

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import JobStatus
from app.services.job_store import JobStore
from app.services.processor import BulkProcessor
from app.services.seed import DEMO_BATCHES, seed_demo_data
from tests.conftest import FakeHospitalAPI

EXPECTED = {
    "completed": "completed",
    "completed_network": "completed",
    "completed_resumed": "completed",
    "partially_failed": "partially_failed",
    "rolled_back": "rolled_back",
}
# 6 + 8 + 4 active, 3 inactive (partial), rolled-back batch removed
ACTIVE, INACTIVE = 18, 3


def test_seed_endpoint_creates_all_demo_batches(client, fake_api):
    out = client.post("/dev/seed").json()
    assert {k: v["status"] for k, v in out.items()} == EXPECTED
    assert all(v["source"] == "created" for v in out.values())
    assert len(client.get("/hospitals/bulk").json()) == len(DEMO_BATCHES)
    assert sum(1 for h in fake_api.hospitals if h["active"]) == ACTIVE
    assert sum(1 for h in fake_api.hospitals if not h["active"]) == INACTIVE


def test_resumed_demo_batch_shows_recovery(client):
    bid = client.post("/dev/seed").json()["completed_resumed"]["batch_id"]
    job = client.get("/hospitals/bulk/{}".format(bid)).json()
    assert job["status"] == "completed" and job["resume_count"] == 1 and job["batch_activated"]
    assert max(h["attempts"] for h in job["hospitals"]) == 2


def test_seeded_partial_batch_can_be_resumed(client):
    bid = client.post("/dev/seed").json()["partially_failed"]["batch_id"]
    job = client.get("/hospitals/bulk/{}".format(bid)).json()
    assert job["failed_hospitals"] == 1 and "simulated" in job["hospitals"][2]["error"]
    resumed = client.post("/hospitals/bulk/{}/resume".format(bid)).json()
    assert resumed["status"] == JobStatus.COMPLETED.value and resumed["batch_activated"]


@pytest.mark.asyncio
async def test_reuse_restores_from_upstream_without_duplicates(settings):
    api = FakeHospitalAPI()
    first = await seed_demo_data(BulkProcessor(api, JobStore(), settings))
    count = len(api.hospitals)
    calls = api.create_calls

    # Simulate a restart: new empty job store, same upstream.
    p2 = BulkProcessor(api, JobStore(), settings)
    second = await seed_demo_data(p2, reuse_existing=True)
    assert len(api.hospitals) == count  # no new hospitals left behind upstream
    assert api.create_calls == calls + 3  # only the rolled-back demo is re-run (create + delete)
    for key in ("completed", "completed_network", "completed_resumed", "partially_failed"):
        assert second[key]["source"] == "restored"
        assert second[key]["batch_id"] == first[key]["batch_id"]
        assert second[key]["status"] == first[key]["status"]

    restored = p2.store.get(first["partially_failed"]["batch_id"])
    assert restored.failed == 1 and restored.status.is_resumable
    # The restored job is fully usable: resume it.
    await p2.resume(restored)
    assert restored.status == JobStatus.COMPLETED and restored.batch_activated
    assert p2.store.get(first["completed_resumed"]["batch_id"]).resume_count == 1


@pytest.mark.asyncio
async def test_reuse_creates_when_upstream_empty(settings):
    api = FakeHospitalAPI()
    out = await seed_demo_data(BulkProcessor(api, JobStore(), settings), reuse_existing=True)
    assert all(v["source"] == "created" for v in out.values())


@pytest.mark.asyncio
async def test_reuse_reflects_upstream_state_after_resume(settings):
    api = FakeHospitalAPI()
    p = BulkProcessor(api, JobStore(), settings)
    first = await seed_demo_data(p)
    await p.resume(p.store.get(first["partially_failed"]["batch_id"]))
    out = await seed_demo_data(BulkProcessor(api, JobStore(), settings), reuse_existing=True)
    assert out["partially_failed"]["status"] == "completed"  # truth comes from upstream


def test_directory_proxy_filters(client):
    client.post("/dev/seed")
    assert client.get("/hospitals/directory").json()["count"] == ACTIVE + INACTIVE
    hits = client.get("/hospitals/directory", params={"search": "lakeside heart"}).json()
    assert hits["count"] == 1 and hits["items"][0]["name"] == "Demo Lakeside Heart Institute"
    assert client.get("/hospitals/directory", params={"active": "false"}).json()["count"] == INACTIVE


def test_seed_on_startup(settings, fake_api):
    app = create_app(dataclasses.replace(settings, seed_demo_data=True), client=fake_api)
    with TestClient(app) as c:
        for _ in range(100):
            if len(c.get("/hospitals/bulk").json()) == len(DEMO_BATCHES):
                break
            time.sleep(0.02)
        assert len(c.get("/hospitals/bulk").json()) == len(DEMO_BATCHES)
