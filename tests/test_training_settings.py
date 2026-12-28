"""Moduł treningowy, etap 1: limity tętna na serwerze, forma z bazy, wejście mimo braku treningów."""
import json
from datetime import timedelta

import pytest

import fitness
import store
from conftest import EMAIL, TODAY, FakeGarmin
from training import service as training

NONE = {"hr_cap": None, "hr_rest": None, "hr_max": None}


def post(client, token, path, body=None):
    return client.post(f"/api/training/{path}", json=body or {}, headers={"Authorization": f"Bearer {token}"})


@pytest.fixture
def no_activities(monkeypatch):
    monkeypatch.setattr(FakeGarmin, "_activities", lambda self, a, b: [])


# --- limity ------------------------------------------------------------------

def test_cap_survives_login_from_new_browser(analyze):
    analyze(hr_cap=140)
    j = analyze().json()                              # nowa przeglądarka: puste pola
    assert j["settings"]["hr_cap"] == 140
    assert j["kpi"]["hr_cap"]["cap"] == 140 and j["kpi"]["hr_ref"] == 140


def test_typed_value_updates_only_that_field(analyze):
    analyze(hr_cap=140, user_hr_max=175)
    j = analyze(hr_cap=130).json()
    assert j["settings"] == {"hr_cap": 130, "hr_rest": None, "hr_max": 175}
    assert j["debug"]["hr_max"] == 175


def test_remembered_values_never_overwrite_saved_ones(analyze):
    assert analyze(hr_cap=140, hr_remembered="true").json()["settings"]["hr_cap"] == 140    # pierwsze przeniesienie
    s = analyze(hr_cap=160, user_hr_max=170, hr_remembered="true").json()["settings"]       # stara wartość z laptopa
    assert s == {"hr_cap": 140, "hr_rest": None, "hr_max": 170}


def test_wrong_password_does_not_change_limits(analyze):
    analyze(hr_cap=140)
    assert analyze(password="zle", hr_cap=200).status_code == 401
    assert training.load(EMAIL)["hr_cap"] == 140


@pytest.mark.parametrize("bad", [{"hr_cap": 20}, {"user_hr_rest": 200}, {"user_hr_max": 60},
                                 {"user_hr_rest": 60, "hr_cap": 0}])
def test_nonsense_rejected_before_login(analyze, garmin, bad):
    assert analyze(**bad).status_code == 422
    assert garmin.sso == [] and garmin.calls == []


def test_value_conflicting_with_saved_one_is_422_and_not_saved(analyze):
    analyze(user_hr_rest=95)
    r = analyze(hr_cap=90)
    assert r.status_code == 422 and "Limit tętna" in r.json()["detail"]
    assert training.load(EMAIL)["hr_cap"] is None


def test_tab_can_change_and_remove(client, analyze):
    token = analyze(hr_cap=140).json()["session"]
    assert post(client, token, "state").json()["settings"]["hr_cap"] == 140
    assert post(client, token, "settings", {**NONE, "hr_cap": 130}).json()["settings"]["hr_cap"] == 130
    assert post(client, token, "settings", {**NONE, "hr_cap": 500}).status_code == 422
    assert post(client, token, "settings", {"hr_max": 170}).status_code == 422     # niekompletne nie kasuje limitu
    assert training.load(EMAIL)["hr_cap"] == 130
    assert post(client, token, "settings", NONE).json()["settings"] == NONE
    assert analyze().json()["kpi"]["hr_cap"] is None


def test_endpoints_need_session_and_make_no_garmin_calls(client, analyze, garmin):
    assert client.post("/api/training/state").status_code == 401
    assert client.post("/api/training/settings", json=NONE).status_code == 401
    token = analyze().json()["session"]
    garmin.calls.clear()
    assert post(client, token, "state").status_code == 200
    assert post(client, token, "settings", NONE).status_code == 200
    assert garmin.calls == []


# --- forma na dziś ------------------------------------------------------------

def test_fitness_state_is_for_today_whatever_range_was_analyzed(analyze):
    now = analyze(days=90).json()
    analyze(days=10, end_offset=40)
    f = fitness.fitness_state(EMAIL, TODAY, NONE)
    json.dumps(f, allow_nan=False)
    for key in ("vdot", "ctl", "tsb", "rhr_7d", "rhr_alert", "hr_ref"):
        assert f["kpi"][key] == now["kpi"][key], key
    assert f["no_training"] is None and f["last"]["hrv"] == f["last"]["rhr"] == str(TODAY)
    assert f["hrv"]["hrv_lower"] < f["hrv"]["hrv_7d"] < f["hrv"]["hrv_upper"]


def test_fitness_state_reports_stale_hrv(analyze):
    analyze()
    since = str(TODAY - timedelta(days=5))
    with store.connect() as db:
        db.execute("UPDATE daily SET hrv=NULL WHERE date >= ?", (since,))
    f = fitness.fitness_state(EMAIL, TODAY, NONE)
    assert f["last"]["hrv"] == str(TODAY - timedelta(days=6))


def test_fitness_state_on_empty_database():
    f = fitness.fitness_state(EMAIL, TODAY, NONE)
    json.dumps(f, allow_nan=False)
    assert f["no_training"] and f["last"] == {"activity": None, "rhr": None, "hrv": None}
    assert f["hrv"]["hrv_7d"] is None and f["hr_max"] == 185


# --- brak treningów -----------------------------------------------------------

def test_no_training_still_logs_in_and_shows_health(client, analyze, no_activities):
    r = analyze(days=60, hr_cap=140, waist_cm=98)
    assert r.status_code == 200, r.text
    j = r.json()
    json.dumps(j, allow_nan=False)
    assert "Brak" in j["no_training"] and j["session"] and j["settings"]["hr_cap"] == 140
    assert j["kpi"]["rhr_7d"] and j["kpi"]["weight"] and j["kpi"]["waist"]
    assert len(j["dates"]) == len(j["hrv_7d"]) == len(j["ef"]) == 61 and j["hrv_7d"][-1]
    assert post(client, j["session"], "state").json()["fitness"]["no_training"]
    r = client.post("/api/nutrition/state", json={}, headers={"Authorization": f"Bearer {j['session']}"})
    assert r.status_code == 200, r.text


def test_training_before_range_keeps_detected_max_hr(analyze):
    """Przerwa: treningi są tylko przed zakresem – HR max nadal z historii, nie domyślne 185."""
    analyze(days=90)
    with store.connect() as db:
        db.execute("DELETE FROM activities WHERE start_date >= ?", (str(TODAY - timedelta(days=30)),))
    r = fitness.compute(EMAIL, TODAY - timedelta(days=20), TODAY, NONE)
    assert r["no_training"] and r["debug"]["hr_max"] == 176
