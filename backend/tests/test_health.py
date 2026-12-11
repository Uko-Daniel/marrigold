import pytest


@pytest.mark.django_db
def test_healthz_is_ok(client):
    r = client.get("/api/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


@pytest.mark.django_db
def test_readyz_hits_the_db(client):
    r = client.get("/api/readyz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "db": "ok"}