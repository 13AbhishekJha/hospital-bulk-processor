"""Pydantic schemas and domain enums for the bulk processor."""
from datetime import datetime
from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, Field


class RowStatus(str, Enum):
    PENDING = "pending"
    CREATING = "creating"
    CREATED = "created"  # created upstream (inactive), awaiting activation
    FAILED = "failed"
    CREATED_AND_ACTIVATED = "created_and_activated"
    ROLLED_BACK = "rolled_back"


class JobStatus(str, Enum):
    QUEUED = "queued"
    PROCESSING = "processing"
    ACTIVATING = "activating"
    COMPLETED = "completed"  # every row created and batch activated
    PARTIALLY_FAILED = "partially_failed"  # some rows failed -> batch left inactive, resumable
    FAILED = "failed"  # nothing created, or activation failed -> resumable
    ROLLED_BACK = "rolled_back"  # batch deleted upstream

    @property
    def is_terminal(self) -> bool:
        return self in (
            JobStatus.COMPLETED,
            JobStatus.PARTIALLY_FAILED,
            JobStatus.FAILED,
            JobStatus.ROLLED_BACK,
        )

    @property
    def is_resumable(self) -> bool:
        return self in (JobStatus.PARTIALLY_FAILED, JobStatus.FAILED)


class HospitalInput(BaseModel):
    row: int
    name: str
    address: str
    phone: Optional[str] = None


class ValidationIssue(BaseModel):
    row: Optional[int] = Field(None, description="1-based data row; null for file-level issues")
    field: Optional[str] = None
    message: str


class CSVValidationResult(BaseModel):
    valid: bool
    total_rows: int
    max_rows: int
    errors: List[ValidationIssue] = []
    warnings: List[ValidationIssue] = []
    preview: List[HospitalInput] = []


class HospitalResult(BaseModel):
    row: int
    hospital_id: Optional[int] = None
    name: str
    address: str
    phone: Optional[str] = None
    status: RowStatus
    error: Optional[str] = None
    attempts: int = 0


class ProgressInfo(BaseModel):
    total: int
    completed: int  # rows that reached a terminal per-row state in this pass
    succeeded: int
    failed: int
    percent: float


class BulkJobResponse(BaseModel):
    batch_id: str
    status: JobStatus
    total_hospitals: int
    processed_hospitals: int
    failed_hospitals: int
    processing_time_seconds: float
    batch_activated: bool
    resumable: bool
    resume_count: int
    error: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    progress: ProgressInfo
    hospitals: List[HospitalResult]


class BulkJobSummary(BaseModel):
    batch_id: str
    status: JobStatus
    total_hospitals: int
    processed_hospitals: int
    failed_hospitals: int
    batch_activated: bool
    created_at: datetime
    file_name: Optional[str] = None
