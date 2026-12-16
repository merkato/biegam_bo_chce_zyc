"""Moduł żywieniowy dla endpointów: stan, plan, „ptaszki”, „na mieście”.

Wszystko liczone z bazy (dane z Garmina dociąga analiza dashboardu), więc tu
nie ma ani jednego zapytania do Garmina. Zasady z planu:
- „ptaszek” to tylko informacja „zjadłem to pudełko”, bez kontroli lodówki,
- „na mieście” zastępuje pudełko albo jest dodatkiem; nadwyżkę można rozłożyć
  na następny plan (najwyżej −10% celu dziennie) – nigdy „nie jedz”,
- niezjedzone pudełko: tylko podpowiedź „zamroź albo zjedz do …”, i to tylko
  dla kogoś, kto w ogóle używa „ptaszków”.
"""
from datetime import date, timedelta

import store

from . import catalog, claude, energy, finder, pantry, planner, prefs, proposals
from .schema import MEAL_LABELS, TRAIT_LABELS

GOAL_META = "nutrition_goal"
SLOTS = (*MEAL_LABELS, "extra")
SLOT_LABELS = {**MEAL_LABELS, "extra": "Dodatkowo"}
DEBT_DAYS = 7               # nadwyżki „na mieście” z ostatnich 7 dni przed planem
PLAN_START_RANGE = (-1, 14)  # plan od wczoraj do dwóch tygodni naprzód
LEFTOVER_DAYS = 3


# --- cel i wydatek -----------------------------------------------------------

def goal_settings(email: str) -> dict:
    cfg = catalog.config().goal
    s = store.get_meta(email, GOAL_META) or {}
    mode = s.get("mode") if s.get("mode") in energy.GOAL_MODES else cfg.mode
    rate = s.get("rate") if s.get("rate") in energy.REDUCE_RATES else cfg.reduce_rate
    return {"mode": mode, "rate": rate}


def save_goal_settings(email: str, mode: str, rate: float) -> None:
    if mode not in energy.GOAL_MODES:
        raise ValueError(f"Cel: {', '.join(energy.GOAL_MODES)}.")
    if rate not in energy.REDUCE_RATES:
        raise ValueError(f"Tempo redukcji: {', '.join(f'{r:.0%}' for r in energy.REDUCE_RATES)}.")
    store.set_meta(email, GOAL_META, {"mode": mode, "rate": rate})


def energy_state(email: str, today: date) -> dict | None:
    cfg = catalog.config()
    g = goal_settings(email)
    first = (today - timedelta(days=cfg.energy.window_days)).isoformat()
    return energy.summary(
        daily_rows=store.load_daily(email, first, today.isoformat()),
        activities=store.load_activities(email, first, today.isoformat()),
        goal_weight=store.get_meta(email, "weight_goal"),
        today=today, mode=g["mode"], rate=g["rate"], correction=cfg.energy.correction,
        window=cfg.energy.window_days, threshold=cfg.energy.training_kcal,
    )


# --- plany -------------------------------------------------------------------

def _plan_dates(plan: dict) -> list[str]:
    return [d["date"] for d in plan["days"]]


def load_plans(email: str) -> list[dict]:
    """Plany w bieżącym formacie (starsze – jedno danie na posiłek – pomijamy)."""
    return [p for p in store.load_plans(email) if p.get("v") == planner.PLAN_VERSION]


def plan_for_day(plans: list[dict], day: str) -> dict | None:
    """Plan obejmujący dzień (przy nakładaniu się – ten z późniejszym gotowaniem)."""
    for p in plans:                         # load_plans: od najnowszego
        if day in _plan_dates(p):
            return p
    return None


def last_used(plans: list[dict]) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in plans:
        for r in p["pots"]:
            out[r["id"]] = max(out.get(r["id"], ""), p["start"])
    return out


def debt(email: str, start: date) -> dict:
    """Nadwyżka „na mieście” do rozłożenia w planie od `start` (wpisy z „rozłóż”)."""
    first, last = start - timedelta(days=DEBT_DAYS), start - timedelta(days=1)
    entries = [e for e in store.load_log(email, first.isoformat(), last.isoformat())
               if e["source"] == "out" and e["data"].get("spread")
               and e["data"].get("applied_plan") in (None, start.isoformat())
               and e["data"].get("surplus", 0) > 0]
    return {"kcal": round(sum(e["data"]["surplus"] for e in entries)), "ids": [e["id"] for e in entries]}


def freezer_stock(email: str, start: date) -> list[dict]:
    """Porcje, które mogą trafić do planu od `start`: zamrożone wcześniej i jeszcze w terminie."""
    return [x for x in store.load_freezer(email, ("in",))
            if x["frozen_on"] < start.isoformat() and x["eat_by"] >= start.isoformat()]


def _choice(by_id: dict, rid: str, breakfast: bool) -> prefs.Choice:
    c = by_id.get(rid)
    if not c or (c.recipe.meal == "breakfast") != breakfast:
        raise ValueError(f"Nieznany przepis: {rid}.")
    if not c.available:
        raise ValueError(f"{c.recipe.name}: {c.excluded}")
    return c


def make_plan(email: str, today: date, start: date, day_types: list[str], breakfasts: list[str] | None = None,
              mains: list[str] | None = None, main_pots: int | None = None, freeze: str | None = None,
              use_freezer: bool = True) -> dict:
    lo, hi = PLAN_START_RANGE
    if not today + timedelta(days=lo) <= start <= today + timedelta(days=hi):
        raise ValueError("Plan może zaczynać się od wczoraj do dwóch tygodni naprzód.")
    n = len(day_types)
    if n not in (3, 4) or any(t not in planner.DAY_TYPES for t in day_types):
        raise ValueError("Plan ma 3 albo 4 dni, każdy bazowy albo treningowy.")
    if main_pots is not None and main_pots not in (1, 2, 3):
        raise ValueError("Dań obiadowych do ugotowania: 1, 2 albo 3.")
    if freeze is not None and freeze not in ("half", "none"):
        raise ValueError("Zamrażanie: half albo none.")
    s = energy_state(email, today)
    if not s:
        raise ValueError("Brak danych o wydatku energii – uruchom najpierw analizę na dashboardzie.")
    targets, weight = s["targets"], s["goal"]["weight"]
    key = start.isoformat()

    store.reset_plan_freezer(email, key)            # ponowne ułożenie tego samego planu
    catalog.observe(store.load_price_obs())
    have = pantry.stock(email)
    stock = freezer_stock(email, start) if use_freezer else []
    plans = load_plans(email)
    used = last_used([p for p in plans if p["start"] != key])
    all_choices = prefs.choices(prefs.load(email), catalog.recipes_for(email))
    by_id = {c.id: c for c in all_choices}

    bf = [_choice(by_id, r, True) for r in (breakfasts or []) if r][:2]
    manual = len(bf)
    auto = planner.pick_breakfasts(all_choices, n, used, have)
    for c in auto:
        if len(bf) < 2 and c.id not in {x.id for x in bf}:
            bf.append(c)
    if not bf:
        raise ValueError("Brak dostępnego śniadania – sprawdź preferencje.")
    ordered = sorted((c for c in all_choices if c.available and c.recipe.meal == "breakfast"),
                     key=lambda c: planner.rotation_key(c, used, have))
    bf = planner.ensure_lasting_breakfast(bf, manual, ordered, n)
    if not any(c.recipe.fridge_days >= n or c.recipe.freezable for c in bf):
        raise ValueError(f"Na {n} dni co najmniej jedno śniadanie musi wytrzymać {n} dni w lodówce – wybierz inne.")

    k = main_pots or (len([m for m in (mains or []) if m]) or planner.default_main_pots(len(stock)))
    mn = [_choice(by_id, r, False) for r in (mains or []) if r][:k]
    if len({c.id for c in mn}) != len(mn):
        raise ValueError("Każde danie tylko raz.")
    frz = planner.choose_freezer(stock, n, k, {c.id for c in mn})
    for c in planner.pick_mains(all_choices, k, n, used, exclude={c.id for c in mn} | {x["recipe_id"] for x in frz},
                                stock=have):
        if len(mn) < k:
            mn.append(c)
    if len(mn) < k:
        raise ValueError("Za mało dostępnych dań obiadowych – sprawdź preferencje albo wybierz mniej dań.")
    frz = planner.choose_freezer(stock, n, k, {c.id for c in mn})
    freeze = freeze or planner.default_freeze(len(stock) - len(frz), n)

    d = debt(email, start)
    adjust = planner.debt_adjustments(d["kcal"], day_types, targets)
    plan = planner.build_plan(start, day_types, targets, bf, mn, weight, s["expenditure"]["bmr_kcal"],
                              freezer=frz, adjust=adjust, freeze=freeze, pantry=have)
    applied = -sum(adjust)
    plan["meta"] = {"targets": targets, "goal": s["goal"], "debt_kcal": applied, "debt_ids": d["ids"] if applied else [],
                    "freeze": freeze}
    store.save_plan(email, key, plan)
    for day in plan["days"]:
        for b in day["boxes"].values():
            if b["source"] == "freezer":
                store.reserve_freezer(email, b["freezer_id"], key, day["date"])
    store.add_freezer(email, plan["to_freeze"], key, key)
    for e in store.load_log(email, (start - timedelta(days=DEBT_DAYS)).isoformat(), key):
        if e["id"] in plan["meta"]["debt_ids"]:
            store.update_log_data(email, e["id"], {**e["data"], "applied_plan": key})
    return plan


def freezer_list(email: str, today: date) -> list[dict]:
    """Co jest w zamrażarce (porcje wzięte do planu na miniony dzień uznajemy za zjedzone)."""
    out = []
    for x in store.load_freezer(email):
        if x["status"] == "reserved" and x["reserved_day"] < today.isoformat():
            continue
        out.append({k: x[k] for k in ("id", "recipe_id", "name", "meal", "kcal", "frozen_on", "eat_by",
                                      "status", "reserved_day")} | {"cost": x.get("cost"), "ready": x.get("ready", False),
                                                                    "heat": x.get("heat"), "expired": x["eat_by"] < today.isoformat(),
                                                                    "planned": x["frozen_on"] > today.isoformat()})
    return out


READY_PREFIX = "gotowe:"
READY_KEEP_DAYS = 90          # bez daty z opakowania: zjeść w ciągu 3 miesięcy


def ready_listing(email: str) -> list[dict]:
    """Dania gotowe do wyboru: wartości porcji, koszt i cechy, których nie lubisz."""
    disliked = prefs.load(email).dislike_traits
    out = []
    for k, r in catalog.ready_meals().items():
        n = catalog.ready_portion(r)
        out.append({"id": k, "name": r.name, "store": r.store, "portions": r.portions, "kcal": round(n.kcal),
                    "sodium_mg": round(n.sodium_mg), "protein": round(n.protein, 1), "heat": r.heat,
                    "cost": round(r.price / r.portions, 2), "estimated": r.price_source == "szacunek",
                    "disliked": [TRAIT_LABELS[t] for t in r.traits if t in disliked]})
    return out


def add_ready(email: str, today: date, ready_id: str, packs: int, eat_by: str | None = None) -> None:
    """Kupione danie gotowe -> porcje w zamrażarce (planer weźmie je jak własne porcje)."""
    r = catalog.ready_meals().get(ready_id)
    if r is None:
        raise ValueError("Nie ma takiego dania gotowego.")
    if not 1 <= packs <= 10:
        raise ValueError("Opakowań: od 1 do 10.")
    if eat_by:
        try:
            day = date.fromisoformat(eat_by)
        except ValueError:
            raise ValueError("Data „najlepiej spożyć przed” w formacie RRRR-MM-DD.")
        if not today <= day <= today + timedelta(days=730):
            raise ValueError("Data „najlepiej spożyć przed” od dziś do dwóch lat naprzód.")
    else:
        day = today + timedelta(days=READY_KEEP_DAYS)
    n = catalog.ready_portion(r)
    portion = {"recipe_id": READY_PREFIX + ready_id, "name": r.name, "meal": "lunch", "kcal": round(n.kcal),
               "per_kcal": {f: getattr(n, f) / n.kcal for f in catalog.NUTRIENTS}, "eat_by": day.isoformat(),
               "cost": round(r.price / r.portions, 2), "cost_est": [r.name] if r.price_source == "szacunek" else [],
               "ready": True, "heat": r.heat}
    store.add_freezer(email, [portion] * (packs * r.portions), today.isoformat(), "gotowe")


def freezer_remove(email: str, portion_id: int, reason: str) -> None:
    if reason not in ("taken", "discarded"):
        raise ValueError("Powód: taken albo discarded.")
    if not store.remove_freezer(email, portion_id, reason):
        raise ValueError("Nie ma takiej porcji w zamrażarce.")


# --- dziennik ----------------------------------------------------------------

def _check_slot(day: str, meal: str) -> None:
    date.fromisoformat(day)
    if meal not in SLOTS:
        raise ValueError(f"Posiłek: {', '.join(SLOTS)}.")


def tick(email: str, day: str, meal: str, on: bool) -> None:
    """„Ptaszek” przy pudełku z planu: zjadłem (on) / cofnij."""
    _check_slot(day, meal)
    if meal == "extra":
        raise ValueError("Ptaszek dotyczy pudełka z planu.")
    store.delete_log(email, day=day, meal=meal, source="box")
    if not on:
        return
    plan = plan_for_day(load_plans(email), day)
    if not plan:
        raise ValueError("Na ten dzień nie ma planu.")
    box = next(d for d in plan["days"] if d["date"] == day)["boxes"][meal]
    # Pudełko zamiast wcześniejszego wpisu „na mieście” w tym samym slocie? Zostawiamy oba –
    # mogło być i jedno, i drugie; użytkownik sam usuwa, co trzeba.
    store.add_log(email, day, meal, "box", {"plan": plan["start"], "kcal": box["kcal"], "recipe": box["name"]})


def add_out(email: str, today: date, day: str, meal: str, name: str, kcal: float,
            spread: bool = True, note: str = "", sodium_mg: float | None = None) -> dict:
    """Wpis „na mieście”. meal = posiłek, który zastępuje, albo 'extra' (dodatkowo)."""
    _check_slot(day, meal)
    name = name.strip()
    if not name or len(name) > 120 or len(note) > 500:
        raise ValueError("Podaj nazwę (do 120 znaków).")
    if not 0 < kcal <= 5000:
        raise ValueError("Kalorie: od 1 do 5000 kcal.")
    if sodium_mg is not None and not 0 <= sodium_mg <= 20000:
        raise ValueError("Sód: od 0 do 20000 mg.")
    replaced = 0.0
    plan = plan_for_day(load_plans(email), day)
    if meal != "extra":
        if plan:
            box = next(d for d in plan["days"] if d["date"] == day)["boxes"][meal]
            replaced = box["kcal"]
            if box["source"] == "freezer":          # porcja wraca do zamrażarki
                store.release_freezer(email, box["freezer_id"])
        else:
            s = energy_state(email, today)
            replaced = s["targets"]["base"] * catalog.config().meals[meal] if s else 0
        store.delete_log(email, day=day, meal=meal, source="box")    # zastępuje pudełko
    surplus = round(kcal - replaced)
    data = {"name": name, "kcal": round(kcal), "replaced_kcal": round(replaced), "surplus": surplus,
            "spread": bool(spread) and surplus > 0, "note": note.strip(), "applied_plan": None}
    if sodium_mg is not None:
        data["sodium_mg"] = round(sodium_mg)
    entry_id = store.add_log(email, day, meal, "out", data)
    return {"id": entry_id, **data, "message": out_message(email, today, surplus, data["spread"])}


def out_message(email: str, today: date, surplus: float, spread: bool) -> str:
    if surplus <= 0:
        return "Zmieściło się w planie dnia – nic nie zmieniamy."
    s = energy_state(email, today)
    base = s["targets"]["base"] if s else 2000
    sp = planner.spread_surplus(surplus, base)
    if not spread:
        return f"Nadwyżka ok. {surplus:.0f} kcal – zapisane, bez korekty planu."
    if sp["days"] <= 3:
        return (f"Nadwyżka ok. {surplus:.0f} kcal. Następny plan będzie lżejszy o ok. {sp['per_day']} kcal "
                f"przez {sp['days']} {'dzień' if sp['days'] == 1 else 'dni'} (najwyżej 10% dziennie). Jedz normalnie.")
    cap = int(round(planner.MAX_DAILY_CUT * base / 10) * 10)
    return (f"Nadwyżka ok. {surplus:.0f} kcal. Następny plan będzie lżejszy o najwyżej {cap} kcal dziennie "
            f"(10%), a resztę odpuszczamy – jednej wpadki nie trzeba odrabiać. Jedz normalnie.")


def delete_out(email: str, entry_id: int) -> None:
    if not store.delete_log(email, entry_id=entry_id):
        raise ValueError("Nie ma takiego wpisu.")


# --- stan dla UI -------------------------------------------------------------

def _recipe_card(c: prefs.Choice) -> dict:
    foods, r = catalog.foods(), c.recipe
    n = catalog.nutrition(c.ingredients)
    per = n.scaled(1000 / n.kcal)
    return {"id": c.id, "name": r.name, "meal": r.meal, "available": c.available, "excluded": c.excluded,
            "swaps": [[foods[a].name, foods[b].name] for a, b in c.swaps], "note": c.note,
            "fridge_days": r.fridge_days, "freezable": r.freezable, "cold": r.microwave_tip is None,
            "ingredients": [foods[f].name for f in c.ingredients],
            "traits": prefs.traits_of(c), "mine": c.id.startswith(catalog.USER_PREFIX),
            "per_1000": {"protein": round(per.protein), "sodium_mg": round(per.sodium_mg),
                         "potassium_mg": round(per.potassium_mg)}}


def _today_summary(plan: dict | None, log: list[dict], today: str, targets: dict | None) -> dict:
    day = next((d for d in plan["days"] if d["date"] == today), None) if plan else None
    target = day["kcal"] if day else (targets or {}).get("base")
    eaten = sum(e["data"]["kcal"] for e in log if e["date"] == today)
    return {"date": today, "target": target, "eaten": eaten,
            "left": (target - eaten) if target else None}


def _leftovers(plan: dict | None, log: list[dict], today: date) -> list[dict]:
    """Świeże pudełka z minionych dni bez wpisu – tylko gdy użytkownik w tym planie zaznacza „ptaszki”."""
    if not plan:
        return []
    dates = set(_plan_dates(plan))
    plan_log = [e for e in log if e["date"] in dates]
    if not any(e["source"] == "box" for e in plan_log):
        return []
    done = {(e["date"], e["meal"]) for e in plan_log}
    start = date.fromisoformat(plan["start"])
    pots = {p["key"]: p for p in plan["pots"]}
    out = []
    for d in plan["days"]:
        dd = date.fromisoformat(d["date"])
        if not (today - timedelta(days=LEFTOVER_DAYS) <= dd < today):
            continue
        for m, b in d["boxes"].items():
            if (d["date"], m) in done or b["source"] != "pot" or b.get("frozen"):
                continue
            r = pots[b["pot"]]
            eat_by = start + timedelta(days=r["fridge_days"] - 1)
            if eat_by < today:
                tip = "termin lodówkowy minął – oceń sam"
            elif r["freezable"]:
                tip = f"zamroź albo zjedz do {eat_by:%d.%m}"
            else:
                tip = f"zjedz do {eat_by:%d.%m}"
            out.append({"date": d["date"], "meal": m, "meal_label": MEAL_LABELS[m], "name": b["name"], "tip": tip})
    return out


def state(email: str, today: date, plan_start: str | None = None) -> dict:
    cfg = catalog.config()
    s = energy_state(email, today)
    plans = load_plans(email)
    plan = next((p for p in plans if p["start"] == plan_start), None) if plan_start else None
    if plan is None:
        plan = plan_for_day(plans, today.isoformat()) or next(
            (p for p in plans if p["start"] > today.isoformat()), None) or (plans[0] if plans else None)
    p = prefs.load(email)
    days_from = min([today - timedelta(days=DEBT_DAYS)] + ([date.fromisoformat(plan["start"])] if plan else []))
    days_to = max([today] + ([date.fromisoformat(plan["days"][-1]["date"])] if plan else []))
    log = store.load_log(email, days_from.isoformat(), days_to.isoformat())
    start = today + timedelta(days=1)
    first = (today - timedelta(weeks=8)).isoformat()
    foods = catalog.foods()
    return {
        "today": today.isoformat(),
        "energy": s,
        "goal_settings": goal_settings(email),
        "goal_modes": list(energy.GOAL_MODES), "reduce_rates": list(energy.REDUCE_RATES),
        "limits": {"sodium_max_mg": cfg.limits.sodium_max_mg, "potassium_min_mg": cfg.limits.potassium_min_mg},
        "meal_labels": MEAL_LABELS, "slot_labels": SLOT_LABELS, "trait_labels": TRAIT_LABELS,
        "prefs": p.model_dump(),
        "recipes": [_recipe_card(c) for c in prefs.choices(p, catalog.recipes_for(email))],
        "foods": [{"id": k, "name": f.name, "category": f.category} for k, f in sorted(foods.items(), key=lambda x: x[1].name)],
        "default_start": start.isoformat(),
        "default_day_types": planner.default_day_types(
            store.load_activities(email, first, today.isoformat()), start, cfg.plan.days,
            cfg.energy.training_kcal, today),
        "default_days": cfg.plan.days,
        "default_main_pots": planner.default_main_pots(len(freezer_stock(email, start))),
        "freezer": freezer_list(email, today),
        "pantry": pantry.listing(email), "pantry_foods": pantry.tracked_foods(),
        "ready_meals": ready_listing(email),
        "ai": claude.enabled(),
        "proposals": proposals.listing(email),
        "lookups": finder.recent(email),
        "last_used": last_used(plans),
        "plans": [{"start": x["start"], "days": len(x["days"])} for x in plans],
        "plan": plan,
        "log": log,
        "debt": debt(email, start),
        "today_summary": _today_summary(plan, log, today.isoformat(), s["targets"] if s else None),
        "leftovers": _leftovers(plan, log, today),
    }
