"""Demo data seeding.

Builds a set of demo batches covering the main scenarios, so the job store (in memory)
and the Hospital Directory API both hold data you can explore:

=====================  ==========================================================
``completed``          6 hospitals, created and activated
``completed_network``  8 hospitals (quoted addresses, missing phones), activated
``completed_resumed``  4 hospitals; one failed on the first pass, the job was then
                       **resumed** and completed (``resume_count`` = 1)
``partially_failed``   4 hospitals, one fails (simulated 503) -> batch left inactive,
                       try **Resume** on it
``rolled_back``        3 hospitals created and then deleted -> shows rollback
=====================  ==========================================================

Two modes
---------
* ``reuse_existing=False`` (``POST /dev/seed``): always creates new batches.
* ``reuse_existing=True`` (startup with ``SEED_DEMO_DATA=true``): the job store is in
  memory and is wiped on every restart (Render free instances sleep and restart often).
  Instead of creating new hospitals upstream each time, the seeder first looks for
  demo batches that already exist in the Directory API and **rebuilds the jobs from
  them**. It only creates the batches that are missing, so restarts never add duplicates.
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

from app.clients.hospital_api import HospitalAPIError
from app.models import HospitalInput, JobStatus, RowStatus
from app.services.job_store import BulkJob
from app.services.processor import BulkProcessor

logger = logging.getLogger(__name__)

Row = Tuple[str, str, Optional[str]]
SIMULATED_ERROR = "HTTP 503: simulated upstream outage (demo seed) - use Resume to retry"


@dataclass(frozen=True)
class DemoBatch:
    key: str
    file_name: str
    rows: Sequence[Row]
    fail_names: FrozenSet[str] = field(default_factory=frozenset)
    resume_after: bool = False  # fail first, then resume (shows a recovered batch)
    rollback: bool = False

    @property
    def names(self) -> Set[str]:
        return {r[0] for r in self.rows}


DEMO_BATCHES: List[DemoBatch] = [
    DemoBatch(
        key="completed",
        file_name="demo_completed.csv",
        rows=[
            ("Demo Metro General Hospital", "100 Central Ave, Springfield", "555-0101"),
            ("Demo Riverside Medical Center", "22 River Rd, Springfield", "555-0102"),
            ("Demo St. Lucy Children's Hospital", "7 Maple St, Shelbyville", "555-0103"),
            ("Demo Northgate Community Clinic", "450 North Blvd, Ogdenville", None),
            ("Demo Lakeside Heart Institute", "9 Lakeshore Dr, Capital City", "(555) 010-4000"),
            ("Demo Westfield Orthopedic Hospital", "31 West End, Springfield", "555-0106"),
        ],
    ),
    DemoBatch(
        key="completed_network",
        file_name="demo_austin_network.csv",
        rows=[
            ("Demo Sunrise Regional Hospital", "1200 Sunrise Blvd, Austin TX", "512-555-0110"),
            ("Demo Bluebonnet Children's Clinic", "45 Bluebonnet Ln, Austin TX", "512-555-0111"),
            ("Demo Mercy Health, Downtown", "300 Congress Ave, Suite 4, Austin TX", "512-555-0112"),
            ("Demo Cedar Park Medical Center", "1401 Medical Pkwy, Cedar Park TX", None),
            ("Demo Round Rock Heart & Vascular", "2400 Round Rock Ave, Round Rock TX", "(512) 555-0114"),
            ("Demo Georgetown Rehab Institute", "800 Williams Dr, Georgetown TX", "512-555-0115"),
            ("Demo Pflugerville Family Practice", "15 Main St, Pflugerville TX", "512.555.0116"),
            ("Demo Lakeway Surgical Hospital", "100 Medical Dr, Lakeway TX", "512-555-0117"),
        ],
    ),
    DemoBatch(
        key="completed_resumed",
        file_name="demo_recovered_after_resume.csv",
        rows=[
            ("Demo Harbor View Hospital", "1 Harbor Way, Seaside", "555-0401"),
            ("Demo Bayfront Dialysis Center", "18 Bay St, Seaside", "555-0402"),
            ("Demo Coastal Women's Health", "240 Coast Hwy, Seaside", None),
            ("Demo Lighthouse Behavioral Health", "9 Beacon Rd, Seaside", "555-0404"),
        ],
        fail_names=frozenset({"Demo Bayfront Dialysis Center"}),
        resume_after=True,
    ),
    DemoBatch(
        key="partially_failed",
        file_name="demo_partial_failure.csv",
        rows=[
            ("Demo Hillcrest Hospital", "12 Hill St, North Haverbrook", "555-0201"),
            ("Demo Pinecrest Rehab Center", "88 Pine Ave, North Haverbrook", "555-0202"),
            ("Demo Summit Cancer Care", "5 Summit Way, Brockway", "555-0203"),
            ("Demo Valley Urgent Care", "301 Valley Rd, Brockway", None),
        ],
        fail_names=frozenset({"Demo Summit Cancer Care"}),
    ),
    DemoBatch(
        key="rolled_back",
        file_name="demo_rolled_back.csv",
        rows=[
            ("Demo Temporary Field Hospital A", "1 Fairground Ln, Springfield", "555-0301"),
            ("Demo Temporary Field Hospital B", "2 Fairground Ln, Springfield", "555-0302"),
            ("Demo Temporary Field Hospital C", "3 Fairground Ln, Springfield", None),
        ],
        rollback=True,
    ),
]


class _FailNamesClient:
    """Wraps the real client and makes ``create_hospital`` fail for the given names."""

    def __init__(self, inner: Any, fail_names: Set[str]):
        self._inner = inner
        self._fail = set(fail_names)

    async def create_hospital(self, name: str, address: str, phone: Optional[str], batch_id: str):
        if name in self._fail:
            raise HospitalAPIError(SIMULATED_ERROR, status_code=503, retryable=True)
        return await self._inner.create_hospital(name, address, phone, batch_id)

    def __getattr__(self, item: str) -> Any:
        return getattr(self._inner, item)


def _inputs(rows: Sequence[Row]) -> List[HospitalInput]:
    return [HospitalInput(row=i, name=n, address=a, phone=p) for i, (n, a, p) in enumerate(rows, start=1)]


def _parse_ts(raw: Any) -> Optional[datetime]:
    if not raw:
        return None
    try:
        ts = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


# ---- create --------------------------------------------------------------------
async def _create(processor: BulkProcessor, demo: DemoBatch) -> BulkJob:
    runner = processor
    if demo.fail_names:
        runner = BulkProcessor(
            _FailNamesClient(processor.client, set(demo.fail_names)),  # type: ignore[arg-type]
            processor.store, processor.settings,
        )
    job = runner.create_job(_inputs(demo.rows), demo.file_name)
    await runner.run(job)
    if demo.resume_after and job.status.is_resumable:
        await processor.resume(job)  # real client: the failed row now succeeds
    if demo.rollback:
        await processor.rollback(job)
    return job


# ---- restore from upstream -----------------------------------------------------
def _find_upstream_batch(
    demo: DemoBatch, batches: Dict[str, List[Dict[str, Any]]], taken: Set[str]
) -> Optional[str]:
    """Newest upstream batch whose hospitals all belong to ``demo`` and that holds at
    least every row that was meant to succeed."""
    required = demo.names - set(demo.fail_names) if not demo.resume_after else demo.names
    best: Optional[Tuple[datetime, str]] = None
    for bid, hospitals in batches.items():
        if bid in taken:
            continue
        names = {h.get("name") for h in hospitals}
        if not names or not names <= demo.names or not required <= names:
            continue
        newest = max(
            (_parse_ts(h.get("created_at")) or datetime.min.replace(tzinfo=timezone.utc)) for h in hospitals
        )
        if best is None or newest > best[0]:
            best = (newest, bid)
    return best[1] if best else None


def _restore(processor: BulkProcessor, demo: DemoBatch, batch_id: str, hospitals: List[Dict[str, Any]]) -> BulkJob:
    by_name = {h.get("name"): h for h in hospitals}
    job = BulkJob.from_inputs(batch_id, _inputs(demo.rows), demo.file_name)
    stamps = [t for t in (_parse_ts(h.get("created_at")) for h in hospitals) if t]
    if stamps:
        job.created_at = min(stamps)
    for row in job.rows:
        h = by_name.get(row.name)
        row.attempts = 1
        if h is None:
            row.status = RowStatus.FAILED
            row.error = SIMULATED_ERROR
            continue
        row.hospital_id = h.get("id")
        row.status = RowStatus.CREATED_AND_ACTIVATED if h.get("active") else RowStatus.CREATED
    if demo.resume_after:
        job.resume_count = 1
        for row in job.rows:
            if row.name in demo.fail_names:
                row.attempts = 2

    if any(r.status == RowStatus.FAILED for r in job.rows):
        job.status = JobStatus.PARTIALLY_FAILED
        job.error = "{} of {} hospitals failed; batch left inactive. Resume to retry.".format(
            job.failed, len(job.rows)
        )
    elif all(r.status == RowStatus.CREATED_AND_ACTIVATED for r in job.rows):
        job.status = JobStatus.COMPLETED
        job.batch_activated = True
    else:
        job.status = JobStatus.FAILED
        job.error = "All hospitals created but the batch is not active. Resume to activate."
    processor.store.add(job)
    return job


async def seed_demo_data(processor: BulkProcessor, reuse_existing: bool = False) -> Dict[str, Any]:
    batches: Dict[str, List[Dict[str, Any]]] = {}
    if reuse_existing:
        try:
            for h in await processor.client.list_hospitals():
                bid = h.get("creation_batch_id")
                if bid and str(h.get("name", "")).startswith("Demo "):
                    batches.setdefault(str(bid), []).append(h)
        except HospitalAPIError as exc:
            logger.warning("Could not read upstream hospitals, creating demo data instead: %s", exc)

    results: Dict[str, Any] = {}
    taken: Set[str] = {j.batch_id for j in processor.store.list()}
    for demo in DEMO_BATCHES:
        bid = None if demo.rollback or not reuse_existing else _find_upstream_batch(demo, batches, taken)
        try:
            if bid:
                job = _restore(processor, demo, bid, batches[bid])
                source = "restored"
            else:
                job = await _create(processor, demo)
                source = "created"
        except Exception as exc:  # one failing demo batch must not stop the others
            logger.warning("Demo batch %s failed: %s", demo.key, exc)
            results[demo.key] = {"error": str(exc)}
            continue
        taken.add(job.batch_id)
        results[demo.key] = {"batch_id": job.batch_id, "status": job.status.value, "source": source}

    logger.info("Demo data ready: %s", results)
    return results
