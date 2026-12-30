"""Optional end-to-end test against the real Hospital Directory API.

Skipped by default. Run with:  RUN_LIVE_TESTS=1 pytest tests/test_live_e2e.py -v
It creates a batch, verifies activation upstream, then rolls it back (cleans up).
"""
import os

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app

pytestmark = pytest.mark.skipif(os.getenv("RUN_LIVE_TESTS") != "1", reason="set RUN_LIVE_TESTS=1")


def test_live_bulk_create_activate_and_rollback():
    csv = b"name,address,phone\nE2E Test Hospital A,1 Test Rd,555-0100\nE2E Test Hospital B,2 Test Rd,\n"
    with TestClient(create_app(get_settings())) as c:
        body = c.post("/hospitals/bulk", files={"file": ("e2e.csv", csv, "text/csv")}).json()
        assert body["status"] == "completed", body
        assert body["batch_activated"] is True and body["processed_hospitals"] == 2
        upstream = c.get("/hospitals/bulk/{}/upstream".format(body["batch_id"])).json()
        assert len(upstream) == 2 and all(h["active"] for h in upstream)
        assert c.delete("/hospitals/bulk/{}".format(body["batch_id"])).json()["status"] == "rolled_back"
