"""Zapamiętane urządzenie i poranne odświeżenie: bez hasła, bez SSO, najmniej zapytań."""
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

import garmin_session as gs
import main
import store
from conftest import EMAIL, PASSWORD, TODAY

RECENT = (str(TODAY - timedelta(days=3)), str(TODAY))


@pytest.fixture
def client() -> TestClient:
    return TestClient(main.app, base_url="https://testserver")     # ciasteczko Secure


def age_data(seconds=3600):
    """Udaje, że ostatnia synchronizacja była dawniej."""
    store.set_meta(EMAIL, "act_tail_at", time.time() - seconds)
    with store.connect() as db:
        db.execute("UPDATE daily SET hrv_fetched_at = hrv_fetched_at - ?, rhr_fetched_at = rhr_fetched_at - ?", (seconds, seconds))


def auth(session):
    return {"Authorization": f"Bearer {session}"}


def refresh(client, session):
    return client.post("/api/training/refresh", headers=auth(session))


def analyze_by_session(client, session):
    return client.post("/api/analyze", headers=auth(session),
                       data={"start_date": str(TODAY - timedelta(days=60)), "end_date": str(TODAY)})


# --- urządzenie ------------------------------------------------------------------

def test_device_is_remembered_only_on_request(analyze, client):
    r = analyze()
    assert "set-cookie" not in r.headers
    assert client.post("/api/resume").json() == {"session": None, "email": None}


def test_cookie_is_protected_and_only_hash_is_stored(analyze, client):
    header = analyze(remember="true").headers["set-cookie"].lower()
    for flag in ("httponly", "secure", "samesite=strict", "path=/", f"max-age={gs.DEVICE_TTL_S}"):
        assert flag in header
    assert "domain" not in header
    token = client.cookies[main.DEVICE_COOKIE]
    with store.connect() as db:
        assert token not in "\n".join(db.iterdump())


def test_remembered_device_resumes_without_garmin(analyze, client, garmin):
    analyze(remember="true")
    garmin.calls.clear()
    r = client.post("/api/resume").json()
    assert r["email"] == EMAIL and garmin.calls == []
    assert client.post("/api/training/state", headers=auth(r["session"])).status_code == 200


def test_device_token_is_not_a_session(analyze, client):
    analyze(remember="true")
    token = client.cookies[main.DEVICE_COOKIE]
    assert client.post("/api/training/state", headers=auth(token)).status_code == 401


def test_logout_forgets_device_on_server(analyze, client):
    session = analyze(remember="true").json()["session"]
    token = client.cookies[main.DEVICE_COOKIE]
    client.post("/api/logout", headers=auth(session))
    assert main.DEVICE_COOKIE not in client.cookies
    assert gs.device_email(token) is None                      # skradziona kopia też nie zadziała


def test_login_without_remember_forgets_previous_device(analyze, client):
    analyze(remember="true")
    token = client.cookies[main.DEVICE_COOKIE]
    analyze()
    assert gs.device_email(token) is None and main.DEVICE_COOKIE not in client.cookies


def test_failed_login_neither_remembers_nor_forgets(analyze, client):
    assert "set-cookie" not in analyze(password="zle", remember="true").headers
    analyze(remember="true")
    token = client.cookies[main.DEVICE_COOKIE]
    analyze(password="zle")
    assert gs.device_email(token) == EMAIL


def test_device_expires(analyze, client):
    analyze(remember="true")
    with store.connect() as db:
        db.execute("UPDATE devices SET expires_at=?", (time.time() - 1,))
    assert client.post("/api/resume").json()["session"] is None


def test_password_change_forgets_all_devices(analyze, client, garmin):
    analyze(remember="true")
    token = client.cookies[main.DEVICE_COOKIE]
    garmin.password = "nowe-haslo"
    client.cookies.clear()                                      # logowanie z innego urządzenia
    assert analyze(password="nowe-haslo").status_code == 200
    assert gs.device_email(token) is None


# --- odświeżenie --------------------------------------------------------------------

def test_refresh_takes_three_requests(analyze, client, garmin):
    session = analyze().json()["session"]
    age_data()
    garmin.calls.clear()
    r = refresh(client, session)
    assert r.status_code == 200 and r.json()["calls"] == 3
    assert sorted(garmin.calls) == [("acts", *RECENT), ("hrv_range", *RECENT), ("rhr", *RECENT)]
    assert r.json()["state"]["today"] == str(TODAY)


def test_refresh_right_after_does_not_touch_garmin(analyze, client, garmin):
    session = analyze().json()["session"]
    gs._sessions.clear()
    garmin.calls.clear()
    r = refresh(client, session).json()
    assert r["calls"] == 0 and garmin.calls == [] and "świeże" in r["note"]


def test_refresh_after_restart_uses_tokens_not_sso(analyze, client, garmin):
    session = analyze().json()["session"]
    age_data()
    gs._sessions.clear()
    garmin.calls.clear()
    assert refresh(client, session).status_code == 200
    assert garmin.kinds()[0] == "login_tokens" and garmin.sso == [PASSWORD]


def test_refresh_without_tokens_asks_for_login(analyze, client, garmin):
    session = analyze().json()["session"]
    age_data()
    gs._sessions.clear()
    (gs._token_dir(EMAIL) / "garmin_tokens.json").unlink()
    garmin.calls.clear()
    r = refresh(client, session)
    assert r.status_code == 403 and "ponowne logowanie" in r.json()["detail"]
    assert garmin.calls == [] and garmin.sso == [PASSWORD]


def test_refresh_needs_session_and_respects_cooldown(analyze, client, garmin):
    assert refresh(client, "cudzy").status_code == 401
    session = analyze().json()["session"]
    age_data()
    garmin.rate_limit = True
    assert refresh(client, session).status_code == 429
    garmin.rate_limit = False
    garmin.calls.clear()
    assert refresh(client, session).status_code == 429 and garmin.calls == []


def test_refresh_waits_for_running_analysis(analyze, client):
    session = analyze().json()["session"]
    age_data()
    with main._analysis_lock:
        assert refresh(client, session).status_code == 429
    assert refresh(client, session).status_code == 200            # blokada zwolniona


def test_refresh_says_when_last_night_is_missing(analyze, client, monkeypatch):
    from conftest import FakeGarmin
    session = analyze().json()["session"]
    age_data()
    with store.connect() as db:
        db.execute("UPDATE daily SET rhr=NULL, hrv=NULL WHERE date=?", (str(TODAY),))
    monkeypatch.setattr(FakeGarmin, "get_rhr_daily", lambda self, a, b: [])
    monkeypatch.setattr(FakeGarmin, "get_hrv_data_range", lambda self, a, b: {"hrvSummaries": []})
    assert "zsynchronizuj zegarek" in refresh(client, session).json()["note"]


# --- dashboard bez hasła --------------------------------------------------------------

def test_dashboard_by_session_keeps_device(analyze, client, garmin):
    analyze(remember="true")
    token = client.cookies[main.DEVICE_COOKIE]
    gs._sessions.clear()
    r = analyze_by_session(client, client.post("/api/resume").json()["session"])
    assert r.status_code == 200 and r.json()["kpi"] and garmin.sso == [PASSWORD]
    assert gs.device_email(token) == EMAIL


def test_dashboard_without_password_needs_session(analyze, client, garmin):
    analyze()
    garmin.calls.clear()
    assert analyze_by_session(client, "cudzy").status_code == 401
    assert analyze(password="").status_code == 401 and garmin.calls == []
