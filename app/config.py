"""Application configuration, read from environment variables.

Every knob has a sensible default so the service runs with zero config.
"""
import os
from dataclasses import dataclass, field


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    # Upstream Hospital Directory API
    hospital_api_base_url: str = field(
        default_factory=lambda: os.getenv(
            "HOSPITAL_API_BASE_URL", "https://hospital-directory.onrender.com"
        ).rstrip("/")
    )
    # Per-request timeout (seconds). Render free tier can cold-start slowly.
    http_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("HTTP_TIMEOUT_SECONDS", "60"))
    )
    # Retries for transient upstream errors (network / 429 / 5xx)
    http_max_retries: int = field(default_factory=lambda: int(os.getenv("HTTP_MAX_RETRIES", "3")))
    http_backoff_base_seconds: float = field(
        default_factory=lambda: float(os.getenv("HTTP_BACKOFF_BASE_SECONDS", "0.5"))
    )
    # Whether httpx should honour HTTP(S)_PROXY env vars
    http_trust_env: bool = field(default_factory=lambda: _env_bool("HTTP_TRUST_ENV", True))

    # Bulk processing
    max_concurrency: int = field(default_factory=lambda: int(os.getenv("BULK_MAX_CONCURRENCY", "10")))
    max_csv_rows: int = field(default_factory=lambda: int(os.getenv("BULK_MAX_ROWS", "20")))
    max_upload_bytes: int = field(
        default_factory=lambda: int(os.getenv("BULK_MAX_UPLOAD_BYTES", str(1024 * 1024)))
    )
    # How many finished jobs to keep in memory before evicting the oldest
    max_jobs_retained: int = field(default_factory=lambda: int(os.getenv("BULK_MAX_JOBS", "500")))
    # Seed demo batches on startup (also available on demand via POST /dev/seed)
    seed_demo_data: bool = field(default_factory=lambda: _env_bool("SEED_DEMO_DATA", False))


def get_settings() -> Settings:
    return Settings()
