from app.models import JobStatus


def test_seed_endpoint_creates_three_demo_batches(client, fake_api):
    r = client.post("/dev/seed")
    assert r.status_code == 200
    out = r.json()
    assert out["completed"]["status"] == "completed"
    assert out["partially_failed"]["status"] == "partially_failed"
    assert out["rolled_back"]["status"] == "rolled_back"
    assert len(client.get("/hospitals/bulk").json()) == 3
    # upstream holds 6 (completed, active) + 3 (partial, inactive); rollback batch removed
    assert len(fake_api.hospitals) == 9
    assert sum(1 for h in fake_api.hospitals if h["active"]) == 6


def test_seeded_partial_batch_can_be_resumed(client, fake_api):
    bid = client.post("/dev/seed").json()["partially_failed"]["batch_id"]
    job = client.get("/hospitals/bulk/{}".format(bid)).json()
    assert job["failed_hospitals"] == 1 and "simulated" in job["hospitals"][2]["error"]
    resumed = client.post("/hospitals/bulk/{}/resume".format(bid)).json()
    assert resumed["status"] == JobStatus.COMPLETED.value and resumed["batch_activated"]
    assert resumed["hospitals"][2]["attempts"] == 2


def test_directory_proxy_filters(client):
    client.post("/dev/seed")
    all_ = client.get("/hospitals/directory").json()
    assert all_["count"] == 9
    hits = client.get("/hospitals/directory", params={"search": "lakeside"}).json()
    assert hits["count"] == 1 and hits["items"][0]["name"] == "Demo Lakeside Heart Institute"
    assert client.get("/hospitals/directory", params={"active": "false"}).json()["count"] == 3


def test_seed_on_startup(settings, fake_api):
    import dataclasses, time
    from fastapi.testclient import TestClient
    from app.main import create_app

    app = create_app(dataclasses.replace(settings, seed_demo_data=True), client=fake_api)
    with TestClient(app) as c:
        for _ in range(100):
            if len(c.get("/hospitals/bulk").json()) == 3:
                break
            time.sleep(0.02)
        assert len(c.get("/hospitals/bulk").json()) == 3
