"""Jeden trening w kalendarzu Garmin: treść, wysłanie, usunięcie i zachowanie po błędach."""
import json
import time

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
    assert [x["endConditionValue"] for x in got] == [300, 29 * 60, 180]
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


# --- wysłanie i usunięcie ---------------------------------------------------------------

@pytest.fixture
def cal(tab, garmin):
    """Karta z biegiem na dziś; zwraca (tab, konto Garmina) z czystym dziennikiem wywołań."""
    tab("prefs", prefs())
    tab("week", {"monday": str(MON), "week": FREE})
    store.save_training("training_plans", EMAIL, str(MON), {
        "v": E.PLAN_VERSION, "monday": str(MON), "mode": "return", "light": False, "why": "Test",
        "sessions": {str(TODAY): {**E.steady("easy", 37), "window": None}}})
    garmin.calls.clear()
    return tab, garmin


def send(tab, code=200):
    return tab("calendar/send", {"key": tab("state")["garmin"]["next"]["key"]}, code)


def test_state_does_not_touch_garmin(cal):
    tab, garmin = cal
    g = tab("state")["garmin"]
    assert g["next"]["date"] == str(TODAY) and g["sent"] is None and garmin.calls == []


def test_send_and_remove_touch_only_own_workout(cal):
    tab, garmin = cal
    sent = send(tab)["garmin"]["sent"]
    assert garmin.kinds() == ["upload_workout", "schedule_workout"]
    assert sent["status"] == "scheduled" and sent["date"] == str(TODAY) and not sent["stale"]
    assert len(garmin.workouts) == 2 and len(garmin.schedule) == 2
    garmin.calls.clear()
    assert tab("calendar/remove", {})["garmin"]["sent"] is None
    assert garmin.kinds() == ["unschedule_workout", "delete_workout"]
    assert garmin.workouts == OWN and list(garmin.schedule) == [5]


def test_second_click_does_not_duplicate(cal):
    tab, garmin = cal
    send(tab)
    garmin.calls.clear()
    send(tab)
    assert garmin.calls == [] and len(garmin.workouts) == 2


def test_only_the_workout_seen_on_card_is_sent(cal):
    tab, garmin = cal
    tab("calendar/send", {"key": "inny"}, 422)
    assert garmin.calls == []


def test_eased_workout_marks_sent_one_as_stale(cal):
    tab, garmin = cal
    send(tab)
    g = tab("day", {"feeling": "bad", "minutes": None})["garmin"]
    assert g["sent"]["stale"]
    if g["next"]:
        tab("calendar/send", {"key": g["next"]["key"]}, 422)        # najpierw usuń stary
    assert len(garmin.workouts) == 2


def test_small_heart_rate_change_is_not_a_new_plan(cal):
    tab, _ = cal
    limits = lambda hr_max: tab("settings", {"hr_cap": None, "hr_rest": 50, "hr_max": hr_max})
    limits(180)
    send(tab)
    assert limits(178)["garmin"]["sent"]["stale"] is False
    assert limits(165)["garmin"]["sent"]["stale"] is True          # granica spadła wyraźnie


def test_outdated_compares_content_and_ceiling():
    w = lambda total, top: G.build(TODAY, E.steady("easy", total), top, top, 50, 180)
    item = {"text": w(37, 141)["description"], "hr_top": 141}
    assert not G.outdated(item, w(37, 141)) and not G.outdated(item, w(37, 150))
    assert G.outdated(item, w(30, 141)) and G.outdated(item, w(37, 130)) and G.outdated(item, None)


def test_later_workout_is_compared_with_its_own_day(cal):
    """Wysłany trening z innego dnia niż najbliższy bieg nie jest nieaktualny."""
    from datetime import timedelta
    from training import service
    data = service._Data(EMAIL, TODAY)
    later = TODAY + timedelta(days=2)
    plan = {"sessions": {str(TODAY): E.steady("easy", 30), str(later): E.steady("easy", 45)}}
    data.today_session = plan["sessions"][str(TODAY)]
    d, workout, _ = service._runs(data, plan)[1]
    G._save(EMAIL, {"date": str(d), "key": G.key(d, workout), "name": "x", "text": workout["description"],
                    "hr_top": G.hr_top(workout), "workout_id": 7, "schedule_id": 8, "status": "scheduled"})
    view = service._garmin_view(data, plan)
    assert view["next"]["date"] == str(TODAY) and view["sent"]["date"] == str(later) and not view["sent"]["stale"]


def test_alarm_still_allows_removal(cal):
    tab, garmin = cal
    send(tab)
    g = tab("day", {"feeling": "alarm", "minutes": None})["garmin"]
    assert g["next"] is None and g["sent"]["stale"]
    tab("calendar/remove", {})
    assert garmin.workouts == OWN


def test_done_workout_is_not_stale(cal):
    tab, _ = cal
    send(tab)
    activity(40)
    assert tab("state")["garmin"]["sent"]["stale"] is False


@pytest.mark.parametrize("method", ["upload_workout", "schedule_workout"])
@pytest.mark.parametrize("mode", ["lost", "down"])
def test_uncertain_write_is_finished_without_duplicates(cal, method, mode):
    tab, garmin = cal
    garmin.fail = {method: mode}
    send(tab, 502)
    assert tab("state")["garmin"]["sent"]["status"] in ("pending", "created")
    garmin.fail = {}
    assert send(tab)["garmin"]["sent"]["status"] == "scheduled"
    assert len(garmin.workouts) == 2 and len(garmin.schedule) == 2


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
    assert tab("state")["garmin"]["sent"] is None and garmin.workouts == OWN


def test_answers_without_ids_are_looked_up(cal):
    tab, garmin = cal
    garmin.bare = True
    assert send(tab)["garmin"]["sent"]["status"] == "scheduled"
    tab("calendar/remove", {})
    assert garmin.workouts == OWN and list(garmin.schedule) == [5]


def test_workout_deleted_by_hand_counts_as_removed(cal):
    tab, garmin = cal
    send(tab)
    garmin.workouts, garmin.schedule = dict(OWN), {}
    assert tab("calendar/remove", {})["garmin"]["sent"] is None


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
