"""Plan pudełek na 3–4 dni: wybór przepisów, porcje, garnek, lista zakupów, kontrola dnia.

Zasada batch cookingu: każdy posiłek to JEDEN garnek na cały plan, a dni różnią
się udziałem w garnku (pudełko na dzień treningowy jest większe). Nie liczymy
wagi po ugotowaniu z tabel (woda w kaszy, odparowanie) – karta mówi „zważ garnek
bez naczynia, pudełko = waga × udział”, a UI liczy to z jednej liczby.

Wszystko tu to czyste funkcje (bez bazy), wynik jest słownikiem gotowym do JSON.
"""
import math
from datetime import date, timedelta

from . import catalog
from .energy import training_kcal_by_day
from .prefs import Choice
from .schema import MEAL_LABELS

DAY_TYPES = ("base", "training")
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


def candidates(choices: list[Choice], meal: str, days: int, last_used: dict[str, str]) -> list[Choice]:
    """Dostępne przepisy na posiłek: najpierw te, które wytrzymają plan (lodówka albo
    zamrażarka), w kolejności od najdawniej jedzonego."""
    ok = [c for c in choices if c.available and c.recipe.meal == meal]
    fits = lambda c: c.recipe.fridge_days >= days or c.recipe.freezable
    return sorted(ok, key=lambda c: (not fits(c), last_used.get(c.id, ""), c.id))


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


def _buy(g: float, food) -> tuple[str, int]:
    """Tekst na listę zakupów i ile zostanie z opakowania (g)."""
    if food.category in PANTRY:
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


def build_plan(start: date, day_types: list[str], targets: dict[str, int], meals: dict[str, Choice],
               weight_kg: float | None, floor_kcal: int, adjust: list[int] | None = None,
               extra_portions: dict[str, int] | None = None) -> dict:
    """Plan na len(day_types) dni od `start` (dzień gotowania = start).

    targets: {"base": kcal, "training": kcal}; adjust: korekta kcal na dzień
    (np. −150 za nadwyżkę „na mieście”, nigdy poniżej floor_kcal);
    extra_portions: {posiłek: ile porcji dodatkowo do zamrażarki}.
    """
    cfg, foods = catalog.config(), catalog.foods()
    n_days = len(day_types)
    if n_days not in (3, 4) or any(t not in DAY_TYPES for t in day_types):
        raise ValueError("Plan ma 3 albo 4 dni, każdy typu base/training.")
    if set(meals) != set(MEAL_LABELS):
        raise ValueError("Potrzebny przepis na każdy posiłek.")
    adjust = adjust or [0] * n_days
    extra_portions = extra_portions or {}
    warnings: list[str] = []

    per_kcal = {m: catalog.nutrition(c.ingredients).scaled(1 / catalog.nutrition(c.ingredients).kcal)
                for m, c in meals.items()}

    # --- dni: cel kcal -> kcal pudełek -> wartości dnia
    days, box_kcal = [], {m: [] for m in meals}
    for i, t in enumerate(day_types):
        d = start + timedelta(days=i)
        kcal = max(floor_kcal, targets[t] + adjust[i])
        total = catalog.ZERO
        boxes = {}
        for m, c in meals.items():
            k = kcal * cfg.meals[m]
            box_kcal[m].append(k)
            total = total + per_kcal[m].scaled(k)
            boxes[m] = {"kcal": round(k), "frozen": i >= c.recipe.fridge_days}
        day_warn = []
        if total.sodium_mg > cfg.limits.sodium_max_mg:
            day_warn.append(f"Sód {total.sodium_mg:.0f} mg > {cfg.limits.sodium_max_mg:.0f} mg – nie dosalaj, wybierz inny obiad.")
        if total.potassium_mg < cfg.limits.potassium_min_mg:
            day_warn.append(f"Potas {total.potassium_mg:.0f} mg < {cfg.limits.potassium_min_mg:.0f} mg – "
                            f"dorzuć {_hint('potassium', cfg.limits.potassium_min_mg - total.potassium_mg)}.")
        if weight_kg:
            need = weight_kg * cfg.macros.protein_g_per_kg
            if total.protein < 0.9 * need:
                day_warn.append(f"Białko {total.protein:.0f} g < {need:.0f} g – dorzuć {_hint('protein', need - total.protein)}.")
        days.append({"date": d.isoformat(), "type": t, "kcal": round(kcal), "adjust": adjust[i],
                     "boxes": boxes, "totals": _nutr_dict(total), "warnings": day_warn})

    # --- garnki: suma pudełek (+ porcje do zamrażarki), udział każdego pudełka
    recipes, shopping_g = {}, {}
    for m, c in meals.items():
        r = c.recipe
        portions = box_kcal[m]
        extra = max(0, int(extra_portions.get(m, 0)))
        if extra and not r.freezable:
            warnings.append(f"{r.name}: nie nadaje się do mrożenia – pomijam dodatkowe porcje.")
            extra = 0
        avg = sum(portions) / len(portions)
        pot_kcal = sum(portions) + extra * avg
        k = pot_kcal / catalog.nutrition(c.ingredients).kcal
        ingredients = []
        for fid, g in c.ingredients.items():
            grams = _round_g(g * k, cfg.plan.round_g)
            shopping_g[fid] = shopping_g.get(fid, 0) + grams
            f = foods[fid]
            ingredients.append({"id": fid, "name": f.name, "g": grams, "pieces": _pieces(grams, f.piece_g, f.piece_name),
                                "note": f.note})
        for i, day in enumerate(days):
            day["boxes"][m]["share"] = round(100 * portions[i] / pot_kcal, 1)
        if n_days > r.fridge_days and not r.freezable:
            warnings.append(f"{r.name}: wytrzymuje {r.fridge_days} dni, a plan ma {n_days} – wybierz inny przepis.")
        recipes[m] = {
            "id": c.id, "name": r.name, "meal_label": MEAL_LABELS[m], "swaps": [[foods[a].name, foods[b].name] for a, b in c.swaps],
            "note": c.note, "ingredients": ingredients, "steps": list(r.steps), "microwave_tip": r.microwave_tip,
            "freezer_tip": r.freezer_tip, "fridge_days": r.fridge_days, "freezable": r.freezable,
            "pot_kcal": round(pot_kcal), "extra_portions": extra,
            "extra_share": round(100 * avg / pot_kcal, 1) if extra else None,
            "eat_by": (start + timedelta(days=FREEZER_DAYS)).isoformat() if extra else None,
            "per_1000": _nutr_dict(per_kcal[m].scaled(1000)),
        }

    # --- lista zakupów wg działów sklepu
    order = ["Warzywa i owoce", "Mięso i nabiał", "Suche i sypkie", "Przyprawy i tłuszcze"]
    shop = {cat: [] for cat in order}
    for fid, g in shopping_g.items():
        f = foods[fid]
        txt, left = _buy(g, f)
        shop[f.category].append({"id": fid, "name": f.name, "g": g, "buy": txt,
                                 "leftover_g": left if f.package_g and left >= 0.15 * f.package_g else 0,
                                 "note": f.note})
    for items in shop.values():
        items.sort(key=lambda x: x["name"])

    return {
        "start": start.isoformat(), "days": days, "recipes": recipes,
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
