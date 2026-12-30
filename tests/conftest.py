import asyncio
import itertools
from typing import Any, Dict, List, Optional, Set

import pytest
from fastapi.testclient import TestClient

from app.clients.hospital_api import HospitalAPIError
from app.config import Settings
from app.main import create_app


class FakeHospitalAPI:
    """In-memory stand-in for the upstream Hospital Directory API.

    ``fail_names``: names whose create call fails (non-retryable 4xx-like).
    ``lost_response_names``: create succeeds upstream but the client sees a timeout.
    ``fail_activation``: number of activate calls that should fail before succeeding.
    """

    def __init__(self, delay: float = 0.0):
        self.hospitals: List[Dict[str, Any]] = []
        self._ids = itertools.count(1)
        self.fail_names: Set[str] = set()
        self.lost_response_names: Set[str] = set()
        self.fail_activation = 0
        self.delay = delay
        self.create_calls = 0
        self.max_in_flight = 0
        self._in_flight = 0

    async def health(self) -> bool:
        return True

    async def create_hospital(self, name: str, address: str, phone: Optional[str], batch_id: str) -> Dict[str, Any]:
        self.create_calls += 1
        self._in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self._in_flight)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            if name in self.fail_names:
                raise HospitalAPIError("HTTP 422: simulated failure", status_code=422)
            h = {
                "id": next(self._ids), "name": name, "address": address, "phone": phone,
                "creation_batch_id": batch_id, "active": False, "created_at": "2025-01-01T00:00:00Z",
            }
            self.hospitals.append(h)
            if name in self.lost_response_names:
                self.lost_response_names.discard(name)
                raise HospitalAPIError("ReadTimeout: simulated lost response", retryable=True)
            return h
        finally:
            self._in_flight -= 1

    async def list_hospitals(self) -> List[Dict[str, Any]]:
        return list(self.hospitals)

    async def get_batch(self, batch_id: str) -> List[Dict[str, Any]]:
        return [h for h in self.hospitals if h["creation_batch_id"] == batch_id]

    async def activate_batch(self, batch_id: str) -> Any:
        if self.fail_activation > 0:
            self.fail_activation -= 1
            raise HospitalAPIError("HTTP 503: activation unavailable", status_code=503, retryable=True)
        for h in self.hospitals:
            if h["creation_batch_id"] == batch_id:
                h["active"] = True
        return {"activated": True}

    async def delete_batch(self, batch_id: str) -> Any:
        self.hospitals = [h for h in self.hospitals if h["creation_batch_id"] != batch_id]
        return {"deleted": True}

    async def aclose(self) -> None:
        pass


@pytest.fixture
def settings() -> Settings:
    return Settings(
        hospital_api_base_url="http://upstream.test", http_timeout_seconds=5, http_max_retries=2,
        http_backoff_base_seconds=0.0, http_trust_env=False, max_concurrency=5, max_csv_rows=20,
        max_upload_bytes=1024 * 1024, max_jobs_retained=100,
    )


@pytest.fixture
def fake_api() -> FakeHospitalAPI:
    return FakeHospitalAPI()


@pytest.fixture
def client(settings, fake_api):
    app = create_app(settings, client=fake_api)  # type: ignore[arg-type]
    with TestClient(app) as c:
        yield c


def make_csv(n: int, header: str = "name,address,phone") -> bytes:
    lines = [header] + ["Hospital {0},{0} Main St,555-{0:04d}".format(i) for i in range(1, n + 1)]
    return ("\n".join(lines) + "\n").encode()
