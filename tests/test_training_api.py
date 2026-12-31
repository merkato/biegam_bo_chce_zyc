"""Zakładka „Trening” od strony endpointów: grafik, plan, karta „Dziś”."""
import json
from datetime import timedelta

import pytest

import fitness
import metrics
import store
from conftest import EMAIL, TODAY, FakeGarmin
from test_training_settings import NONE, post
from training import engine, schema
from training import service as training

MON = engine.monday(TODAY)
FREE = {"days": [{"shift": "free"}] * 7, "place": None}


def prefs(**kw):
    return schema.Prefs(**{"mode": "return", **kw}).model_dump(mode="json")


@pytest.fixture
def tab(client, analyze):
    """(post do /api/training/*) po zalogowaniu, bez aktywności w bazie i ze zdrowymi sygnałami."""
    token = analyze(hr_cap=140).json()["session"]
    with store.connect() as db:
        db.execute("DELETE FROM activities")
        db.execute("UPDATE daily SET rhr=50, hrv=42")

    def call(path, body=None, code=200):
        r = post(client, token, path, body)
        assert r.status_code == code, r.text
        json.dumps(r.json(), allow_nan=False)
        return r.json()
    return call


def plan_with_today(monkeypatch=None):
    """Zapisany plan z treningiem na dziś, niezależnie od dnia tygodnia."""
    s = {**engine.ladder_session(1), "window": None}
    store.save_training("training_plans", EMAIL, str(MON), {"v": engine.PLAN_VERSION, "monday": str(MON), "mode": "return",
                                                            "light": False, "why": "Test", "sessions": {str(TODAY): s}})
    return s


def activity(minutes, kind="running", hr=120, day=TODAY, aid=1):
    store.save_activities(EMAIL, [{"activityId": aid, "activityType": {"typeKey": kind}, "startTimeLocal": f"{day} 07:00:00",
                                   "duration": minutes * 60, "movingDuration": minutes * 60, "averageHR": 110, "maxHR": hr,
                                   "averageSpeed": 2.0}])


def test_starts_paused_and_never_leaves_pause_alone(tab):
    st = tab("state")
    assert st["prefs"]["mode"] == "pause" and st["card"]["status"] == "pause" and st["card"]["session"] is None
    st = tab("week", {"monday": str(MON), "week": FREE})
    assert st["card"]["status"] == "pause" and all(d["session"] is None for d in st["week"]["days"])
    tab("plan", code=422)


def test_schedule_then_plan_is_stable(tab):
    assert tab("prefs", prefs())["card"]["status"] == "no_schedule"
    st = tab("week", {"monday": str(MON), "week": FREE})
    days = [d for d in st["week"]["days"] if d["session"]]
    assert days and all(d["date"] >= str(TODAY) for d in days)
    assert all(d["session"]["hr_max"] <= 135 and d["session"]["text"] for d in days)
    assert st["ladder"]["step"] == 0 and st["schedule"][0]["week"]["days"][0]["shift"] == "free"
    assert tab("state")["week"] == st["week"] == tab("plan")["week"]


def test_lower_cap_applies_to_existing_plan(tab):
    tab("prefs", prefs()); tab("week", {"monday": str(MON), "week": FREE})
    st = tab("settings", {**NONE, "hr_cap": 110})
    assert {d["session"]["hr_max"] for d in st["week"]["days"] if d["session"]} == {105}


def test_card_answers_only_ease(tab):
    tab("prefs", prefs()); tab("week", {"monday": str(MON), "week": FREE})
    s = plan_with_today()
    with store.connect() as db:                         # krok 1 trzeba mieć „wychodzony”
        for i in range(3):
            d = TODAY - timedelta(days=2 + 2 * i)
            plan = {"v": engine.PLAN_VERSION, "mode": "return", "light": False, "why": "x",
                    "sessions": {str(d): {**engine.ladder_session(0), "window": None}}}
            old = store.load_training("training_plans", EMAIL, str(engine.monday(d)), str(engine.monday(d))).get(str(engine.monday(d)))
            if old:
                plan = {**old, "sessions": {**old["sessions"], **plan["sessions"]}}
            db.execute("INSERT OR REPLACE INTO training_plans VALUES (?,?,?)", (EMAIL, str(engine.monday(d)), json.dumps(plan)))
            db.commit()
            activity(33, "walking", 100, d, 50 + i)
    card = tab("state")["card"]
    assert card["status"] == "train" and card["session"]["total"] == s["total"] and card["why"] and not card["eased"]
    card = tab("day", {"feeling": "soso", "minutes": None})["card"]
    assert card["session"]["total"] < s["total"] and card["eased"]
    assert tab("day", {"feeling": None, "minutes": 10})["card"]["session"]["total"] <= 10
    assert tab("day", {"feeling": "bad", "minutes": None})["card"]["status"] == "rest"
    activity(30)
    assert tab("day", {"feeling": "good", "minutes": None})["card"]["status"] == "done"


def test_alarm_pauses_until_changed_by_hand(tab):
    tab("prefs", prefs()); tab("week", {"monday": str(MON), "week": FREE})
    st = tab("day", {"feeling": "alarm", "minutes": None})
    assert st["card"]["status"] == "alarm" and st["prefs"]["mode"] == "pause"
    st = tab("day", {"feeling": "good", "minutes": None})
    assert st["card"]["status"] == "pause" and st["prefs"]["mode"] == "pause"


def test_move_today(tab):
    tab("prefs", prefs()); tab("week", {"monday": str(MON), "week": FREE})
    plan_with_today()
    options = tab("state")["card"]["move_to"]
    assert all(str(TODAY) < d <= str(MON + timedelta(days=6)) for d in options)
    tab("move", {"to": str(TODAY)}, 422)
    if options:
        st = tab("move", {"to": options[-1]})
        assert [d["date"] for d in st["week"]["days"] if d["session"]] == [options[-1]]


def test_changed_schedule_keeps_past_and_replans_rest(tab):
    tab("prefs", prefs()); tab("week", {"monday": str(MON), "week": FREE})
    nights = {"days": [{"shift": "night", "start": "19:00", "end": "07:00"}] * 7, "place": None}
    prev = {"monday": str(MON - timedelta(days=7)), "week": nights}
    tab("week", prev)
    st = tab("week", {"monday": str(MON), "week": nights})
    assert all(d["session"] is None or d["date"] < str(TODAY) for d in st["week"]["days"])


def test_validation_of_week_and_places(tab):
    tab("week", {"monday": str(MON + timedelta(days=1)), "week": FREE}, 422)
    tab("week", {"monday": str(MON + timedelta(days=700)), "week": FREE}, 422)
    tab("week", {"monday": str(MON), "week": {"days": [{"shift": "free"}] * 6}}, 422)
    tab("week", {"monday": str(MON), "week": {**FREE, "place": "Nieznane"}}, 422)
    tab("prefs", prefs(places=[{"name": "Dolina", "hilly": True}]))
    assert tab("week", {"monday": str(MON), "week": {**FREE, "place": "Dolina"}})["schedule"][0]["week"]["place"] == "Dolina"


def test_base_mode_with_regular_runs(client, analyze):
    token = analyze(days=90).json()["session"]
    assert post(client, token, "prefs", prefs(mode="base")).status_code == 200
    st = post(client, token, "week", {"monday": str(MON), "week": FREE}).json()
    assert st["mode"]["effective"] == "base" and st["week"]["why"].startswith("Cel tygodnia")
    assert st["tomorrow"] is not None


def test_new_endpoints_need_session_and_no_garmin(client, analyze, garmin):
    bodies = {"prefs": prefs(), "week": {"monday": str(MON), "week": FREE}, "plan": {}, "day": {"feeling": None, "minutes": None},
              "move": {"to": str(TODAY)}}
    for path, body in bodies.items():
        assert client.post(f"/api/training/{path}", json=body).status_code == 401
    token = analyze().json()["session"]
    garmin.calls.clear()
    for path, body in bodies.items():
        post(client, token, path, body)
    assert garmin.calls == []


def test_over_cap_needs_a_minute():
    acts = [{"activityId": 1, "maxHR": 150}]
    der = lambda secs: {1: {"hr_secs": secs}}
    assert training._over_cap(acts, None, {}) is False and training._over_cap(acts, 150, {}) is False
    assert training._over_cap(acts, 140, {}) is None and training._over_cap(acts, 140, {1: {}}) is None
    assert training._over_cap(acts, 140, der({"140": 500, "141": 59})) is False
    assert training._over_cap(acts, 140, der({"141": 30, "150": 30})) is True


def test_hr_seconds_from_details():
    d = {"metricDescriptors": [{"key": "sumDuration", "metricsIndex": 0}, {"key": "directHeartRate", "metricsIndex": 1}],
         "activityDetailMetrics": [{"metrics": [t, 120 if t < 60 else 150]} for t in range(0, 100, 5)]}
    assert metrics.hr_seconds(d) == {"120": 60, "150": 36}
    assert metrics.hr_seconds({}) is None and metrics.derive_run({})["hr_secs"] is None


def test_load_ratio_uses_garmin_load():
    acts = lambda *xs: [{"startTimeLocal": f"{TODAY - timedelta(days=ago)} 07:00:00", "activityType": {"typeKey": kind},
                         "duration": 2400, "activityTrainingLoad": load} for ago, load, kind in xs]
    ratio = lambda *xs: fitness.load_ratio(acts(*xs), TODAY)
    weekly = [(d, 100, "running") for d in (1, 8, 15, 22)]
    assert ratio(*weekly) == 1.0
    assert ratio(*weekly, (0, 100, "running")) == round(200 / 125, 2)      # po dzisiejszym biegu liczy się dziś
    assert ratio(*weekly, (0, 20, "walking")) == 1.0                       # sam spacer nie zamyka dnia
    assert ratio(*weekly, (28, 100, "running")) == round(100 / 125, 2)     # do wczoraj: dzień 28 jeszcze w oknie
    assert ratio(*weekly, (29, 900, "running")) == 1.0
    assert ratio(*weekly, (3, None, "strength_training")) == 1.0
    assert ratio(*weekly, (3, None, "running")) is None                    # brak obciążenia biegu: nie zgadujemy
    assert ratio() is None and ratio((1, 100, "running")) is None          # nie ma z czym porównać


def test_state_shows_load_ratio(tab):
    tab("prefs", prefs()); st = tab("week", {"monday": str(MON), "week": FREE})
    assert st["week"]["load"] == {"ratio": None, "low": 1.0, "high": 1.3}
    acts = [{"activityId": i, "activityType": {"typeKey": "running"}, "startTimeLocal": f"{TODAY - timedelta(days=d)} 07:00:00",
             "duration": 1800, "movingDuration": 1800, "averageHR": 110, "maxHR": 120, "averageSpeed": 2.0,
             "activityTrainingLoad": 80} for i, d in enumerate((1, 8, 15, 22), 1)]
    store.save_activities(EMAIL, acts)
    assert tab("state")["week"]["load"]["ratio"] == 1.0


def race(days, **kw):
    return {"name": "Bieg testowy", "date": str(TODAY + timedelta(days=days)), "distance_km": 21.0975, "pace_s": 385, **kw}


def test_race_goal_road_and_race_day(tab):
    assert tab("prefs", prefs(mode="base"))["race"] is None
    store.save_activities(EMAIL, [{"activityId": i, "activityType": {"typeKey": "running"}, "startTimeLocal": f"{TODAY - timedelta(days=d)} 07:00:00",
                                   "duration": 2400, "movingDuration": 2400, "averageHR": 120, "maxHR": 140, "averageSpeed": 2.5}
                                  for i, d in enumerate((1, 3, 5, 8, 10, 12, 15, 17, 19, 22), 1)])
    tab("week", {"monday": str(MON), "week": FREE})
    st = tab("prefs", prefs(mode="base", race=race(70)))
    assert st["prefs"]["race"]["date"] == race(70)["date"]
    r = st["race"]
    assert (r["days"], r["pace"], r["goal"], r["active"]) == (70, "6:25", "2:15:23", True)
    assert r["weeks"][0]["left"] in (9, 10) and r["weeks"][-1]["left"] == 0 and r["weeks"][-1]["minutes"] == 55
    assert max(w["long"] for w in r["weeks"]) > r["weeks"][0]["long"]
    assert tab("state") == st
    assert tab("prefs", prefs(mode="return", race=race(70)))["race"]["weeks"] == []       # drabina ma pierwszeństwo

    st = tab("prefs", prefs(mode="base", race=race(0)))
    assert st["card"]["status"] == "race" and "2:15:23" in st["card"]["why"] and st["card"]["session"] is None
    row = next(d for d in st["week"]["days"] if d["date"] == str(TODAY))
    assert row["race"] == "Bieg testowy" and row["session"] is None
    assert all(r["date"] > str(TODAY) for r in st["garmin"]["runs"])
    assert tab("day", {"feeling": "bad", "minutes": None})["card"]["warnings"]
    assert tab("prefs", prefs(mode="base", race=race(-5)))["race"] is None                # po starcie karta znika
    for bad in ({"pace_s": 60}, {"distance_km": 42.2}, {"name": ""}):
        tab("prefs", {**prefs(), "race": race(70, **bad)}, code=422)


# --- przebieżki i ból nóg --------------------------------------------------------------

def base_plan(tab, **sessions):
    """Tryb Baza z regularnymi biegami i planem: d0 = dziś (minuty)."""
    tab("settings", {"hr_cap": None, "hr_rest": 50, "hr_max": 180})
    for i in range(1, 9):
        activity(40, day=TODAY - timedelta(days=3 * i + 1), aid=100 + i)
    tab("prefs", prefs(mode="base"))
    tab("week", {"monday": str(MON), "week": FREE})
    store.save_training("training_plans", EMAIL, str(MON), {
        "v": engine.PLAN_VERSION, "monday": str(MON), "mode": "base", "light": False, "why": "Test",
        "sessions": {str(TODAY + timedelta(days=int(k[1:]))): {**engine.steady("easy", m), "window": None}
                     for k, m in sessions.items()}})


def test_easy_run_gets_strides_unless_something_eases_it(tab):
    base_plan(tab, d0=40)
    card = tab("state")["card"]
    assert card["status"] == "train" and card["session"]["strides"] == 3 and card["session"]["total"] == 40
    assert card["session"]["hr_max"] == 147
    assert tab("day", {"feeling": "soso", "minutes": None})["card"]["session"]["strides"] == 0
    tab("day", {"feeling": None, "minutes": None})
    assert tab("settings", {"hr_cap": 150, "hr_rest": 50, "hr_max": 180})["card"]["session"]["strides"] == 0   # limit od lekarza


def test_strides_only_in_base_and_build(tab):
    tab("prefs", prefs()); tab("week", {"monday": str(MON), "week": FREE})
    assert all(d["session"]["strides"] == 0 for d in tab("state")["week"]["days"] if d["session"])


def test_leg_pain_question_and_answers(tab):
    base_plan(tab, d0=60)
    say = lambda legs: tab("day", {"feeling": None, "minutes": None, "legs": legs})
    say(None)
    activity(40, day=TODAY - timedelta(days=2), aid=50)
    assert tab("state")["legs"] == {"state": "ok", "trial_max": 40, "ask": True}
    st = say("run")
    assert st["legs"]["state"] == "trial" and st["card"]["session"]["total"] == 40 and st["card"]["session"]["strides"] == 0
    assert tab("day", {"feeling": "good", "minutes": None})["answers"]["legs"] == "run"      # pominięte pole zostaje
    st = say("walk")
    assert st["card"]["status"] == "rest" and "lekarza" in st["card"]["why"] and st["garmin"]["runs"] == []
    assert say("none")["card"]["session"]["total"] == 60                                     # odpowiedź poprawiona tego samego dnia
    tab("day", {"feeling": None, "minutes": None, "legs": "boli"}, 422)


def test_answer_after_run_does_not_change_finished_day(tab):
    base_plan(tab, d0=60)
    activity(60)
    assert all(d["session"]["strides"] == 0 for d in tab("state")["week"]["days"] if d["date"] == str(TODAY))
    for legs in ("none", "run", "walk"):
        assert tab("day", {"feeling": None, "minutes": None, "legs": legs})["card"]["status"] == "done"
    activity(20)                                                                             # przerwany z bólu
    assert tab("state")["card"]["status"] == "active"


def test_daily_walks_do_not_complete_a_run(tab):
    base_plan(tab, d0=40)
    today = lambda st: next(d for d in st["week"]["days"] if d["date"] == str(TODAY))
    activity(39, "walking", aid=60)
    st = tab("state")
    assert st["card"]["status"] == "train" and today(st)["status"] == "planned"
    activity(15, aid=61)                                            # 15 min biegu i 39 min spacerów to nie 40 min biegu
    assert tab("state")["card"]["status"] == "train"
    activity(37, aid=61)
    st = tab("state")
    assert st["card"]["status"] == "done" and today(st)["status"] == "done"
    assert today(st)["minutes"] == {"run": 37, "walk": 39, "other": 0}


def test_too_short_past_run_is_not_called_missed(tab):
    base_plan(tab, d0=40)
    activity(15)
    tab("day", {"feeling": None, "minutes": None, "legs": "run"})     # przerwany: na dziś koniec
    d = next(d for d in tab("state")["week"]["days"] if d["date"] == str(TODAY))
    assert d["status"] == "short" and d["minutes"]["run"] == 15
