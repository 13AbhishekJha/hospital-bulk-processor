"""Demo data seeding.

Creates a few realistic batches through the *normal* processing pipeline, so the
in-memory job store and the upstream Hospital Directory API both hold data:

1. ``completed``        - a 6-hospital batch, created and activated.
2. ``partially_failed`` - a 4-hospital batch where one row fails (simulated upstream
                          outage). The batch stays inactive -> use it to try **resume**.
3. ``rolled_back``      - a 3-hospital batch that was created and then deleted -> shows rollback.

Trigger it with ``POST /dev/seed`` or by starting the app with ``SEED_DEMO_DATA=true``.
"""
import logging
from typing import Any, Dict, List, Optional, Set

from app.clients.hospital_api import HospitalAPIError
from app.models import HospitalInput
from app.services.processor import BulkProcessor

logger = logging.getLogger(__name__)

COMPLETED_BATCH = [
    ("Demo Metro General Hospital", "100 Central Ave, Springfield", "555-0101"),
    ("Demo Riverside Medical Center", "22 River Rd, Springfield", "555-0102"),
    ("Demo St. Lucy Children's Hospital", "7 Maple St, Shelbyville", "555-0103"),
    ("Demo Northgate Community Clinic", "450 North Blvd, Ogdenville", None),
    ("Demo Lakeside Heart Institute", "9 Lakeshore Dr, Capital City", "(555) 010-4000"),
    ("Demo Westfield Orthopedic Hospital", "31 West End, Springfield", "555-0106"),
]

PARTIAL_BATCH = [
    ("Demo Hillcrest Hospital", "12 Hill St, North Haverbrook", "555-0201"),
    ("Demo Pinecrest Rehab Center", "88 Pine Ave, North Haverbrook", "555-0202"),
    ("Demo Summit Cancer Care", "5 Summit Way, Brockway", "555-0203"),  # fails on first try
    ("Demo Valley Urgent Care", "301 Valley Rd, Brockway", None),
]
PARTIAL_FAIL_NAMES = {"Demo Summit Cancer Care"}

ROLLBACK_BATCH = [
    ("Demo Temporary Field Hospital A", "1 Fairground Ln, Springfield", "555-0301"),
    ("Demo Temporary Field Hospital B", "2 Fairground Ln, Springfield", "555-0302"),
    ("Demo Temporary Field Hospital C", "3 Fairground Ln, Springfield", None),
]


class _FailNamesClient:
    """Wraps the real client and makes ``create_hospital`` fail for given names."""

    def __init__(self, inner: Any, fail_names: Set[str]):
        self._inner = inner
        self._fail = set(fail_names)

    async def create_hospital(self, name: str, address: str, phone: Optional[str], batch_id: str):
        if name in self._fail:
            raise HospitalAPIError(
                "HTTP 503: simulated upstream outage (demo seed) - use Resume to retry",
                status_code=503, retryable=True,
            )
        return await self._inner.create_hospital(name, address, phone, batch_id)

    def __getattr__(self, item: str) -> Any:
        return getattr(self._inner, item)


def _inputs(rows) -> List[HospitalInput]:
    return [HospitalInput(row=i, name=n, address=a, phone=p) for i, (n, a, p) in enumerate(rows, start=1)]


async def seed_demo_data(processor: BulkProcessor) -> Dict[str, Any]:
    results: Dict[str, Any] = {}

    job = processor.create_job(_inputs(COMPLETED_BATCH), "demo_completed.csv")
    await processor.run(job)
    results["completed"] = {"batch_id": job.batch_id, "status": job.status.value}

    failing = BulkProcessor(_FailNamesClient(processor.client, PARTIAL_FAIL_NAMES), processor.store, processor.settings)  # type: ignore[arg-type]
    job = failing.create_job(_inputs(PARTIAL_BATCH), "demo_partial_failure.csv")
    await failing.run(job)
    results["partially_failed"] = {"batch_id": job.batch_id, "status": job.status.value}

    job = processor.create_job(_inputs(ROLLBACK_BATCH), "demo_rolled_back.csv")
    await processor.run(job)
    try:
        await processor.rollback(job)
    except Exception as exc:  # pragma: no cover - upstream hiccup
        logger.warning("Seed rollback failed: %s", exc)
    results["rolled_back"] = {"batch_id": job.batch_id, "status": job.status.value}

    logger.info("Demo data seeded: %s", results)
    return results
