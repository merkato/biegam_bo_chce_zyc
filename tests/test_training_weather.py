"""Pogoda: ocena godzin, wybór pory, pamięć podręczna i to, że nigdy nie zaostrza planu."""
import json
import random
from datetime import datetime, timedelta

import pytest

import store
from conftest import EMAIL, TODAY
from test_training_api import FREE, MON, activity, plan_with_today, prefs, tab  # noqa: F401 (tab = fixture)
from training import engine as E
from training import weather as W
from training.schema import config

FINE = {"temp": 10, "feels": 9, "rain": 0, "prob": 0, "gust": 15, "code": 1, "day": 1, "aqi": 30}
PLACE = {"name": "Dolina", "hilly": False, "lat": 50.0, "lon": 20.0, "label": "Dolina"}
D12 = {"days": [{"shift": "d12"}] * 7, "place": "Dolina"}
HOURS = dict(d12={"start": "08:00", "end": "20:00"}, sleep="22:30", earliest="05:00")


def hours(day=TODAY, days=7, **by_hour):
    """Prognoza: dobra pogoda z wyjątkami, np. h17={"code": 95} albo all={...}."""
    out = {}
    for n in range(-1, days):
        for h in range(24):
            out[f"{day + timedelta(days=n)}T{h:02d}:00"] = {**FINE, **by_hour.get("all", {}), **by_hour.get(f"h{h}", {})}
    return out


def at(h, m=0, day=TODAY):
    return datetime(day.year, day.month, day.day, h, m)


# --- ocena godziny ------------------------------------------------------------------

@pytest.mark.parametrize("change, level, easy", [
    ({}, "ok", False), ({"code": 95}, "out", False), ({"code": 66}, "out", False), ({"gust": 70}, "out", False),
    ({"gust": 69}, "ok", False), ({"feels": 32}, "out", False), ({"feels": 27}, "ease", True), ({"feels": -8}, "ok", True),
    ({"feels": -15}, "out", False), ({"aqi": 59}, "ok", False), ({"aqi": 60}, "ease", True), ({"aqi": 80}, "ease", True),
    ({"aqi": 81}, "out", False), ({k: None for k in FINE}, "ok", False)])
def test_hour_thresholds(change, level, easy):
    r = W.rate_hour({**FINE, **change})
    assert (r["level"], r["easy"]) == (level, easy)
    assert bool(r["notes"]) == (level != "ok" or easy)


def test_best_slot_avoids_storm_and_counts_every_hour():
    f = hours(h17={"code": 95})
    s = W.best_slot(f, at(16), at(19), 60)
    assert (s["from"], s["to"], s["level"]) == ("16:00", "17:00", "ok")
    assert W.best_slot(f, at(16, 30), at(18), 60)["level"] == "out"           # burza w każdej możliwej porze
    assert W.best_slot(f, at(18), at(18, 40), 60) is None                      # za krótkie okno
    assert W.best_slot({}, at(10), at(18), 30) is None


def test_ice_needs_cold_and_recent_rain():
    f = hours(all={"temp": 0, "feels": -3})
    assert W.best_slot(f, at(10), at(12), 30)["notes"] == []
    f[f"{TODAY}T06:00"]["rain"] = 1
    assert W.best_slot(f, at(10), at(12), 30)["notes"] == ["może być ślisko"]


def test_dark_comes_from_forecast():
    f = hours(**{f"h{h}": {"day": 0} for h in (17, 18, 19, 20)})
    assert W.best_slot(f, at(17), at(20), 30)["dark"] and not W.best_slot(f, at(15), at(17), 30)["dark"]


# --- wpływ na trening ----------------------------------------------------------------

def test_weather_never_makes_session_harder():
    r = random.Random(7)
    for _ in range(400):
        s = E.ladder_session(r.randint(0, 7)) if r.random() < .6 else E.steady("easy", r.randint(20, 90))
        res = E.decide(s, "free", r.sample(["a", "b"], r.randint(0, 2)))
        change = {"feels": r.randint(-20, 36), "aqi": r.choice([None, 20, 70, 95]), "code": r.choice([1, 61, 95]), "gust": r.choice([10, 75])}
        slot = W.best_slot(hours(all=change), at(10), at(20), res["session"]["total"])
        indoor = r.random() < .5
        out = E.apply_weather(res, slot, indoor)
        if slot["level"] == "out" and not indoor:
            assert out["status"] == "rest" and out["session"] is None and out["why"]
            continue
        assert out["session"]["total"] <= res["session"]["total"] and out["session"]["run_min"] <= res["session"]["run_min"]
        assert out["indoor"] == (slot["level"] == "out")


def test_accent_becomes_easy_in_frost():
    s = E.session("accent", config().build.accent.model_copy(update={"easy": 20}))
    slot = W.best_slot(hours(all={"feels": -10}), at(10), at(20), s["total"])
    out = E.apply_weather(E.decide(s, "free", []), slot, False)
    assert out["session"]["kind"] == "easy" and out["session"]["total"] == s["total"] and "mróz" in out["eased"][0]


def test_refit_never_longer():
    for step in range(8):
        s = E.ladder_session(step)
        for win in ({"when": "morning", "from": "05:00", "to": "06:00", "minutes": m} for m in (25, 40, 90)):
            x = E.refit(s, "d12", win)
            assert x is None or (x["total"] <= s["total"] and x["run_min"] <= s["run_min"])


# --- pobieranie ------------------------------------------------------------------------

def api(calls, fail=(), **by_hour):
    def get(url, params):
        calls.append((url, params))
        if any(f in url for f in fail):
            raise OSError("brak sieci")
        if url == W.GEOCODE:
            return {"results": [{"name": "Dolina", "latitude": 50.0, "longitude": 20.0, "admin1": "Woj.", "elevation": 400.0}]}
        f = hours(**by_hour)
        if url == W.AIR:
            return {"hourly": {"time": list(f)[:100], "european_aqi": [30] * 100}}
        return {"hourly": {"time": list(f), **{name: [r[k] for r in f.values()] for k, name in W.HOURLY.items()}}}
    return get


def test_forecast_is_cached_and_sends_only_coordinates(monkeypatch):
    calls = []
    monkeypatch.setattr(W, "_get", api(calls))
    f = W.forecast(50.0, 20.0)
    assert f == W.forecast(50.0, 20.0) and len(calls) == 2
    assert f[f"{TODAY}T10:00"] == {**FINE}
    assert all(set(p) == {"latitude", "longitude", "timezone", "past_days", "hourly", "forecast_days"} for _, p in calls)


def test_missing_air_quality_keeps_forecast(monkeypatch):
    monkeypatch.setattr(W, "_get", api([], fail=("air-quality",)))
    assert W.forecast(50.0, 20.0)[f"{TODAY}T10:00"]["aqi"] is None


def test_failure_uses_recent_cache_then_none_and_does_not_hammer(monkeypatch):
    calls = []
    monkeypatch.setattr(W, "_get", api(calls))
    good = W.forecast(50.0, 20.0)
    key = "weather:50.0000,20.0000"
    age = lambda h: store.set_meta("*", key, {"at": W.time.time() - h * 3600, "hours": good})
    monkeypatch.setattr(W, "_get", api(calls, fail=("api",)))
    calls.clear()
    age(3)
    assert W.forecast(50.0, 20.0) == good
    n = len(calls)
    age(7)
    assert W.forecast(50.0, 20.0) is None and len(calls) == n              # świeża awaria: bez kolejnej próby


@pytest.mark.parametrize("bad", [{}, {"hourly": {"time": ["x"]}}, {"hourly": None}])
def test_unexpected_response_is_no_weather(monkeypatch, bad):
    monkeypatch.setattr(W, "_get", lambda url, params: bad)
    assert W.forecast(50.0, 20.0) is None


def test_place_search(client, analyze, monkeypatch):
    token = analyze().json()["session"]
    head = {"headers": {"Authorization": f"Bearer {token}"}}
    url = "/api/training/place/search"
    assert client.post(url, json={"query": "Dolina"}).status_code == 401
    assert client.post(url, json={"query": "Dolina"}, **head).status_code == 422          # sieć wyłączona -> czytelny błąd
    monkeypatch.setattr(W, "_get", api([]))
    assert client.post(url, json={"query": " "}, **head).status_code == 422
    r = client.post(url, json={"query": "Dolina"}, **head).json()["places"]
    assert r == [{"lat": 50.0, "lon": 20.0, "label": "Dolina, Woj.", "elevation": 400.0}]


# --- karta --------------------------------------------------------------------------------

@pytest.fixture
def card(tab, monkeypatch):
    """card(prognoza, teraz) -> stan zakładki; dziś zmiana 12 h i marszobieg w planie wieczorem."""
    monkeypatch.setattr(W, "now", lambda: at(4))
    monkeypatch.setattr(W, "forecast", lambda lat, lon: None)

    def run(f, now=at(4), indoor=False, step=0):
        monkeypatch.setattr(W, "forecast", lambda lat, lon: f)
        monkeypatch.setattr(W, "now", lambda: now)
        tab("prefs", prefs(places=[PLACE], indoor=indoor, **HOURS))
        tab("week", {"monday": str(MON), "week": D12})
        s = {**E.ladder_session(step), "window": {"when": "evening", "from": "20:00", "to": "21:30", "minutes": 90}}
        store.save_training("training_plans", EMAIL, str(MON), {"v": E.PLAN_VERSION, "monday": str(MON), "mode": "return",
                                                                "light": False, "why": "Test", "sessions": {str(TODAY): s}})
        st = tab("state")
        json.dumps(st, allow_nan=False)
        return st
    return run


def test_failure_does_not_change_plan(card):
    bad, good = card(None), card(hours())
    assert bad["weather"] == "down" and good["weather"] == "ok"
    assert bad["card"]["session"]["weather"] is None and good["card"]["session"]["weather"]["text"]
    for k in ("total", "run_min", "kind", "hr_max"):
        assert bad["card"]["session"][k] == good["card"]["session"][k]


def test_planned_time_stays_unless_other_is_clearly_better(card):
    assert card(hours())["card"]["session"]["window"]["when"] == "evening"
    evening = {f"h{h}": {"code": 95} for h in (20, 21)}
    st = card(hours(**evening))
    assert st["card"]["session"]["window"]["when"] == "morning" and st["card"]["status"] == "train"
    assert any("lepsza pogoda" in w for w in st["card"]["warnings"])
    assert st["card"]["session"]["weather"]["to"] <= "07:30"
    assert card(hours(**evening), now=at(12))["card"]["status"] == "rest"                   # rano już minęło


def test_bad_weather_means_rest_or_indoor(card):
    storm = hours(all={"code": 95})
    c = card(storm)["card"]
    assert c["status"] == "rest" and "burza" in c["why"]
    c = card(storm, indoor=True)["card"]
    assert c["status"] == "train" and c["indoor"] and "pod dachem" in c["eased"][0] and c["session"]["weather"] is None


def test_storm_after_training_does_not_erase_it(card, monkeypatch):
    card(hours(all={"code": 95}))
    activity(40)
    monkeypatch.setattr(W, "forecast", lambda lat, lon: hours(all={"code": 95}))
    from training import service
    st = service.state(EMAIL, TODAY)
    assert st["card"]["status"] == "done"
    assert all(d["session"]["weather"] is None for d in st["week"]["days"] if d["date"] == str(TODAY))


def test_eased_session_ends_earlier(card):
    c = card(hours(all={"feels": 28}))["card"]
    w, total = c["session"]["weather"], c["session"]["total"]
    minutes = lambda x: int(x[:2]) * 60 + int(x[3:])
    assert c["eased"] and total < E.ladder_session(0)["total"] and minutes(w["to"]) - minutes(w["from"]) == total


def test_place_without_coordinates_asks_for_them(tab):
    tab("prefs", prefs(places=[{"name": "Dolina"}]))
    assert tab("week", {"monday": str(MON), "week": {**FREE, "place": "Dolina"}})["weather"] == "no_coords"
    assert tab("week", {"monday": str(MON), "week": FREE})["weather"] == "no_place"
    assert tab("prefs", prefs(mode="pause"))["weather"] == "off"


# --- godziny i meteogram ---------------------------------------------------------------

def test_rain_reported_for_preceding_hour_lands_in_the_right_one(monkeypatch):
    """Serwis podaje o 18:00 deszcz z godziny 17–18, a temperaturę dokładnie z 18:00."""
    monkeypatch.setattr(W, "_get", api([], h18={"rain": 2, "gust": 50, "code": 61, "temp": 4}))
    f = W.forecast(50.0, 20.0)
    a, b = f[f"{TODAY}T17:00"], f[f"{TODAY}T18:00"]
    assert (a["rain"], a["gust"], a["code"], a["temp"]) == (2, 50, 61, 10)
    assert (b["rain"], b["gust"], b["code"], b["temp"]) == (0, 15, 1, 4)
    assert f[max(f)]["rain"] is None and f[max(f)]["temp"] == 10


def test_day_rows_need_whole_day():
    f = hours(h3={"rain": 0.44, "code": 71, "temp": -1.26}, h4={"rain": None})
    rows = W.day_rows(f, TODAY)
    assert len(rows) == 24 and rows[3] == {"temp": -1.3, "rain": 0.4, "prob": 0, "snow": True}
    assert rows[4]["rain"] == 0 and not rows[4]["snow"]
    del f[f"{TODAY}T23:00"]
    assert W.day_rows(f, TODAY) is None and W.day_rows(f, TODAY + timedelta(days=30)) is None


def test_meteogram_only_for_training_still_ahead(card, monkeypatch):
    assert list(card(hours())["meteo"]) == [str(TODAY)] and card(None)["meteo"] == {}
    activity(40)
    monkeypatch.setattr(W, "forecast", lambda lat, lon: hours())
    from training import service
    assert service.state(EMAIL, TODAY)["meteo"] == {}
