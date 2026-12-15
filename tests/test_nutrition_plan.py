"""Moduł żywieniowy, etap 3: planer (garnki, rotacja, zamrażarka), dziennik, „na mieście”, endpointy."""
from datetime import date, timedelta

import pytest

from conftest import EMAIL, TODAY
from nutrition import catalog, planner, prefs, service

CHOICES = {c.id: c for c in prefs.choices(prefs.Prefs())}
BF = [CHOICES["jaglanka-kakaowa-z-bananem"], CHOICES["owsianka-nocna-z-jablkiem"]]
MAINS = [CHOICES["chili-z-indykiem"], CHOICES["minestrone-z-fasola"], CHOICES["curry-z-ciecierzyca-i-batatem"]]
TARGETS = {"base": 2340, "training": 2790}
START = date(2026, 12, 6)


def plan(**kw):
    args = dict(start=START, day_types=["base", "base", "training", "base"], targets=TARGETS, breakfasts=BF,
                mains=MAINS, weight_kg=73.3, floor_kcal=1930)
    return planner.build_plan(**{**args, **kw})


def frozen_portion(i, rid, kcal=900):
    n = catalog.nutrition(CHOICES[rid].ingredients)
    return {"id": i, "recipe_id": rid, "name": CHOICES[rid].recipe.name, "meal": CHOICES[rid].recipe.meal, "kcal": kcal,
            "eat_by": "2027-02-01", "per_kcal": {f: getattr(n, f) / n.kcal for f in catalog.NUTRIENTS}}


def recipe_days(p):
    """{recipe_id: [indeksy dni]}"""
    out = {}
    for i, d in enumerate(p["days"]):
        for b in d["boxes"].values():
            out.setdefault(b["recipe_id"], []).append(i)
    return out


# --- planer ------------------------------------------------------------------

def test_boxes_follow_day_targets_and_shares_sum_to_pot():
    p = plan()
    for d in p["days"]:
        assert sum(b["kcal"] for b in d["boxes"].values()) == pytest.approx(d["kcal"], abs=3)
        assert d["totals"]["kcal"] == pytest.approx(d["kcal"], abs=3)
    for r in p["pots"]:
        boxes = sum(b["share"] for d in p["days"] for b in d["boxes"].values() if b.get("pot") == r["key"])
        frozen = r["freeze_n"] * (r["freeze_share"] or 0)
        assert boxes + frozen == pytest.approx(100, abs=0.5)


def test_no_dish_twice_a_day_and_never_three_days_running():
    for n in (3, 4):
        p = plan(day_types=["base"] * n)
        for d in p["days"]:
            ids = [b["recipe_id"] for b in d["boxes"].values()]
            assert len(ids) == len(set(ids))
        for rid, days in recipe_days(p).items():
            assert not any(x in days and x + 1 in days and x + 2 in days for x in days), (rid, days)


def test_breakfasts_alternate():
    p = plan()
    assert [d["boxes"]["breakfast"]["recipe_id"] for d in p["days"]] in (
        [BF[0].id, BF[1].id] * 2, [BF[1].id, BF[0].id] * 2)


def test_half_of_each_main_pot_goes_to_freezer():
    p = plan(freeze="half")
    for r in p["pots"]:
        assert r["freeze_n"] == (r["boxes"] if r["kind"] == "main" else 0)
    assert len(p["to_freeze"]) == sum(r["freeze_n"] for r in p["pots"]) == 8
    assert all(x["eat_by"] == (START + timedelta(days=planner.FREEZER_DAYS)).isoformat() for x in p["to_freeze"])
    assert plan(freeze="none")["to_freeze"] == []


def test_pot_matches_recipe_nutrition():
    for r in plan()["pots"]:
        pot = catalog.nutrition({i["id"]: i["g"] for i in r["ingredients"]})
        assert pot.kcal == pytest.approx(r["pot_kcal"], rel=0.02)


def test_freezer_portions_fill_days_and_fresh_boxes_close_the_target():
    frz = [frozen_portion(1, "gulasz-z-kurczaka-z-gryka"), frozen_portion(2, "zupa-z-soczewicy", 800)]
    p = plan(day_types=["base", "training", "base"], mains=MAINS[:2], freezer=frz)
    used = [b for d in p["days"] for b in d["boxes"].values() if b["source"] == "freezer"]
    assert sorted(b["freezer_id"] for b in used) == [1, 2]
    for d in p["days"]:
        assert sum(b["kcal"] for b in d["boxes"].values()) == pytest.approx(d["kcal"], abs=3)
    for rid, days in recipe_days(p).items():
        assert all(b - a > 1 for a, b in zip(days, days[1:])) or rid.startswith(("jaglanka", "owsianka")), (rid, days)


def test_non_freezable_main_is_not_doubled_and_waits_no_longer_than_fridge():
    p = plan(mains=[CHOICES["salatka-z-bulgurem-i-kurczakiem"], MAINS[0], MAINS[1]])   # sałatka: 3 dni, bez mrożenia
    salad = next(r for r in p["pots"] if r["id"] == "salatka-z-bulgurem-i-kurczakiem")
    assert salad["freeze_n"] == 0 and any("nie nadaje się do mrożenia" in w for w in p["warnings"])
    assert max(recipe_days(p)["salatka-z-bulgurem-i-kurczakiem"]) <= 2


def test_costs_of_boxes_days_and_pots_add_up():
    p = plan()
    for pot in p["pots"]:
        boxes = [b["cost"] for d in p["days"] for b in d["boxes"].values() if b.get("pot") == pot["key"]]
        frozen = [x["cost"] for x in p["to_freeze"] if x["recipe_id"] == pot["id"]]
        assert len(frozen) == pot["freeze_n"]
        assert sum(boxes) + sum(frozen) == pytest.approx(pot["cost"], rel=0.03)   # gramy garnka są zaokrąglone
    for d in p["days"]:
        assert d["cost"] == pytest.approx(sum(b["cost"] for b in d["boxes"].values()), abs=0.02)
        assert d["cost_missing"] == 0 and 5 < d["cost"] < 100
    assert p["cost"]["cooked"] == pytest.approx(sum(x["cost"] for x in p["pots"]), abs=0.02)
    # paragon: całe opakowania, bez szafki; zwykle więcej niż koszt zużytych składników
    lines = [it for s in p["shopping"] for it in s["items"]]
    assert all((it["receipt"] is None) == (it["id"] in {"sol", "olej_rzepakowy", "oliwa", "curry", "kmin_rzymski",
               "oregano", "cynamon", "papryka_wedzona", "papryka_slodka", "pieprz", "kurkuma", "imbir_mielony",
               "majeranek", "tymianek", "bazylia", "ocet_jablkowy"}) for it in lines)
    assert p["cost"]["receipt"] == pytest.approx(sum(it["receipt"]["price"] for it in lines if it["receipt"]), abs=0.02)
    assert "Kmin rzymski" in p["cost"]["estimated"]                 # cena szacunkowa jest oznaczona


def test_receipt_line_packages_loose_and_waste():
    pr = catalog.prices()
    o = pr["indyk_mielony"].offers[0]                               # pakowany: całe opakowania
    r = planner.receipt_line("indyk_mielony", o.grams * 1.5)
    assert r["packages"] == 2 and r["price"] == pytest.approx(2 * o.price)
    assert planner.receipt_line("indyk_mielony", o.grams * 1.03)["packages"] == 1      # 5% luzu
    b = pr["banan"]                                                  # na wagę: za masę, z obierkami
    r = planner.receipt_line("banan", 100)
    assert r["packages"] is None
    assert r["price"] == pytest.approx(b.offers[0].price * 100 / (1 - b.waste_pct / 100) / b.offers[0].grams, abs=0.01)
    r = planner.receipt_line("gruszka", 135)                        # szacunek za kg – też za masę
    assert r["estimated"] and r["packages"] is None and r["price"] < pr["gruszka"].offers[0].price / 2


def test_old_freezer_portion_without_cost():
    old = frozen_portion(1, "chili-z-indykiem")                      # zamrożona przed wprowadzeniem cen
    new = {**frozen_portion(2, "minestrone-z-fasola"), "cost": 7.5}
    p = plan(freezer=[old, new], day_types=["base"] * 3)
    boxes = [b for d in p["days"] for b in d["boxes"].values() if b["source"] == "freezer"]
    assert sorted(b["cost"] is None for b in boxes) == [False, True]
    assert sum(d["cost_missing"] for d in p["days"]) == 1
    day = next(d for d in p["days"] if any(b.get("freezer_id") == 2 for b in d["boxes"].values()))
    assert day["cost"] == pytest.approx(sum(b["cost"] for b in day["boxes"].values() if b["cost"] is not None), abs=0.02)


def test_pick_mains_rotates_and_mixes_kinds():
    ch = list(CHOICES.values())
    two = planner.pick_mains(ch, 2, 3, {"chili-z-indykiem": "2026-11-30"})
    assert "chili-z-indykiem" not in [c.id for c in two]
    assert {c.recipe.meal for c in two} == {"lunch", "dinner"}
    assert len(planner.pick_breakfasts(ch, 3, {})) == 2


def test_choose_freezer_prefers_oldest_distinct():
    stock = [frozen_portion(i, rid) | {"eat_by": f"2027-01-0{i}"} for i, rid in
             enumerate(["chili-z-indykiem", "chili-z-indykiem", "zupa-z-soczewicy", "gulasz-z-kurczaka-z-gryka"], 1)]
    got = planner.choose_freezer(stock, 3, 2, exclude={"gulasz-z-kurczaka-z-gryka"})
    assert [x["id"] for x in got] == [1, 3]
    assert planner.default_main_pots(0) == 3 and planner.default_main_pots(4) == 2
    assert planner.default_freeze(2, 3) == "half" and planner.default_freeze(6, 3) == "none"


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
    items = {i["id"]: i for c in plan()["shopping"] for i in c["items"]}
    assert "sprawdź w szafce" in items["oliwa"]["buy"]
    assert items["pomidory_krojone"]["buy"].endswith(("puszki", "puszek"))
    assert all(i["leftover_g"] >= 0 for i in items.values())


def test_polish_plurals():
    assert [planner._plural("puszka", n) for n in (1, 2, 5, 12, 22)] == ["puszka", "puszki", "puszek", "puszek", "puszki"]
    assert planner._pieces(40, 5, "ząbek") == "≈ 8 ząbków"
    assert planner._pieces(60, 40, "cytryna") == "≈ 1½ cytryny"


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
                    json={"start_date": st["default_start"], "day_types": ["base", "training", "base"]})
    assert r.status_code == 200, r.text
    p = r.json()["plan"]
    assert p["start"] == st["default_start"] and len(p["days"]) == 3 and p["shopping"]
    assert st["default_main_pots"] == 3 and len([x for x in p["pots"] if x["kind"] == "main"]) == 3
    assert p["days"][1]["kcal"] > p["days"][0]["kcal"]
    assert len(analyze.account.calls) == calls_before        # żadnych zapytań do Garmina


def mains_of(p):
    return {x["id"] for x in p["pots"] if x["kind"] == "main"}


def test_plan_respects_prefs_and_rotation(client, session):
    h = session
    assert client.post("/api/nutrition/prefs", headers=h,
                       json={"dislike_recipes": {"chili-z-indykiem": ""}}).status_code == 200
    start = (TODAY + timedelta(days=1)).isoformat()
    p1 = client.post("/api/nutrition/plan", headers=h, json={"start_date": start, "day_types": ["base"] * 3}).json()["plan"]
    assert "chili-z-indykiem" not in mains_of(p1)
    start2 = (TODAY + timedelta(days=4)).isoformat()
    p2 = client.post("/api/nutrition/plan", headers=h, json={"start_date": start2, "day_types": ["base"] * 3,
                                                             "main_pots": 2}).json()["plan"]
    assert not mains_of(p2) & mains_of(p1)                  # nowe dania, stare są w zamrażarce
    assert {b["recipe_id"] for d in p2["days"] for b in d["boxes"].values() if b["source"] == "freezer"} <= mains_of(p1)
    r = client.post("/api/nutrition/plan", headers=h,
                    json={"start_date": start, "day_types": ["base"] * 3, "mains": ["chili-z-indykiem"]})
    assert r.status_code == 422 and "Nie lubisz" in r.json()["detail"]
    assert client.post("/api/nutrition/prefs", headers=h, json={"dislike_foods": {"kolendra": ""}}).status_code == 422


def test_freezer_flow(client, session):
    h = session
    s1 = (TODAY + timedelta(days=1)).isoformat()
    p1 = client.post("/api/nutrition/plan", headers=h, json={"start_date": s1, "day_types": ["base"] * 3}).json()["plan"]
    n_frozen = len(p1["to_freeze"])
    assert n_frozen == 6                                     # 3 dania × 2 porcje
    assert p1["cost"]["cooked"] > 0
    # ponowne ułożenie tego samego planu nie dubluje porcji
    st = client.post("/api/nutrition/plan", headers=h, json={"start_date": s1, "day_types": ["base"] * 3}).json()
    assert len(st["freezer"]) == n_frozen and all(x["planned"] for x in st["freezer"])
    s2 = (TODAY + timedelta(days=4)).isoformat()
    st2 = client.post("/api/nutrition/plan", headers=h, json={"start_date": s2, "day_types": ["base"] * 3, "main_pots": 2}).json()
    used = [b for d in st2["plan"]["days"] for b in d["boxes"].values() if b["source"] == "freezer"]
    assert all(b["cost"] > 0 for b in used)                  # koszt porcji zapisany w zamrażarce
    assert all(x["cost"] > 0 for x in st2["freezer"])
    assert len(used) == 2 and sum(x["status"] == "reserved" for x in st2["freezer"]) == 2
    # porcja wzięta do planu wraca do zamrażarki, gdy w tym dniu jesz na mieście
    day = next(d for d in st2["plan"]["days"] if any(b["source"] == "freezer" for b in d["boxes"].values()))
    meal = next(m for m, b in day["boxes"].items() if b["source"] == "freezer")
    client.post("/api/nutrition/out", headers=h, json={"date": day["date"], "meal": meal, "name": "Pizza", "kcal": 900})
    fid = day["boxes"][meal]["freezer_id"]
    st3 = client.post("/api/nutrition/state", json={"plan_start": s2}, headers=h).json()
    assert next(x for x in st3["freezer"] if x["id"] == fid)["status"] == "in"
    r = client.post("/api/nutrition/freezer/remove", headers=h, json={"id": fid, "reason": "discarded"})
    assert r.status_code == 200 and fid not in [x["id"] for x in r.json()["freezer"]]
    assert client.post("/api/nutrition/freezer/remove", headers=h, json={"id": fid, "reason": "taken"}).status_code == 422


def test_old_plan_format_is_ignored(client, session):
    import store
    store.save_plan(EMAIL, TODAY.isoformat(), {"start": TODAY.isoformat(), "days": [], "recipes": {}})
    assert client.post("/api/nutrition/state", json={}, headers=session).json()["plan"] is None


def test_plan_validation(client, session):
    bad = [{"start_date": "2020-01-01", "day_types": ["base"] * 3},
           {"start_date": TODAY.isoformat(), "day_types": ["base", "rest", "base"]},
           {"start_date": TODAY.isoformat(), "day_types": ["base"] * 3, "main_pots": 5},
           {"start_date": TODAY.isoformat(), "day_types": ["base"] * 3, "freeze": "all"},
           {"start_date": TODAY.isoformat(), "day_types": ["base"] * 3, "mains": ["chili-z-indykiem"] * 2, "main_pots": 2}]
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


def test_four_day_plan_gets_a_breakfast_that_lasts():
    """Dwa najdawniej jedzone śniadania są 3-dniowe – na 4 dni jedno trzeba podmienić."""
    ch = prefs.choices(prefs.Prefs())
    used = {c.id: "2026-12-01" for c in ch if c.recipe.meal == "breakfast" and c.recipe.fridge_days == 4}
    assert all(c.recipe.fridge_days == 3 for c in planner.pick_breakfasts(ch, 3, used))
    bf = planner.pick_breakfasts(ch, 4, used)
    assert len(bf) == 2 and any(c.recipe.fridge_days == 4 for c in bf)
    mains = planner.pick_mains(ch, 3, 4, {})
    plan = planner.build_plan(date(2026, 12, 16), ["base"] * 4, {"base": 2200, "training": 2800}, bf, mains, 75, 1600)
    assert len(plan["days"]) == 4


def test_four_day_plan_with_manual_short_breakfast(client, session, monkeypatch):
    """Ręcznie wybrane śniadanie 3-dniowe: drugie (automatyczne) musi wytrzymać 4 dni,
    także gdy 4-dniowe były jedzone niedawno (automat wybrałby najpierw 3-dniowe)."""
    recent = {c.id: TODAY.isoformat() for c in CHOICES.values()
              if c.recipe.meal == "breakfast" and c.recipe.fridge_days == 4}
    monkeypatch.setattr(service, "last_used", lambda plans: recent)
    start = (TODAY + timedelta(days=1)).isoformat()
    short = ["twarozek-z-jagodami", "salatka-sniadaniowa-z-jajkiem", "skyr-z-owsianka-i-truskawkami",
             "twarozek-z-morelami-i-otrebami"]
    for rid in short:
        r = client.post("/api/nutrition/plan", headers=session,
                        json={"start_date": start, "day_types": ["base"] * 4, "breakfasts": [rid]})
        assert r.status_code == 200, (rid, r.text)
    r = client.post("/api/nutrition/plan", headers=session,
                    json={"start_date": start, "day_types": ["base"] * 4, "breakfasts": short[:2]})
    assert r.status_code == 422 and "4 dni" in r.json()["detail"]


def test_cost_estimate_marks_skip_pantry():
    p = plan(mains=[CHOICES["barszcz-z-fasola-jas"], *MAINS[:2]])
    est = {x["id"]: x["cost_est"] for x in p["pots"]}
    assert est["chili-z-indykiem"] == []                               # tylko przyprawy szacunkowe
    assert est["barszcz-z-fasola-jas"] == ["Fasola Jaś (sucha)", "Koperek"]
    assert "Kmin rzymski" in p["cost"]["estimated"] and "Kmin rzymski" not in p["cost"]["receipt_estimated"]
