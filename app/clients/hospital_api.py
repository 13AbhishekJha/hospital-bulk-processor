"""Async client for the upstream Hospital Directory API.

* One shared ``httpx.AsyncClient`` (connection pooling / keep-alive) for the app lifetime.
* Automatic retries with exponential backoff + jitter for transient failures
  (network errors, timeouts, 429 and 5xx). 4xx errors are NOT retried - they will
  fail the same way every time.
"""
import asyncio
import logging
import random
from typing import Any, Dict, List, Optional

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


class HospitalAPIError(Exception):
    def __init__(self, message: str, status_code: Optional[int] = None, retryable: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


class HospitalAPIClient:
    def __init__(self, settings: Settings, client: Optional[httpx.AsyncClient] = None):
        self._settings = settings
        self._client = client or httpx.AsyncClient(
            base_url=settings.hospital_api_base_url,
            timeout=httpx.Timeout(settings.http_timeout_seconds),
            limits=httpx.Limits(
                max_connections=max(settings.max_concurrency * 2, 10),
                max_keepalive_connections=max(settings.max_concurrency, 5),
            ),
            trust_env=settings.http_trust_env,
            headers={"User-Agent": "hospital-bulk-processor/1.0"},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        attempts = self._settings.http_max_retries + 1
        last_exc: Optional[HospitalAPIError] = None
        for attempt in range(1, attempts + 1):
            try:
                resp = await self._client.request(method, url, **kwargs)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = HospitalAPIError(
                    "{}: {}".format(type(exc).__name__, exc or "network error"), retryable=True
                )
            else:
                if resp.status_code < 400:
                    return resp
                detail = _extract_detail(resp)
                retryable = resp.status_code in RETRYABLE_STATUS
                last_exc = HospitalAPIError(
                    "HTTP {}: {}".format(resp.status_code, detail),
                    status_code=resp.status_code,
                    retryable=retryable,
                )
                if not retryable:
                    raise last_exc

            if attempt < attempts:
                delay = self._settings.http_backoff_base_seconds * (2 ** (attempt - 1))
                delay += random.uniform(0, delay / 2)
                logger.warning(
                    "%s %s failed (attempt %d/%d): %s - retrying in %.2fs",
                    method, url, attempt, attempts, last_exc, delay,
                )
                await asyncio.sleep(delay)
        assert last_exc is not None
        raise last_exc

    # ---- Endpoints -----------------------------------------------------
    async def health(self) -> bool:
        try:
            resp = await self._client.get("/", timeout=10)
            return resp.status_code < 500
        except httpx.HTTPError:
            return False

    async def create_hospital(
        self, name: str, address: str, phone: Optional[str], batch_id: str
    ) -> Dict[str, Any]:
        payload = {"name": name, "address": address, "phone": phone, "creation_batch_id": batch_id}
        resp = await self._request("POST", "/hospitals/", json=payload)
        return resp.json()

    async def list_hospitals(self) -> List[Dict[str, Any]]:
        resp = await self._request("GET", "/hospitals/")
        return resp.json()

    async def get_batch(self, batch_id: str) -> List[Dict[str, Any]]:
        resp = await self._request("GET", "/hospitals/batch/{}".format(batch_id))
        return resp.json()

    async def activate_batch(self, batch_id: str) -> Any:
        resp = await self._request("PATCH", "/hospitals/batch/{}/activate".format(batch_id))
        return _safe_json(resp)

    async def delete_batch(self, batch_id: str) -> Any:
        resp = await self._request("DELETE", "/hospitals/batch/{}".format(batch_id))
        return _safe_json(resp)


def _safe_json(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except ValueError:
        return resp.text


def _extract_detail(resp: httpx.Response) -> str:
    body = _safe_json(resp)
    if isinstance(body, dict) and "detail" in body:
        detail = body["detail"]
        if isinstance(detail, list):
            return "; ".join(
                "{}: {}".format(".".join(str(p) for p in d.get("loc", [])), d.get("msg"))
                for d in detail
                if isinstance(d, dict)
            ) or str(detail)
        return str(detail)
    text = body if isinstance(body, str) else str(body)
    return text[:300]
