"""HTTP + WebSocket routes for the bulk processor."""
import asyncio
from typing import List, Optional

from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

from app.clients.hospital_api import HospitalAPIError
from app.models import BulkJobResponse, BulkJobSummary, CSVValidationResult
from app.services.csv_parser import parse_and_validate
from app.services.processor import BulkProcessor, JobConflictError
from app.services.seed import seed_demo_data

router = APIRouter()


def _processor(request: Request) -> BulkProcessor:
    return request.app.state.processor


async def _read_upload(request: Request, file: UploadFile) -> bytes:
    settings = request.app.state.settings
    if file.filename and not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=415, detail="Only .csv files are accepted")
    raw = await file.read(settings.max_upload_bytes + 1)
    if len(raw) > settings.max_upload_bytes:
        raise HTTPException(
            status_code=413,
            detail="File too large (max {} bytes)".format(settings.max_upload_bytes),
        )
    return raw


@router.post(
    "/hospitals/bulk/validate",
    response_model=CSVValidationResult,
    tags=["bulk"],
    summary="Validate a CSV without creating anything",
)
async def validate_csv(request: Request, file: UploadFile = File(...)) -> CSVValidationResult:
    raw = await _read_upload(request, file)
    result, _ = parse_and_validate(raw, request.app.state.settings.max_csv_rows)
    return result


@router.post(
    "/hospitals/bulk",
    response_model=BulkJobResponse,
    tags=["bulk"],
    summary="Bulk create hospitals from a CSV (name,address,phone)",
    responses={
        202: {"description": "Accepted (async=true); poll GET /hospitals/bulk/{batch_id} or use the WebSocket"},
        422: {"description": "CSV validation failed"},
    },
)
async def bulk_create(
    request: Request,
    file: UploadFile = File(..., description="CSV with columns name,address,phone (phone optional)"),
    async_mode: bool = Query(
        False, alias="async",
        description="Return immediately with the batch id and process in the background",
    ),
):
    processor = _processor(request)
    raw = await _read_upload(request, file)
    validation, hospitals = parse_and_validate(raw, request.app.state.settings.max_csv_rows)
    if not validation.valid:
        return JSONResponse(
            status_code=422,
            content={"detail": "CSV validation failed", "validation": validation.model_dump(mode="json")},
        )

    job = processor.create_job(hospitals, file.filename)
    if async_mode:
        processor.run_in_background(job)
        return JSONResponse(status_code=202, content=job.to_response().model_dump(mode="json"))
    await processor.run(job)
    return job.to_response()


@router.get("/hospitals/bulk", response_model=List[BulkJobSummary], tags=["bulk"], summary="List bulk jobs")
async def list_jobs(request: Request) -> List[BulkJobSummary]:
    return [j.to_summary() for j in _processor(request).store.list()]


def _get_job_or_404(request: Request, batch_id: str):
    job = _processor(request).store.get(batch_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Batch '{}' not found".format(batch_id))
    return job


@router.get(
    "/hospitals/bulk/{batch_id}",
    response_model=BulkJobResponse,
    tags=["bulk"],
    summary="Get job status / progress (polling)",
)
async def get_job(request: Request, batch_id: str) -> BulkJobResponse:
    return _get_job_or_404(request, batch_id).to_response()


@router.post(
    "/hospitals/bulk/{batch_id}/resume",
    response_model=BulkJobResponse,
    tags=["bulk"],
    summary="Resume a failed / partially failed job (retries only failed rows, then activates)",
)
async def resume_job(
    request: Request,
    batch_id: str,
    async_mode: bool = Query(False, alias="async"),
):
    job = _get_job_or_404(request, batch_id)
    try:
        await _processor(request).resume(job, background=async_mode)
    except JobConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if async_mode:
        return JSONResponse(status_code=202, content=job.to_response().model_dump(mode="json"))
    return job.to_response()


@router.delete(
    "/hospitals/bulk/{batch_id}",
    response_model=BulkJobResponse,
    tags=["bulk"],
    summary="Roll back: delete every hospital of this batch upstream",
)
async def rollback_job(request: Request, batch_id: str) -> BulkJobResponse:
    job = _get_job_or_404(request, batch_id)
    try:
        await _processor(request).rollback(job)
    except JobConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except HospitalAPIError as exc:
        raise HTTPException(status_code=502, detail="Upstream delete failed: {}".format(exc))
    return job.to_response()


@router.get("/hospitals/bulk/{batch_id}/upstream", tags=["bulk"], summary="Proxy GET /hospitals/batch/{batch_id}")
async def upstream_batch(request: Request, batch_id: str):
    _get_job_or_404(request, batch_id)
    try:
        return await _processor(request).client.get_batch(batch_id)
    except HospitalAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.get(
    "/hospitals/directory",
    tags=["upstream"],
    summary="Proxy GET /hospitals/ on the Directory API (optionally filter by name)",
)
async def directory(
    request: Request,
    search: Optional[str] = Query(None, description="Case-insensitive substring match on name"),
    active: Optional[bool] = Query(None),
    limit: int = Query(100, ge=1, le=1000),
):
    try:
        items = await _processor(request).client.list_hospitals()
    except HospitalAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    if search:
        items = [h for h in items if search.lower() in str(h.get("name", "")).lower()]
    if active is not None:
        items = [h for h in items if bool(h.get("active")) == active]
    return {"count": len(items), "items": items[-limit:][::-1]}


@router.post(
    "/dev/seed",
    tags=["dev"],
    summary="Seed demo batches (3 completed, 1 partially_failed -> try resume, 1 rolled_back)",
)
async def seed(
    request: Request,
    reuse: bool = Query(
        False,
        description="Rebuild jobs from demo batches already in the Directory API instead of creating new ones",
    ),
):
    return await seed_demo_data(_processor(request), reuse_existing=reuse)


@router.websocket("/ws/bulk/{batch_id}")
async def job_progress_ws(websocket: WebSocket, batch_id: str, heartbeat: Optional[float] = 15.0):
    """Streams ``{"event": ..., "job": {...}}`` snapshots until the job is terminal."""
    processor: BulkProcessor = websocket.app.state.processor
    await websocket.accept()
    job = processor.store.get(batch_id)
    if job is None:
        await websocket.send_json({"event": "error", "detail": "Batch not found"})
        await websocket.close(code=4404)
        return
    queue = processor.store.subscribe(batch_id)
    try:
        await websocket.send_json({"event": "snapshot", "job": job.to_response().model_dump(mode="json")})
        # Keep the socket open across resumes; client decides when to close.
        while True:
            try:
                msg = await asyncio.wait_for(queue.get(), timeout=heartbeat)
            except asyncio.TimeoutError:
                await websocket.send_json({"event": "heartbeat"})
                continue
            await websocket.send_json(msg)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        processor.store.unsubscribe(batch_id, queue)
