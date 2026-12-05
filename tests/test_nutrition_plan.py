"""Moduł żywieniowy, etap 3: planer, dziennik, „na mieście”, endpointy."""
from datetime import date, timedelta

import pytest

from conftest import EMAIL, TODAY
from nutrition import catalog, planner, prefs, service

CHOICES = {c.id: c for c in prefs.choices(prefs.Prefs())}
MEALS = {"breakfast": CHOICES["jaglanka-kakaowa-z-bananem"], "lunch": CHOICES["chili-z-indykiem"],
         "dinner": CHOICES["minestrone-z-fasola"]}
TARGETS = {"base": 2340, "training": 2790}
START = date(2026, 12, 6)


def plan(**kw):
    args = dict(start=START, day_types=["base", "base", "training", "base"], targets=TARGETS, meals=MEALS,
                weight_kg=73.3, floor_kcal=1930)
    return planner.build_plan(**{**args, **kw})


# --- planer ------------------------------------------------------------------

def test_boxes_follow_day_targets_and_shares_sum_to_pot():
    p = plan()
    for d in p["days"]:
        assert sum(b["kcal"] for b in d["boxes"].values()) == pytest.approx(d["kcal"], abs=2)
        assert d["totals"]["kcal"] == pytest.approx(d["kcal"], abs=2)
    for m in MEALS:
        assert sum(d["boxes"][m]["share"] for d in p["days"]) == pytest.approx(100, abs=0.3)
    assert p["days"][2]["boxes"]["lunch"]["kcal"] > p["days"][0]["boxes"]["lunch"]["kcal"]


def test_pot_matches_recipe_nutrition_and_typical_day_has_no_warnings():
    p = plan()
    for m, r in p["recipes"].items():
        pot = catalog.nutrition({i["id"]: i["g"] for i in r["ingredients"]})
        assert pot.kcal == pytest.approx(r["pot_kcal"], rel=0.02)
    assert p["warnings"] == [] and all(d["warnings"] == [] for d in p["days"])


def test_day_four_box_is_frozen_when_recipe_lasts_three_days():
    meals = {**MEALS, "dinner": CHOICES["salatka-z-bulgurem-i-kurczakiem"]}   # 3 dni, nie do mrożenia
    p = plan(meals=meals)
    assert any("wytrzymuje 3 dni" in w for w in p["warnings"])
    assert [d["boxes"]["dinner"]["frozen"] for d in p["days"]] == [False, False, False, True]


def test_extra_freezer_portions_grow_the_pot():
    base, extra = plan(), plan(extra_portions={"lunch": 2})
    assert extra["recipes"]["lunch"]["pot_kcal"] > base["recipes"]["lunch"]["pot_kcal"] * 1.4
    assert extra["recipes"]["lunch"]["eat_by"] == (START + timedelta(days=planner.FREEZER_DAYS)).isoformat()
    assert sum(d["boxes"]["lunch"]["share"] for d in extra["days"]) < 70


def test_floor_and_adjust():
    p = plan(adjust=[-200, -900, 0, 0])
    assert p["days"][0]["kcal"] == 2140 and p["days"][1]["kcal"] == 1930


def test_low_sodium_and_potassium_warnings(monkeypatch):
    cfg = catalog.config()
    strict = cfg.model_copy(update={"limits": cfg.limits.model_copy(update={"sodium_max_mg": 500, "potassium_min_mg": 9000})})
    monkeypatch.setattr(catalog, "config", lambda: strict)
    w = " ".join(plan()["days"][0]["warnings"])
    assert "Sód" in w and "Potas" in w and "banan" in w


def test_shopping_list_packages_and_pantry():
    items = {i["id"]: i for c in plan(extra_portions={"lunch": 2})["shopping"] for i in c["items"]}
    assert "sprawdź w szafce" in items["oliwa"]["buy"]
    assert items["pomidory_krojone"]["buy"].endswith(("puszki", "puszek"))
    assert all(i["leftover_g"] >= 0 for i in items.values())
    garlic = items.get("czosnek")
    if garlic:
        assert "ząbek" not in garlic["buy"] or garlic["buy"].startswith("1 ")


def test_polish_plurals():
    assert [planner._plural("puszka", n) for n in (1, 2, 5, 12, 22)] == ["puszka", "puszki", "puszek", "puszek", "puszki"]
    assert planner._pieces(40, 5, "ząbek") == "≈ 8 ząbków"
    assert planner._pieces(60, 40, "cytryna") == "≈ 1½ cytryny"


def test_candidates_prefer_least_recent_and_fitting():
    ch = list(CHOICES.values())
    first = planner.candidates(ch, "lunch", 4, {"chili-z-indykiem": "2026-11-30"})[0]
    assert first.id != "chili-z-indykiem"
    dinners = [c.id for c in planner.candidates(ch, "dinner", 4, {})]
    assert dinners[-1] == "salatka-z-bulgurem-i-kurczakiem"     # 3 dni, nie do mrożenia


def test_spread_and_debt():
    assert planner.spread_surplus(-100, 2300) is None
    assert planner.spread_surplus(700, 2300) == {"days": 4, "per_day": 180}
    assert planner.debt_adjustments(500, ["base", "base", "training"], TARGETS) == [-230, -230, -40]


def test_default_day_types_from_typical_week():
    # trening co sobotę przez 8 tygodni -> sobota w planie jest treningowa, reszta bazowa
    sat = START + timedelta(days=(5 - START.weekday()) % 7)
    acts = [{"startTimeLocal": f"{(sat - timedelta(weeks=w)).isoformat()} 08:00", "calories": 500} for w in range(1, 9)]
    types = planner.default_day_types(acts, START, 4, 300, START)
    expect = ["training" if (START + timedelta(days=i)).weekday() == 5 else "base" for i in range(4)]
    assert types == expect


# --- serwis i API ------------------------------------------------------------

@pytest.fixture
def session(analyze):
    r = analyze(days=40)
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['session']}"}


def test_nutrition_requires_session(client):
    assert client.post("/api/nutrition/state", json={}).status_code == 401
    assert client.post("/api/nutrition/state", json={}, headers={"Authorization": "Bearer zly"}).status_code == 401


def test_session_token_is_not_stored_in_clear(session):
    import store
    token = session["Authorization"].split()[1]
    with store.connect() as db:
        dump = "\n".join(map(str, db.iterdump()))
    assert token not in dump


def test_state_plan_and_shopping(client, session, analyze):
    st = client.post("/api/nutrition/state", json={}, headers=session).json()
    assert st["energy"]["targets"]["base"] > 0 and st["plan"] is None
    assert len(st["default_day_types"]) == st["default_days"]
    calls_before = len(analyze.account.calls)
    r = client.post("/api/nutrition/plan", headers=session,
                    json={"start_date": st["default_start"], "day_types": ["base", "training", "base"], "extra_lunch": 2})
    assert r.status_code == 200, r.text
    p = r.json()["plan"]
    assert p["start"] == st["default_start"] and len(p["days"]) == 3 and p["shopping"]
    assert p["days"][1]["kcal"] > p["days"][0]["kcal"]
    assert len(analyze.account.calls) == calls_before        # żadnych zapytań do Garmina


def test_plan_respects_prefs_and_rotation(client, session):
    h = session
    assert client.post("/api/nutrition/prefs", headers=h,
                       json={"dislike_recipes": {"chili-z-indykiem": ""}}).status_code == 200
    start = (TODAY + timedelta(days=1)).isoformat()
    p1 = client.post("/api/nutrition/plan", headers=h, json={"start_date": start, "day_types": ["base"] * 3}).json()["plan"]
    assert p1["recipes"]["lunch"]["id"] != "chili-z-indykiem"
    start2 = (TODAY + timedelta(days=4)).isoformat()
    p2 = client.post("/api/nutrition/plan", headers=h, json={"start_date": start2, "day_types": ["base"] * 3}).json()["plan"]
    assert p2["recipes"]["lunch"]["id"] != p1["recipes"]["lunch"]["id"]
    r = client.post("/api/nutrition/plan", headers=h,
                    json={"start_date": start, "day_types": ["base"] * 3, "recipes": {"lunch": "chili-z-indykiem"}})
    assert r.status_code == 422 and "Nie lubisz" in r.json()["detail"]
    assert client.post("/api/nutrition/prefs", headers=h, json={"dislike_foods": {"kolendra": ""}}).status_code == 422


def test_plan_validation(client, session):
    bad = [{"start_date": "2020-01-01", "day_types": ["base"] * 3},
           {"start_date": TODAY.isoformat(), "day_types": ["base", "rest", "base"]},
           {"start_date": TODAY.isoformat(), "day_types": ["base"] * 3, "extra_lunch": 3}]
    for b in bad:
        assert client.post("/api/nutrition/plan", headers=session, json=b).status_code == 422


def test_tick_out_and_debt_flow(client, session):
    h = session
    start = TODAY - timedelta(days=1)
    client.post("/api/nutrition/plan", headers=h, json={"start_date": start.isoformat(), "day_types": ["base"] * 4})
    today = TODAY.isoformat()
    assert client.post("/api/nutrition/eat", headers=h, json={"date": today, "meal": "breakfast"}).status_code == 200
    assert client.post("/api/nutrition/eat", headers=h, json={"date": today, "meal": "lunch"}).status_code == 200
    out = client.post("/api/nutrition/out", headers=h,
                      json={"date": today, "meal": "lunch", "name": "Kebab", "kcal": 1600}).json()
    assert out["surplus"] > 0 and "Jedz normalnie" in out["message"] and "nie jedz" not in out["message"].lower()
    st = client.post("/api/nutrition/state", json={}, headers=h).json()
    today_log = [e for e in st["log"] if e["date"] == today]
    assert {(e["meal"], e["source"]) for e in today_log} == {("breakfast", "box"), ("lunch", "out")}
    assert st["today_summary"]["eaten"] == sum(e["data"]["kcal"] for e in today_log)
    assert st["debt"]["kcal"] == out["surplus"]

    nxt = (TODAY + timedelta(days=1)).isoformat()
    p = client.post("/api/nutrition/plan", headers=h, json={"start_date": nxt, "day_types": ["base"] * 3}).json()["plan"]
    cap = sum(round(planner.MAX_DAILY_CUT * d["kcal"] / 0.9 / 10) * 10 for d in p["days"])
    assert p["meta"]["debt_kcal"] == pytest.approx(min(out["surplus"], cap), abs=30)
    assert sum(d["adjust"] for d in p["days"]) == -p["meta"]["debt_kcal"]
    # ponowne wygenerowanie tego samego planu liczy dług jeszcze raz, ale inny plan już nie
    p_again = client.post("/api/nutrition/plan", headers=h, json={"start_date": nxt, "day_types": ["base"] * 3}).json()["plan"]
    assert p_again["meta"]["debt_kcal"] == p["meta"]["debt_kcal"]
    later = (TODAY + timedelta(days=2)).isoformat()
    p3 = client.post("/api/nutrition/plan", headers=h, json={"start_date": later, "day_types": ["base"] * 3}).json()["plan"]
    assert p3["meta"]["debt_kcal"] == 0

    assert client.post("/api/nutrition/out/delete", headers=h, json={"id": out["id"]}).status_code == 200
    assert client.post("/api/nutrition/out/delete", headers=h, json={"id": out["id"]}).status_code == 422


def test_out_without_spread_and_extra(client, session):
    h = session
    r = client.post("/api/nutrition/out", headers=h, json={"date": TODAY.isoformat(), "meal": "extra",
                                                           "name": "Lody", "kcal": 300, "spread": False}).json()
    assert r["surplus"] == 300 and not r["spread"] and "bez korekty" in r["message"]
    assert client.post("/api/nutrition/state", json={}, headers=h).json()["debt"]["kcal"] == 0
    assert client.post("/api/nutrition/out", headers=h, json={"date": TODAY.isoformat(), "meal": "extra",
                                                              "name": "", "kcal": 300}).status_code == 422


def test_leftover_hint_only_for_tick_users(client, session):
    h = session
    start = TODAY - timedelta(days=1)
    client.post("/api/nutrition/plan", headers=h, json={"start_date": start.isoformat(), "day_types": ["base"] * 4})
    assert client.post("/api/nutrition/state", json={}, headers=h).json()["leftovers"] == []
    client.post("/api/nutrition/eat", headers=h, json={"date": start.isoformat(), "meal": "breakfast"})
    left = client.post("/api/nutrition/state", json={}, headers=h).json()["leftovers"]
    assert left and all(x["date"] < TODAY.isoformat() for x in left)
    assert ("breakfast", start.isoformat()) not in {(x["meal"], x["date"]) for x in left}


def test_goal_settings(client, session):
    h = session
    r = client.post("/api/nutrition/goal", headers=h, json={"mode": "reduce", "rate": 0.15}).json()
    assert r["goal_settings"] == {"mode": "reduce", "rate": 0.15}
    assert r["energy"]["targets"]["base"] < r["energy"]["expenditure"]["base"]["kcal"]
    assert client.post("/api/nutrition/goal", headers=h, json={"mode": "bulk", "rate": 0.1}).status_code == 422


def test_logout_ends_session(client, session):
    client.post("/api/logout", headers=session)
    assert client.post("/api/nutrition/state", json={}, headers=session).status_code == 401
