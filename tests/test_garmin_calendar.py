"""Tydzień w kalendarzu Garmin: treść, wysłanie, aktualizacja, usunięcie i zachowanie po błędach."""
import json
import time
from datetime import timedelta

import pytest

import garmin_session as gs
import store
from conftest import EMAIL, TODAY
from test_training_api import FREE, MON, activity, prefs, tab  # noqa: F401
from training import engine as E
from training import garmin_calendar as G

OWN = {1: {"workoutId": 1, "workoutName": "Mój własny"}}


def steps(s, **kw):
    a = {"easy_top": 141, "top": 141, "hr_rest": 50, "hr_max": 180, **kw}
    return G.build(TODAY, s, **a)["workoutSegments"][0]["workoutSteps"]


# --- treść treningu -----------------------------------------------------------------

def test_easy_run_has_walk_run_walk_and_heart_rate_ceiling():
    s = E.steady("easy", 37)
    w = G.build(TODAY, s, 141, 141, 50, 180)
    got = steps(s)
    assert [x["stepType"]["stepTypeKey"] for x in got] == ["warmup", "interval", "cooldown"]
    assert [x["endConditionValue"] for x in got] == [180, 31 * 60, 180]
    assert got[1]["targetType"]["workoutTargetTypeKey"] == "heart.rate.zone"
    assert (got[1]["targetValueOne"], got[1]["targetValueTwo"]) == (102, 141)
    assert got[0]["targetType"]["workoutTargetTypeKey"] == "no.target"
    assert w["estimatedDurationInSecs"] == 37 * 60 and w["workoutName"].startswith("Biegam: ")
    assert w["sportType"]["sportTypeKey"] == "running"


def test_run_walk_uses_repeats_and_time_adds_up():
    for step in range(1, 8):
        s = E.ladder_session(step)
        secs = lambda x: x["endConditionValue"] if "workoutSteps" not in x else x["numberOfIterations"] * sum(map(secs, x["workoutSteps"]))
        got = steps(s)
        assert sum(map(secs, got)) == s["total"] * 60
        order = [y["stepOrder"] for x in got for y in (x, *x.get("workoutSteps", []))]
        assert order == list(range(1, len(order) + 1))


def test_accent_keeps_easy_part_under_easy_ceiling():
    s = E.session("accent", E.Block(easy=10, reps=4, run=3, rest=2))
    got = steps(s, easy_top=141, top=160)
    assert got[1]["targetValueTwo"] == 141 and got[2]["workoutSteps"][0]["targetValueTwo"] == 160


def test_walk_cannot_be_sent():
    with pytest.raises(ValueError):
        G.build(TODAY, E.walk(30), 141, 141, 50, 180)


def test_place_and_weather_are_not_sent():
    text = json.dumps(G.build(TODAY, E.steady("easy", 37), 141, 141, 50, 180), ensure_ascii=False)
    assert "°C" not in text and "@" not in text


# --- różnice (czysta funkcja) ------------------------------------------------------------

day = lambda n: TODAY + timedelta(days=n)
workout = lambda n, total=37, top=141: G.build(day(n), E.steady("easy", total), top, top, 50, 180)


def item(n, total=37, status="scheduled", **kw):
    w = workout(n, total)
    return {"date": str(day(n)), "name": w["workoutName"], "text": w["description"], "hr_top": 141, "workout_id": 7, "schedule_id": 8,
            "status": status, **kw}


def test_changes_between_calendar_and_plan():
    diff = lambda have, want, done=(): G.changes({day(n): x for n, x in have.items()}, {day(n): w for n, w in want.items()}, TODAY,
                                                 {day(n) for n in done})
    days = lambda **kw: {k: [day(n) for n in kw.get(k, [])] for k in ("remove", "send", "tidy")}
    assert diff({}, {0: workout(0), 2: workout(2)}) == days(send=[0, 2])
    assert diff({0: item(0), 2: item(2)}, {0: workout(0), 2: workout(2)}) == days()
    assert diff({0: item(0), 2: item(2)}, {0: workout(0), 2: workout(2, 30)}) == days(send=[2])
    assert diff({2: item(2)}, {3: workout(3)}) == days(remove=[2], send=[3])                 # przełożony
    assert diff({2: item(2, status="created")}, {2: workout(2)}) == days(send=[2])           # niedokończony
    assert diff({0: item(0)}, {}) == days(remove=[0]) and diff({0: item(0)}, {}, done=[0]) == days()
    assert diff({-1: item(-1), -2: item(-2), -9: item(-9)}, {}, done=[-2, -9]) == days(tidy=[-9, -1])


def test_outdated_compares_content_and_ceiling():
    x = item(0)
    assert not G.outdated(x, workout(0)) and not G.outdated(x, workout(0, top=150))
    assert G.outdated(x, workout(0, 30)) and G.outdated(x, workout(0, top=130)) and G.outdated(x, None)


# --- wysłanie i usunięcie ---------------------------------------------------------------

def put_plan(**sessions):
    """Plan bieżącego tygodnia: d0 = dziś, d1 = jutro… (minuty spokojnego biegu)."""
    store.save_training("training_plans", EMAIL, str(MON), {
        "v": E.PLAN_VERSION, "monday": str(MON), "mode": "return", "light": False, "why": "Test",
        "sessions": {str(day(int(k[1:]))): {**E.steady("easy", m), "window": None} for k, m in sessions.items()}})


@pytest.fixture
def cal(tab, garmin):
    """Karta z biegiem dziś i pojutrze; zwraca (tab, konto Garmina) z czystym dziennikiem wywołań."""
    tab("prefs", prefs())
    tab("week", {"monday": str(MON), "week": FREE})
    put_plan(d0=37, d2=50)
    garmin.calls.clear()
    return tab, garmin


def view(tab):
    return tab("state")["garmin"]


def send(tab, code=200):
    return tab("calendar/send", {"key": view(tab)["key"]}, code)


def in_garmin(garmin):
    """{dzień: nazwa treningu} w kalendarzu, bez wpisu użytkownika."""
    return {x["date"]: garmin.workouts[x["workoutId"]]["workoutName"] for i, x in garmin.schedule.items() if i != 5}


def assert_synced(tab, garmin, *minutes):
    g = view(tab)
    assert g["changes"] == 0 and all(r["state"] == "ok" for r in g["runs"])
    got = in_garmin(garmin)
    assert [int(n.split(" min")[0].split()[-1]) for _, n in sorted(got.items())] == list(minutes)
    assert len(garmin.workouts) == len(got) + 1 and garmin.workouts[1] == OWN[1] and 5 in garmin.schedule


def test_state_does_not_touch_garmin(cal):
    tab, garmin = cal
    g = view(tab)
    assert [(r["date"], r["state"]) for r in g["runs"]] == [(str(day(0)), "new"), (str(day(2)), "new")]
    assert g["changes"] == 2 and g["own"] == 0 and garmin.calls == []


def test_whole_week_is_sent_and_removed(cal):
    tab, garmin = cal
    send(tab)
    assert garmin.kinds() == ["upload_workout", "schedule_workout"] * 2
    assert_synced(tab, garmin, 37, 50)
    garmin.calls.clear()
    send(tab)                                                       # drugie kliknięcie nic nie wysyła
    assert garmin.calls == []
    g = tab("calendar/remove", {})["garmin"]
    assert g["own"] == 0 and garmin.kinds() == ["unschedule_workout", "delete_workout"] * 2
    assert garmin.workouts == OWN and list(garmin.schedule) == [5]


def test_only_differences_are_sent(cal):
    tab, garmin = cal
    send(tab)
    ids = set(garmin.workouts)
    put_plan(d0=37, d2=60)
    assert [r["state"] for r in view(tab)["runs"]] == ["ok", "changed"]
    garmin.calls.clear()
    send(tab)
    assert garmin.kinds() == ["update_workout"] and set(garmin.workouts) == ids      # ten sam trening, nowa treść
    assert_synced(tab, garmin, 37, 60)

    put_plan(d0=37, d3=60)                                          # przełożony na inny dzień
    g = view(tab)
    assert [r["date"] for r in g["remove"]] == [str(day(2))] and g["changes"] == 2
    garmin.calls.clear()
    send(tab)
    assert garmin.kinds() == ["unschedule_workout", "delete_workout", "upload_workout", "schedule_workout"]
    assert_synced(tab, garmin, 37, 60)


@pytest.mark.parametrize("why", ["rejected", "deleted"])
def test_failed_update_replaces_workout(cal, why):
    tab, garmin = cal
    send(tab)
    put_plan(d0=37, d2=60)
    if why == "rejected":
        garmin.fail = {"update_workout": 400}
    else:                                                           # skasowany ręcznie w Connect
        i = max(garmin.workouts)
        del garmin.workouts[i]
        garmin.schedule = {k: x for k, x in garmin.schedule.items() if x["workoutId"] != i}
    send(tab)
    assert_synced(tab, garmin, 37, 60)


def test_only_the_week_seen_on_card_is_sent(cal):
    tab, garmin = cal
    old = view(tab)["key"]
    put_plan(d0=37, d2=60)
    tab("calendar/send", {"key": old}, 422)
    assert garmin.calls == []


def test_eased_workout_needs_update(cal):
    tab, garmin = cal
    send(tab)
    g = tab("day", {"feeling": "bad", "minutes": None})["garmin"]
    assert [x["date"] for x in g["remove"]] == [str(TODAY)] and [r["state"] for r in g["runs"]] == ["ok"]
    send(tab)
    assert_synced(tab, garmin, 50)


def test_small_heart_rate_change_is_not_a_new_plan(cal):
    tab, _ = cal
    limits = lambda hr_max: tab("settings", {"hr_cap": None, "hr_rest": 50, "hr_max": hr_max})
    limits(180)
    send(tab)
    assert limits(178)["garmin"]["changes"] == 0
    assert limits(165)["garmin"]["changes"] == 2                    # granica spadła wyraźnie


def test_alarm_still_allows_removal(cal):
    tab, garmin = cal
    send(tab)
    g = tab("day", {"feeling": "alarm", "minutes": None})["garmin"]
    assert g["runs"] == [] and g["key"] is None and len(g["remove"]) == 2
    tab("calendar/remove", {})
    assert garmin.workouts == OWN


def test_done_workout_stays_in_garmin(cal):
    tab, garmin = cal
    tab("settings", {"hr_cap": None, "hr_rest": 50, "hr_max": 180})      # inaczej jedyny bieg wyznaczyłby HR max
    send(tab)
    activity(40)
    g = view(tab)
    assert g["changes"] == 0 and [r["date"] for r in g["runs"]] == [str(day(2))]
    garmin.calls.clear()
    send(tab)
    assert garmin.calls == [] and len(garmin.workouts) == 3


def test_missed_past_workout_is_tidied_up(cal):
    tab, garmin = cal
    send(tab)
    with store.connect() as db:                                     # wczorajszy, nieodbyty
        db.execute("UPDATE garmin_workouts SET date=? WHERE date=?", (str(day(-1)), str(TODAY)))
    assert view(tab)["remove"] == []                                # zegarka już nie dotyczy, więc bez ostrzeżenia
    send(tab)
    assert_synced(tab, garmin, 37, 50)


@pytest.mark.parametrize("method", ["upload_workout", "schedule_workout"])
@pytest.mark.parametrize("mode", ["lost", "down"])
def test_uncertain_write_is_finished_without_duplicates(cal, method, mode):
    tab, garmin = cal
    garmin.fail = {method: mode}
    send(tab, 502)
    assert [r["state"] for r in view(tab)["runs"]] == ["unfinished", "new"]
    garmin.fail = {}
    send(tab)
    assert_synced(tab, garmin, 37, 50)


@pytest.mark.parametrize("mode", ["lost", "down"])
def test_uncertain_update_is_repeated(cal, mode):
    tab, garmin = cal
    send(tab)
    put_plan(d0=37, d2=60)
    garmin.fail = {"update_workout": mode}
    send(tab, 502)
    garmin.fail = {}
    put_plan(d0=37, d2=50)                                          # powrót do starego planu: w Garminie może być nowy
    assert view(tab)["changes"] == 1
    send(tab)
    assert_synced(tab, garmin, 37, 50)


@pytest.mark.parametrize("method", ["unschedule_workout", "delete_workout"])
@pytest.mark.parametrize("mode", ["lost", "down"])
def test_uncertain_removal_is_finished(cal, method, mode):
    tab, garmin = cal
    send(tab)
    garmin.fail = {method: mode}
    tab("calendar/remove", {}, 502)
    garmin.fail = {}
    tab("calendar/remove", {})
    assert garmin.workouts == OWN and list(garmin.schedule) == [5]


@pytest.mark.parametrize("method", ["upload_workout", "schedule_workout"])
@pytest.mark.parametrize("mode", ["lost", "down"])
def test_uncertain_write_can_be_undone(cal, method, mode):
    tab, garmin = cal
    garmin.fail = {method: mode}
    send(tab, 502)
    garmin.fail = {}
    tab("calendar/remove", {})
    assert garmin.workouts == OWN and list(garmin.schedule) == [5]


def test_rejected_workout_leaves_nothing(cal):
    tab, garmin = cal
    garmin.fail = {"upload_workout": 400}
    assert "odrzucił" in send(tab, 502)["detail"]
    assert view(tab)["own"] == 0 and garmin.workouts == OWN


def test_answers_without_ids_are_looked_up(cal):
    tab, garmin = cal
    garmin.bare = True
    send(tab)
    assert_synced(tab, garmin, 37, 50)
    tab("calendar/remove", {})
    assert garmin.workouts == OWN and list(garmin.schedule) == [5]


def test_budget_stops_and_second_click_finishes(cal, monkeypatch):
    tab, garmin = cal
    monkeypatch.setattr(G, "BUDGET", 3)
    assert "jeszcze raz" in send(tab, 502)["detail"]
    send(tab)
    assert_synced(tab, garmin, 37, 50)


def test_workout_sent_by_previous_version_is_recognised(cal):
    """Zapis z próby z jednym treningiem ma dodatkowe pole `key`."""
    tab, garmin = cal
    send(tab)
    with store.connect() as db:
        db.execute("UPDATE garmin_workouts SET data=json_set(data, '$.key', 'stary')")
    assert view(tab)["changes"] == 0


def test_rate_limit_on_write_starts_cooldown(cal):
    """Biblioteka zgłasza 429 przy zapisie jako zwykły błąd połączenia."""
    tab, garmin = cal
    garmin.fail = {"upload_workout": 429}
    send(tab, 429)
    assert store.get_meta("*", "cooldown_until", 0) > time.time()
    garmin.calls.clear()
    send(tab, 429)
    assert garmin.calls == []


def test_expired_garmin_login_on_write(cal):
    tab, garmin = cal
    garmin.fail = {"upload_workout": 401}
    assert "ponowne logowanie" in send(tab, 403)["detail"]
    assert EMAIL not in gs._sessions


def test_calendar_needs_session(client):
    for path, body in (("send", {"key": "x"}), ("remove", {})):
        assert client.post(f"/api/training/calendar/{path}", json=body).status_code == 401


def test_strides_have_no_heart_rate_alarm():
    s = E.with_strides(E.steady("easy", 39))
    got = steps(s)
    assert [x["stepType"]["stepTypeKey"] for x in got] == ["warmup", "interval", "repeat", "cooldown"]
    assert got[1]["targetValueTwo"] == 141 and got[2]["numberOfIterations"] == 3
    assert [(x["endConditionValue"], x["targetType"]["workoutTargetTypeKey"]) for x in got[2]["workoutSteps"]] == \
           [(20, "no.target"), (100, "no.target")]
    secs = lambda x: x["endConditionValue"] if "workoutSteps" not in x else x["numberOfIterations"] * sum(map(secs, x["workoutSteps"]))
    assert sum(map(secs, got)) == 39 * 60
    assert [y["stepOrder"] for x in got for y in (x, *x.get("workoutSteps", []))] == [1, 2, 3, 4, 5, 6]
    w = G.build(TODAY, s, 141, 141, 50, 180)
    assert G.hr_top(w) == 141 and "Przebieżki" in w["description"] and "minuta marszu" in w["description"]


def test_leg_pain_shortens_or_withdraws_sent_workouts(cal):
    tab, garmin = cal
    send(tab)
    tab("day", {"feeling": None, "minutes": None, "legs": "run"})
    g = view(tab)                                                    # 37 min mieści się w próbie, 50 już nie
    assert [r["state"] for r in g["runs"]] == ["ok", "changed"]
    send(tab)
    assert_synced(tab, garmin, 37, 40)
    g = tab("day", {"feeling": None, "minutes": None, "legs": "walk"})["garmin"]
    assert g["runs"] == [] and len(g["remove"]) == 2
