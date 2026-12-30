"""HTTP client tests using respx to mock the upstream API at the transport level."""
import httpx
import pytest
import respx

from app.clients.hospital_api import HospitalAPIClient, HospitalAPIError

BASE = "http://upstream.test"


@pytest.fixture
def api(settings):
    return HospitalAPIClient(settings)


@pytest.mark.asyncio
@respx.mock
async def test_create_sends_batch_id(api):
    route = respx.post(BASE + "/hospitals/").mock(
        return_value=httpx.Response(200, json={"id": 7, "name": "A", "address": "B"})
    )
    out = await api.create_hospital("A", "B", None, "batch-1")
    assert out["id"] == 7
    import json
    sent = json.loads(route.calls[0].request.content)
    assert sent == {"name": "A", "address": "B", "phone": None, "creation_batch_id": "batch-1"}
    await api.aclose()


@pytest.mark.asyncio
@respx.mock
async def test_retries_on_5xx_then_succeeds(api):
    route = respx.post(BASE + "/hospitals/").mock(
        side_effect=[httpx.Response(503), httpx.Response(502), httpx.Response(200, json={"id": 1})]
    )
    out = await api.create_hospital("A", "B", None, "b")
    assert out["id"] == 1 and route.call_count == 3
    await api.aclose()


@pytest.mark.asyncio
@respx.mock
async def test_retries_on_network_error(api):
    route = respx.post(BASE + "/hospitals/").mock(
        side_effect=[httpx.ConnectError("boom"), httpx.Response(200, json={"id": 2})]
    )
    assert (await api.create_hospital("A", "B", None, "b"))["id"] == 2 and route.call_count == 2
    await api.aclose()


@pytest.mark.asyncio
@respx.mock
async def test_gives_up_after_max_retries(api):
    route = respx.post(BASE + "/hospitals/").mock(return_value=httpx.Response(500, text="err"))
    with pytest.raises(HospitalAPIError) as ei:
        await api.create_hospital("A", "B", None, "b")
    assert ei.value.status_code == 500 and route.call_count == 3  # 1 + 2 retries
    await api.aclose()


@pytest.mark.asyncio
@respx.mock
async def test_does_not_retry_4xx_and_extracts_detail(api):
    route = respx.post(BASE + "/hospitals/").mock(
        return_value=httpx.Response(
            422, json={"detail": [{"loc": ["body", "name"], "msg": "too short", "type": "x"}]}
        )
    )
    with pytest.raises(HospitalAPIError) as ei:
        await api.create_hospital("", "B", None, "b")
    assert route.call_count == 1 and "body.name: too short" in str(ei.value)
    await api.aclose()


@pytest.mark.asyncio
@respx.mock
async def test_batch_endpoints(api):
    respx.patch(BASE + "/hospitals/batch/b1/activate").mock(return_value=httpx.Response(200, json={"ok": 1}))
    respx.get(BASE + "/hospitals/batch/b1").mock(return_value=httpx.Response(200, json=[{"id": 1}]))
    respx.delete(BASE + "/hospitals/batch/b1").mock(return_value=httpx.Response(200, json={"deleted": 1}))
    assert await api.activate_batch("b1") == {"ok": 1}
    assert await api.get_batch("b1") == [{"id": 1}]
    assert await api.delete_batch("b1") == {"deleted": 1}
    await api.aclose()
