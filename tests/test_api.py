"""Integration tests through the HTTP/WebSocket layer (upstream faked)."""
import time

from tests.conftest import make_csv


def upload(content: bytes, name: str = "h.csv"):
    return {"file": (name, content, "text/csv")}


def wait_terminal(client, batch_id, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        body = client.get("/hospitals/bulk/{}".format(batch_id)).json()
        if body["status"] in ("completed", "partially_failed", "failed", "rolled_back"):
            return body
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_bulk_create_sync_matches_spec(client, fake_api):
    r = client.post("/hospitals/bulk", files=upload(make_csv(3)))
    assert r.status_code == 200
    body = r.json()
    for key in ("batch_id", "total_hospitals", "processed_hospitals", "failed_hospitals",
                "processing_time_seconds", "batch_activated", "hospitals"):
        assert key in body
    assert body["total_hospitals"] == 3 and body["processed_hospitals"] == 3
    assert body["failed_hospitals"] == 0 and body["batch_activated"] is True
    h = body["hospitals"][0]
    assert h["row"] == 1 and h["hospital_id"] == 1 and h["name"] == "Hospital 1"
    assert h["status"] == "created_and_activated"


def test_bulk_create_async_and_poll(client):
    r = client.post("/hospitals/bulk?async=true", files=upload(make_csv(5)))
    assert r.status_code == 202
    bid = r.json()["batch_id"]
    body = wait_terminal(client, bid)
    assert body["status"] == "completed" and body["progress"]["percent"] == 100


def test_invalid_csv_returns_422_with_details(client, fake_api):
    r = client.post("/hospitals/bulk", files=upload(b"name,address\n,1 St\n"))
    assert r.status_code == 422
    assert r.json()["validation"]["errors"][0]["row"] == 1
    assert fake_api.create_calls == 0  # nothing sent upstream


def test_too_many_rows_rejected(client, fake_api):
    r = client.post("/hospitals/bulk", files=upload(make_csv(21)))
    assert r.status_code == 422 and fake_api.create_calls == 0


def test_non_csv_extension_rejected(client):
    r = client.post("/hospitals/bulk", files=upload(b"x", name="h.txt"))
    assert r.status_code == 415


def test_upload_size_limit(client):
    big = b"name,address\n" + b"A,B\n" * 400_000
    r = client.post("/hospitals/bulk/validate", files=upload(big))
    assert r.status_code == 413


def test_missing_file_field(client):
    assert client.post("/hospitals/bulk").status_code == 422


def test_validate_endpoint_does_not_create(client, fake_api):
    r = client.post("/hospitals/bulk/validate", files=upload(make_csv(4)))
    assert r.status_code == 200 and r.json()["valid"] and len(r.json()["preview"]) == 4
    assert fake_api.create_calls == 0


def test_resume_flow(client, fake_api):
    fake_api.fail_names = {"Hospital 2"}
    body = client.post("/hospitals/bulk", files=upload(make_csv(3))).json()
    assert body["status"] == "partially_failed" and body["batch_activated"] is False
    assert body["resumable"] is True and body["hospitals"][1]["status"] == "failed"
    fake_api.fail_names = set()
    r = client.post("/hospitals/bulk/{}/resume".format(body["batch_id"]))
    assert r.status_code == 200
    resumed = r.json()
    assert resumed["status"] == "completed" and resumed["batch_activated"] and resumed["resume_count"] == 1
    # second resume -> conflict
    assert client.post("/hospitals/bulk/{}/resume".format(body["batch_id"])).status_code == 409


def test_resume_async(client, fake_api):
    fake_api.fail_names = {"Hospital 1"}
    bid = client.post("/hospitals/bulk", files=upload(make_csv(2))).json()["batch_id"]
    fake_api.fail_names = set()
    assert client.post("/hospitals/bulk/{}/resume?async=true".format(bid)).status_code == 202
    assert wait_terminal(client, bid)["status"] == "completed"


def test_rollback(client, fake_api):
    bid = client.post("/hospitals/bulk", files=upload(make_csv(2))).json()["batch_id"]
    r = client.delete("/hospitals/bulk/{}".format(bid))
    assert r.status_code == 200 and r.json()["status"] == "rolled_back"
    assert fake_api.hospitals == []


def test_unknown_batch_404(client):
    assert client.get("/hospitals/bulk/nope").status_code == 404
    assert client.post("/hospitals/bulk/nope/resume").status_code == 404
    assert client.delete("/hospitals/bulk/nope").status_code == 404


def test_list_jobs_and_upstream_proxy(client):
    bid = client.post("/hospitals/bulk", files=upload(make_csv(2), name="mine.csv")).json()["batch_id"]
    jobs = client.get("/hospitals/bulk").json()
    assert jobs[0]["batch_id"] == bid and jobs[0]["file_name"] == "mine.csv"
    upstream = client.get("/hospitals/bulk/{}/upstream".format(bid)).json()
    assert len(upstream) == 2 and all(h["active"] for h in upstream)


def test_websocket_streams_progress(client, fake_api):
    fake_api.delay = 0.02
    bid = client.post("/hospitals/bulk?async=true", files=upload(make_csv(4))).json()["batch_id"]
    events = []
    with client.websocket_connect("/ws/bulk/{}".format(bid)) as ws:
        while True:
            msg = ws.receive_json()
            events.append(msg)
            if msg.get("job", {}).get("status") in ("completed", "partially_failed", "failed"):
                break
    assert events[0]["event"] == "snapshot"
    assert events[-1]["job"]["batch_activated"] is True


def test_websocket_unknown_batch(client):
    with client.websocket_connect("/ws/bulk/nope") as ws:
        assert ws.receive_json()["event"] == "error"


def test_health_and_ui(client):
    h = client.get("/health").json()
    assert h["status"] == "ok" and h["max_rows"] == 20
    ui = client.get("/")
    assert ui.status_code == 200 and "Hospital Bulk Processor" in ui.text
    assert client.get("/static/app.js").status_code == 200
