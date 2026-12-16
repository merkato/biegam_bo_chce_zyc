"""Plan pudełek na 3–4 dni: garnki, rozkład dań na dni, zamrażarka, lista zakupów.

Zasady batch cookingu:
- każde danie to JEDEN garnek, a pudełka różnią się udziałem w garnku (pudełko
  na dzień treningowy jest większe); karta mówi „zważ garnek bez naczynia,
  pudełko = waga × udział”, UI liczy to z jednej liczby,
- dwa śniadania na zmianę, 1–3 dania obiadowe (obiady i kolacje to jedna pula),
- z każdego garnka obiadowego połowa porcji idzie od razu do zamrażarki, a kolejne
  plany biorą porcje z zamrażarki – dzięki temu to samo danie nie wraca dzień po dniu,
- porcja z zamrażarki ma stałe kcal (pudełko dnia bazowego), a świeże pudełka
  dnia domykają cel kcal.

Wszystko tu to czyste funkcje (bez bazy), wynik jest słownikiem gotowym do JSON.
"""
import math
from datetime import date, timedelta

from . import catalog
from .energy import training_kcal_by_day
from .prefs import Choice
from .schema import MEAL_LABELS

DAY_TYPES = ("base", "training")
PLAN_VERSION = 2          # plany z wersją 1 (jedno danie na posiłek) pomijamy
FREEZER_DAYS = 90
MAX_DAILY_CUT = 0.10      # nadwyżkę „na mieście” rozkładamy najwyżej po 10% celu dziennie
PANTRY = {"Przyprawy i tłuszcze"}

# Podpowiedzi, gdy dzień nie domyka celu (wartości liczone z foods.yaml w helpers niżej).
HINTS = {
    "potassium": [("banan", 120, "banan"), ("kefir", 250, "szklanka kefiru")],
    "protein": [("twarog_poltlusty", 200, "200 g twarogu"), ("kefir", 400, "kefir 400 g")],
}


# --- dni i przepisy ----------------------------------------------------------

def default_day_types(activities: list[dict], start: date, days: int, threshold: float,
                      today: date, weeks: int = 8) -> list[str]:
    """Typ dnia zgadnięty z typowego tygodnia: trening, jeśli w co najmniej połowie
    z ostatnich `weeks` tygodni ten dzień tygodnia był treningowy."""
    workouts = training_kcal_by_day(activities)
    first = today - timedelta(weeks=weeks)
    hits = [0] * 7
    for d, kcal in workouts.items():
        if kcal >= threshold and first.isoformat() <= d < today.isoformat():
            hits[date.fromisoformat(d).weekday()] += 1
    return ["training" if hits[(start + timedelta(days=i)).weekday()] * 2 >= weeks else "base"
            for i in range(days)]


def _fits(c: Choice, days: int) -> bool:
    return c.recipe.fridge_days >= days or c.recipe.freezable


STOCK_BONUS_DAYS = 7      # przepis zużywający zapasy z szafki „udaje”, że jedliśmy go do 7 dni wcześniej


def stock_coverage(c: Choice, stock: dict[str, float] | None) -> float:
    """Jaką część (wagowo) śledzonych składników przepisu masz w szafce, 0–1.
    Bez przypraw i tłuszczów – są w każdym przepisie i nie mówią nic o zużywaniu zapasów."""
    if not stock:
        return 0.0
    fs = catalog.foods()
    items = [(f, g) for f, g in c.ingredients.items() if catalog.tracked(f) and fs[f].category not in PANTRY]
    total = sum(g for _, g in items)
    return sum(min(stock.get(f, 0), g) for f, g in items) / total if total else 0.0


def rotation_key(c: Choice, last_used: dict[str, str], stock: dict[str, float] | None = None) -> tuple:
    """Kolejność wyboru: najpierw nigdy niejedzone, potem najdawniej jedzone; zapasy z szafki
    przesuwają przepis o najwyżej STOCK_BONUS_DAYS dni do przodu (preferencja, nie przymus)."""
    d = last_used.get(c.id)
    day = date.fromisoformat(d).toordinal() - STOCK_BONUS_DAYS * stock_coverage(c, stock) if d else float("-inf")
    return day, -stock_coverage(c, stock), c.id


def pick_breakfasts(choices: list[Choice], days: int, last_used: dict[str, str],
                    stock: dict[str, float] | None = None) -> list[Choice]:
    """Dwa śniadania na zmianę (najdawniej jedzone); jedno, jeśli tylko jedno jest dostępne.
    Co najmniej jedno musi wytrzymać do ostatniego dnia planu."""
    ok = [c for c in choices if c.available and c.recipe.meal == "breakfast"]
    ok.sort(key=lambda c: rotation_key(c, last_used, stock))
    return ensure_lasting_breakfast(ok[:2], 0, ok, days)


def ensure_lasting_breakfast(bf: list[Choice], keep: int, ordered: list[Choice], days: int) -> list[Choice]:
    """Jeśli żadne z bf nie wytrzyma `days` dni, podmienia ostatnie (poza pierwszymi `keep`,
    wybranymi ręcznie) na pierwsze pasujące z `ordered`. Bez pasującego zwraca bf bez zmian."""
    if not bf or any(_fits(c, days) for c in bf) or len(bf) <= keep:
        return bf
    alt = [c for c in ordered if _fits(c, days) and c.id not in {x.id for x in bf[:-1]}][:1]
    return bf[:-1] + alt if alt else bf


def pick_mains(choices: list[Choice], k: int, days: int, last_used: dict[str, str],
               exclude: set[str] = frozenset(), stock: dict[str, float] | None = None) -> list[Choice]:
    """k dań obiadowych (obiady i kolacje to jedna pula): najdawniej jedzone, bez tych,
    które i tak są w tym planie z zamrażarki; przy k ≥ 2 co najmniej jedno z każdego rodzaju."""
    ok = [c for c in choices if c.available and c.recipe.meal != "breakfast" and c.id not in exclude]
    ok.sort(key=lambda c: (not _fits(c, days), *rotation_key(c, last_used, stock)))
    out = []
    for c in ok:
        if len(out) >= k:
            break
        kinds = {x.recipe.meal for x in out}
        rest = k - len(out)
        if rest == 1 and len(kinds) == 1 and c.recipe.meal in kinds and any(
                x.recipe.meal not in kinds for x in ok if x not in out):
            continue                      # ostatnie miejsce: weź inny rodzaj, jeśli jest
        out.append(c)
    return out


def default_main_pots(stock: int) -> int:
    """Pusta zamrażarka -> 3 dania (rozruch), potem 2."""
    return 3 if stock < 2 else 2


def default_freeze(stock: int, days: int) -> str:
    """Połowa garnka do zamrażarki, dopóki zapas jest mniejszy niż porcje na cały plan."""
    return "half" if stock < 2 * days else "none"


def choose_freezer(stock: list[dict], days: int, pots: int, exclude: set[str]) -> list[dict]:
    """Porcje z zamrażarki do planu: tyle, żeby każdy garnek miał ≥ 2 świeże porcje;
    najpierw najstarsze i różne dania."""
    want = max(0, 2 * days - 2 * pots)
    pool = sorted((x for x in stock if x["recipe_id"] not in exclude), key=lambda x: (x["eat_by"], x["id"]))
    out, seen = [], set()
    for distinct in (True, False):
        for x in pool:
            if len(out) >= want:
                return out
            if x in out or (distinct and x["recipe_id"] in seen):
                continue
            out.append(x)
            seen.add(x["recipe_id"])
    return out


# --- rozkład dań na dni --------------------------------------------------------

SLOT_ORDER = ("breakfast", "lunch", "dinner")


def schedule(n_days: int, items: list[dict]) -> list[dict[str, str]]:
    """Przydział źródeł (garnki, porcje z zamrażarki) do slotów dni.

    items: {key, recipe_id, meal (rodzaj przepisu), main (bool), count, max_day (None = bez
    limitu), fresh (garnek gotowany teraz)}. Twarde: to samo danie nie dwa razy w dniu,
    garnek bez mrożenia nie po terminie lodówkowym. Kary: to samo danie dzień po dniu,
    obiad w slocie kolacji (i odwrotnie), świeże pudełko mrożone od razu, świeże później
    niż porcje z zamrażarki. Zwraca [{slot: key}] na każdy dzień.
    """
    slots = [(d, m) for d in range(n_days) for m in SLOT_ORDER]
    by_key = {it["key"]: it for it in items}
    left = {it["key"]: it["count"] for it in items}
    if sum(left.values()) != len(slots):
        raise ValueError("Liczba porcji nie zgadza się z liczbą posiłków w planie.")
    best = {"cost": math.inf, "plan": None}
    cur: list[str] = []

    def cost_of(i: int, key: str) -> float | None:
        d, m = slots[i]
        it = by_key[key]
        if (m == "breakfast") == it["main"]:
            return None
        today = [cur[j] for j in range(len(cur)) if slots[j][0] == d]
        if any(by_key[k]["recipe_id"] == it["recipe_id"] for k in today):
            return None
        c = 0.0
        if it["fresh"] and it["max_day"] is not None and d > it["max_day"]:
            if not it.get("freezable"):
                return None
            c += 3                                       # trzeba zamrozić od razu po ugotowaniu
        same = lambda dd: any(by_key[cur[j]]["recipe_id"] == it["recipe_id"]
                              for j in range(len(cur)) if slots[j][0] == dd)
        if same(d - 1):
            c += 10 + (30 if same(d - 2) else 0)        # trzeci dzień z rzędu – prawie zakazane
        if it["main"] and it["meal"] != m:
            c += 1
        c += 0.2 * d if it["fresh"] else 0.2 * (n_days - 1 - d)
        return c

    def dfs(i: int, acc: float):
        if acc >= best["cost"]:
            return
        if i == len(slots):
            best["cost"], best["plan"] = acc, list(cur)
            return
        tried = set()
        for key in left:
            if not left[key]:
                continue
            sig = (by_key[key]["recipe_id"], by_key[key]["fresh"], by_key[key]["max_day"])
            if sig in tried and not by_key[key]["fresh"]:
                continue                                 # identyczne porcje z zamrażarki – jedna gałąź
            c = cost_of(i, key)
            if c is None:
                continue
            tried.add(sig)
            left[key] -= 1
            cur.append(key)
            dfs(i + 1, acc + c)
            cur.pop()
            left[key] += 1

    dfs(0, 0.0)
    if best["plan"] is None:
        raise ValueError("Nie da się rozłożyć dań bez powtórek w jednym dniu – dodaj danie albo skróć plan.")
    out = [{} for _ in range(n_days)]
    for (d, m), key in zip(slots, best["plan"]):
        out[d][m] = key
    return out


# --- liczenie ----------------------------------------------------------------

def _round_g(g: float, step: int) -> int:
    return max(1, round(g)) if g < 20 else int(round(g / step) * step)


def _pieces(g: float, piece_g: float | None, piece_name: str | None) -> str | None:
    if not piece_g or not piece_name or piece_name == "puszka":
        return None
    n = round(g / piece_g * 2) / 2
    if n < 0.5:
        return None
    whole, half = int(n), n - int(n) >= 0.5
    txt = (str(whole) if whole else "") + ("½" if half else "")
    return f"≈ {txt} {_plural(piece_name, 2 if half else whole)}"     # 1½ cytryny, 2½ łodygi


def _buy(g: float, food, known: bool = False) -> tuple[str, int]:
    """Tekst na listę zakupów i ile zostanie z opakowania (g). known: stan szafki jest znany."""
    if food.category in PANTRY and not known:
        return f"sprawdź w szafce ({g:g} g)", 0
    if food.package_g:
        n = max(1, math.ceil(g / food.package_g - 0.05))     # 5% luzu: 410 g z 400 g = 1 opakowanie
        unit = food.piece_name if food.piece_name in ("puszka", "pęczek") else f"{food.package_g:g} g"
        txt = f"{n} × {unit}" if unit.endswith(" g") else f"{n} {_plural(unit, n)}"
        left = int(round(n * food.package_g - g))
        return txt, max(0, left)
    if food.piece_g:
        n = max(1, math.ceil(g / food.piece_g - 0.15))
        return f"{n} {_plural(food.piece_name, n)}", 0
    return f"{_round_g(g, 10)} g", 0


def _est(ingredients) -> list[str]:
    """Produkty z ceną szacunkową, bez przypraw i tłuszczów z szafki (w koszcie znaczą grosze)."""
    fs = catalog.foods()
    return catalog.estimated_prices(f for f in ingredients if fs[f].category not in PANTRY)


def _loose(name: str) -> bool:
    n = name.lower()
    return "na wagę" in n or " luz" in n


def receipt_line(fid: str, edible_g: float) -> dict:
    """Szacunek paragonu dla jednej pozycji listy zakupów wg ceny odniesienia.

    Kupujesz więcej niż część jadalna (waste_pct). Na wagę płacisz za masę, a pakowane
    – za całe opakowania (5% luzu jak na liście zakupów). Cena szacunkowa to cena za
    podaną masę, a nie konkretne opakowanie, więc też liczymy ją za masę."""
    p = catalog.prices()[fid]
    o = p.offers[0]
    buy_g = edible_g / (1 - p.waste_pct / 100)
    if _loose(o.name) or o.source == "szacunek":
        n, price = None, o.price * buy_g / o.grams
    else:
        n = max(1, math.ceil(buy_g / o.grams - 0.05))
        price = n * o.price
    return {"id": fid, "store": o.store, "offer": o.name, "packages": n, "price": round(price, 2),
            "estimated": o.source == "szacunek", "promo": o.promo}


def _plural(unit: str, n: int) -> str:
    forms = {"puszka": ("puszka", "puszki", "puszek"), "pęczek": ("pęczek", "pęczki", "pęczków"),
             "ząbek": ("ząbek", "ząbki", "ząbków"), "łodyga": ("łodyga", "łodygi", "łodyg"),
             "cytryna": ("cytryna", "cytryny", "cytryn")}
    if unit not in forms:
        return unit
    one, few, many = forms[unit]
    if n == 1:
        return one
    return few if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else many


def _nutr_dict(n: catalog.Nutrition) -> dict:
    return {"kcal": round(n.kcal), "protein": round(n.protein), "fat": round(n.fat), "carbs": round(n.carbs),
            "sodium_mg": round(n.sodium_mg), "potassium_mg": round(n.potassium_mg)}


def _hint(kind: str, missing: float) -> str:
    foods, attr = catalog.foods(), ("potassium_mg" if kind == "potassium" else "protein")
    parts = [f"{label} (+{getattr(foods[fid], attr) * g / 100:.0f} {'mg' if kind == 'potassium' else 'g'})"
             for fid, g, label in HINTS[kind]]
    return " albo ".join(parts)


def _split(n: int, k: int) -> list[int]:
    return [n // k + (1 if i < n % k else 0) for i in range(k)]


def build_plan(start: date, day_types: list[str], targets: dict[str, int], breakfasts: list[Choice],
               mains: list[Choice], weight_kg: float | None, floor_kcal: int, freezer: list[dict] | None = None,
               adjust: list[int] | None = None, freeze: str = "half", pantry: dict[str, float] | None = None) -> dict:
    """Plan na len(day_types) dni od `start` (dzień gotowania = start).

    breakfasts: 1–2 garnki śniadaniowe (na zmianę); mains: 1–3 garnki obiadowe (obiady
    i kolacje); freezer: porcje z zamrażarki wzięte do planu ({id, recipe_id, name, meal,
    kcal, per_kcal, eat_by}); freeze: "half" – z każdego garnka obiadowego tyle samo
    porcji do zamrażarki, ile jemy teraz, "none" – nic.
    targets: {"base": kcal, "training": kcal}; adjust: korekta kcal na dzień (nigdy
    poniżej floor_kcal).
    """
    cfg, foods = catalog.config(), catalog.foods()
    n = len(day_types)
    freezer = list(freezer or [])
    if n not in (3, 4) or any(t not in DAY_TYPES for t in day_types):
        raise ValueError("Plan ma 3 albo 4 dni, każdy typu base/training.")
    if not 1 <= len(breakfasts) <= 2 or not 1 <= len(mains) <= 3:
        raise ValueError("Potrzebne 1–2 śniadania i 1–3 dania obiadowe.")
    if freeze not in ("half", "none"):
        raise ValueError("Zamrażanie: half albo none.")
    if len({c.id for c in mains}) != len(mains) or len({c.id for c in breakfasts}) != len(breakfasts):
        raise ValueError("Każde danie tylko raz.")
    fresh_main = 2 * n - len(freezer)
    if fresh_main < len(mains):
        raise ValueError("Za dużo porcji z zamrażarki na tyle dań.")
    adjust = adjust or [0] * n
    warnings: list[str] = []

    # --- źródła porcji
    items, pots = [], {}
    for i, (c, cnt) in enumerate(zip(breakfasts, _split(n, len(breakfasts)))):
        pots[f"b{i + 1}"] = c
        items.append({"key": f"b{i + 1}", "recipe_id": c.id, "meal": "breakfast", "main": False, "count": cnt,
                      "max_day": c.recipe.fridge_days - 1, "freezable": c.recipe.freezable, "fresh": True})
    for i, (c, cnt) in enumerate(zip(mains, _split(fresh_main, len(mains)))):
        pots[f"m{i + 1}"] = c
        items.append({"key": f"m{i + 1}", "recipe_id": c.id, "meal": c.recipe.meal, "main": True, "count": cnt,
                      "max_day": c.recipe.fridge_days - 1, "freezable": c.recipe.freezable, "fresh": True})
    for x in freezer:
        items.append({"key": f"f{x['id']}", "recipe_id": x["recipe_id"], "meal": x["meal"], "main": True,
                      "count": 1, "max_day": None, "fresh": False})
    plan_slots = schedule(n, items)
    frz = {f"f{x['id']}": x for x in freezer}

    per_kcal = {k: catalog.nutrition(c.ingredients).scaled(1 / catalog.nutrition(c.ingredients).kcal)
                for k, c in pots.items()}
    for k, x in frz.items():
        per_kcal[k] = catalog.Nutrition(**x["per_kcal"])
    cost_per_kcal = {k: catalog.cost(c.ingredients) / catalog.nutrition(c.ingredients).kcal for k, c in pots.items()}
    pot_est = {k: _est(c.ingredients) for k, c in pots.items()}

    # --- dni: porcje z zamrażarki mają stałe kcal, świeże pudełka domykają cel dnia
    days, pot_boxes = [], {k: [] for k in pots}
    for i, t in enumerate(day_types):
        kcal = max(floor_kcal, targets[t] + adjust[i])
        frozen_kcal = sum(frz[k]["kcal"] for k in plan_slots[i].values() if k in frz)
        fresh = [m for m, k in plan_slots[i].items() if k in pots]
        w = sum(cfg.meals[m] for m in fresh)
        rest = max(kcal - frozen_kcal, 0.5 * kcal * w)
        boxes, total, day_cost, no_cost = {}, catalog.ZERO, 0.0, 0
        for m in SLOT_ORDER:
            key = plan_slots[i][m]
            if key in frz:
                x = frz[key]
                k = x["kcal"]
                boxes[m] = {"kcal": round(k), "source": "freezer", "freezer_id": x["id"], "recipe_id": x["recipe_id"],
                            "name": x["name"], "frozen_on": x.get("frozen_on"), "cost": x.get("cost"),
                            "cost_est": x.get("cost_est", []), "ready": x.get("ready", False), "heat": x.get("heat")}
            else:
                c = pots[key]
                k = rest * cfg.meals[m] / w
                pot_boxes[key].append(k)
                boxes[m] = {"kcal": round(k), "source": "pot", "pot": key, "recipe_id": c.id, "name": c.recipe.name,
                            "frozen": i > c.recipe.fridge_days - 1, "cost": round(cost_per_kcal[key] * k, 2),
                            "cost_est": pot_est[key]}
            total = total + per_kcal[key].scaled(k)
            if boxes[m]["cost"] is None:
                no_cost += 1                          # porcja zamrożona przed wprowadzeniem cen
            else:
                day_cost += boxes[m]["cost"]
        day_warn = []
        if total.sodium_mg > cfg.limits.sodium_max_mg:
            day_warn.append(f"Sód {total.sodium_mg:.0f} mg > {cfg.limits.sodium_max_mg:.0f} mg – nie dosalaj.")
        if total.potassium_mg < cfg.limits.potassium_min_mg:
            day_warn.append(f"Potas {total.potassium_mg:.0f} mg < {cfg.limits.potassium_min_mg:.0f} mg – "
                            f"dorzuć {_hint('potassium', cfg.limits.potassium_min_mg - total.potassium_mg)}.")
        if weight_kg:
            need = weight_kg * cfg.macros.protein_g_per_kg
            if total.protein < 0.9 * need:
                day_warn.append(f"Białko {total.protein:.0f} g < {need:.0f} g – dorzuć {_hint('protein', need - total.protein)}.")
        days.append({"date": (start + timedelta(days=i)).isoformat(), "type": t, "kcal": round(kcal),
                     "adjust": adjust[i], "boxes": boxes, "totals": _nutr_dict(total), "warnings": day_warn,
                     "cost": round(day_cost, 2), "cost_missing": no_cost})

    # --- garnki: świeże pudełka + porcje do zamrażarki (standardowa porcja dnia bazowego)
    out_pots, shopping_g, to_freeze = [], {}, []
    eat_by = (start + timedelta(days=FREEZER_DAYS)).isoformat()
    for key, c in pots.items():
        r = c.recipe
        boxes = pot_boxes[key]
        n_freeze = 0
        if key.startswith("m") and freeze == "half":
            if r.freezable:
                n_freeze = len(boxes)
            else:
                warnings.append(f"{r.name}: nie nadaje się do mrożenia – gotuję tylko na ten plan.")
        portion = round(targets["base"] * cfg.meals[r.meal])
        pot_kcal = sum(boxes) + n_freeze * portion
        k = pot_kcal / catalog.nutrition(c.ingredients).kcal
        ingredients, used = [], {}
        for fid, g in c.ingredients.items():
            grams = _round_g(g * k, cfg.plan.round_g)
            used[fid] = grams
            shopping_g[fid] = shopping_g.get(fid, 0) + grams
            f = foods[fid]
            ingredients.append({"id": fid, "name": f.name, "g": grams, "pieces": _pieces(grams, f.piece_g, f.piece_name),
                                "note": f.note})
        for d in days:
            for b in d["boxes"].values():
                if b.get("pot") == key:
                    b["share"] = round(100 * b["kcal"] / pot_kcal, 1)
        pk = per_kcal[key]
        pot_cost = catalog.cost(used)
        est = _est(used)
        for _ in range(n_freeze):
            to_freeze.append({"recipe_id": c.id, "name": r.name, "meal": r.meal, "kcal": portion,
                              "per_kcal": {f: getattr(pk, f) for f in catalog.NUTRIENTS}, "eat_by": eat_by,
                              "cost": round(pot_cost * portion / pot_kcal, 2), "cost_est": est})
        out_pots.append({
            "key": key, "id": c.id, "name": r.name, "kind": "breakfast" if key.startswith("b") else "main",
            "meal_label": MEAL_LABELS[r.meal], "swaps": [[foods[a].name, foods[b].name] for a, b in c.swaps],
            "note": c.note, "ingredients": ingredients, "steps": list(r.steps), "microwave_tip": r.microwave_tip,
            "freezer_tip": r.freezer_tip, "fridge_days": r.fridge_days, "freezable": r.freezable,
            "pot_kcal": round(pot_kcal), "boxes": len(boxes), "freeze_n": n_freeze, "freeze_kcal": portion if n_freeze else None,
            "freeze_share": round(100 * portion / pot_kcal, 1) if n_freeze else None, "eat_by": eat_by if n_freeze else None,
            "per_1000": _nutr_dict(pk.scaled(1000)), "cost": round(pot_cost, 2), "cost_est": est,
        })

    # --- lista zakupów wg działów sklepu
    order = ["Warzywa i owoce", "Mięso i nabiał", "Suche i sypkie", "Przyprawy i tłuszcze"]
    shop = {cat: [] for cat in order}
    pantry = pantry or {}
    for fid, g in shopping_g.items():
        f = foods[fid]
        have = pantry.get(fid) if catalog.tracked(fid) else None     # None = stan nieznany
        need = g if have is None else (_round_g(g - have, 5) if g - have >= 1 else 0)
        if need <= 0:
            txt, left, receipt = f"masz w szafce ({_round_g(have, 5):g} g)", 0, None
        else:
            txt, left = _buy(need, f, known=have is not None)
            receipt = None if f.category in PANTRY and have is None else receipt_line(fid, need)
        shop[f.category].append({"id": fid, "name": f.name, "g": g, "buy": txt,
                                 "have": None if have is None else _round_g(min(have, g), 5), "need": need,
                                 "leftover_g": left if f.package_g and left >= 0.15 * f.package_g else 0,
                                 "note": f.note, "receipt": receipt})
    for items_ in shop.values():
        items_.sort(key=lambda x: x["name"])

    lines = [it["receipt"] for its in shop.values() for it in its if it["receipt"]]
    cost = {"cooked": round(sum(p["cost"] for p in out_pots), 2),
            "receipt": round(sum(x["price"] for x in lines), 2),
            "estimated": catalog.estimated_prices(shopping_g),
            "receipt_estimated": sorted({foods[x["id"]].name for x in lines if x["estimated"]})}
    return {
        "v": PLAN_VERSION, "start": start.isoformat(), "days": days, "pots": out_pots, "cost": cost,
        "freezer_used": [x["id"] for x in freezer], "to_freeze": to_freeze,
        "shopping": [{"category": c, "items": shop[c]} for c in order if shop[c]],
        "warnings": warnings, "weight_kg": weight_kg,
    }


# --- „na mieście” --------------------------------------------------------------

def spread_surplus(surplus: float, base_target: int) -> dict | None:
    """Ile dni i o ile lżej, żeby rozłożyć nadwyżkę (najwyżej −10% celu dziennie)."""
    if surplus <= 0:
        return None
    per_day_max = max(50, MAX_DAILY_CUT * base_target)
    n = math.ceil(surplus / per_day_max)
    return {"days": n, "per_day": int(round(surplus / n / 10) * 10)}


def debt_adjustments(debt_kcal: float, day_types: list[str], targets: dict[str, int]) -> list[int]:
    """Rozkłada dług kcal na kolejne dni planu (po najwyżej 10% celu dnia)."""
    out, left = [], max(0.0, debt_kcal)
    for t in day_types:
        cut = int(round(min(left, MAX_DAILY_CUT * targets[t]) / 10) * 10)
        out.append(-cut)
        left -= cut
    return out
