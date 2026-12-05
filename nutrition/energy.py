"""Zapotrzebowanie energetyczne z danych Garmina: dzień bazowy vs treningowy, waga, cel.

Wszystko tu to czyste funkcje na wierszach z bazy (store.load_daily /
store.load_activities), bez zapytań do Garmina – łatwe do testowania.

- Dzień treningowy: zapisane aktywności (dowolnego typu – liczy się energia,
  więc także rower szosowy i siłownia) dały razem >= TRAINING_KCAL. Nie
  `activeKilocalories` z Garmina, bo te liczą też kroki – dzień z 12 tys.
  kroków w pracy nie jest treningiem, a godzinny marsz (~250 kcal) też nie.
- Wydatek dnia = aktywny + BMR. Dziś pomijamy (dzień niezakończony), dni bez
  kalorii aktywnych też (zegarek nienoszony – Garmin wpisuje wtedy samo BMR).
- Mediana zamiast średniej: jedno długie wybieganie w górach nie zawyża wyniku.
"""
from datetime import date, timedelta
from statistics import median

WINDOW_DAYS = 28          # z ilu dni liczymy medianę wydatku
TRAINING_KCAL = 300       # próg kcal z treningów, od którego dzień jest treningowy
MIN_DAYS = 3              # mniej dni danego typu -> szacunek z drugiego typu
WEIGHT_RECENT_DAYS = 7    # waga = mediana ważeń z tylu ostatnich dni
GOAL_MARGIN_KG = 1.0      # powyżej celu o więcej -> redukcja (tryb „wg Garmin Connect”)
REDUCE_RATES = (0.10, 0.15)
GOAL_MODES = ("maintain", "reduce", "garmin")


def _round10(x: float) -> int:
    return int(round(x / 10) * 10)


def training_kcal_by_day(activities: list[dict]) -> dict[str, float]:
    """{data: suma kcal z zapisanych aktywności} dla dni z co najmniej jedną aktywnością."""
    out: dict[str, float] = {}
    for a in activities:
        day, kcal = str(a.get("startTimeLocal") or "")[:10], a.get("calories")
        if len(day) == 10 and isinstance(kcal, (int, float)) and kcal > 0:
            out[day] = out.get(day, 0.0) + kcal
    return out


def energy_profile(daily_rows: list[dict], activities: list[dict], today: date,
                   window: int = WINDOW_DAYS, threshold: float = TRAINING_KCAL,
                   correction: float = 1.0) -> dict | None:
    """Mediana wydatku dla dnia bazowego i treningowego z ostatnich `window` dni.

    Zwraca None, gdy w oknie nie ma żadnego dnia z danymi o kaloriach.
    `correction` mnoży wynik (zegarki często zawyżają wydatek).
    """
    first, last = (today - timedelta(days=window)).isoformat(), (today - timedelta(days=1)).isoformat()
    workouts = training_kcal_by_day(activities)
    base, training, workout_kcal, bmr, skipped = [], [], [], [], 0
    for r in daily_rows:
        d = r.get("date")
        if not d or not first <= d <= last:
            continue
        active, rest = r.get("kcal_active"), r.get("kcal_bmr")
        if not active or rest is None:
            skipped += 1
            continue
        bmr.append(rest)
        if workouts.get(d, 0) >= threshold:
            training.append(active + rest)
            workout_kcal.append(workouts[d])
        else:
            base.append(active + rest)
    if not base and not training:
        return None

    base_kcal = median(base) if len(base) >= MIN_DAYS else None
    train_kcal = median(training) if len(training) >= MIN_DAYS else None
    base_est = train_est = False
    if base_kcal is None and train_kcal is not None:
        base_kcal, base_est = train_kcal - median(workout_kcal), True
    elif base_kcal is None:
        base_kcal, base_est = median(base + training), True
    if train_kcal is None:
        train_est = True
        train_kcal = base_kcal + median(workout_kcal) if workout_kcal else None

    return {
        "window_days": window,
        "threshold_kcal": threshold,
        "correction": correction,
        "base": {"kcal": _round10(base_kcal * correction), "days": len(base), "estimated": base_est},
        "training": {
            "kcal": _round10(train_kcal * correction) if train_kcal is not None else None,
            "days": len(training),
            "estimated": train_est,
        },
        "bmr_kcal": _round10(median(bmr)),
        "skipped_days": skipped,
    }


def current_weight(daily_rows: list[dict], today: date) -> float | None:
    """Mediana ważeń z ostatnich 7 dni, a bez nich ostatnie ważenie z okna (28 dni)."""
    w = sorted((r["date"], r["weight"]) for r in daily_rows if r.get("date") and r.get("weight"))
    recent = [kg for d, kg in w if d >= (today - timedelta(days=WEIGHT_RECENT_DAYS)).isoformat()]
    if recent:
        return round(median(recent), 1)
    older = [kg for d, kg in w if d >= (today - timedelta(days=WINDOW_DAYS)).isoformat()]
    return round(older[-1], 1) if older else None


def resolve_goal(mode: str, rate: float, weight: float | None, goal_weight: float | None) -> dict:
    """Tryb celu -> mnożnik wydatku.

    mode: "maintain" (utrzymanie), "reduce" (redukcja o `rate`), "garmin" (redukcja,
    dopóki waga jest wyższa od wagi docelowej z Garmin Connect o > GOAL_MARGIN_KG).
    """
    if mode not in GOAL_MODES:
        raise ValueError(f"Nieznany cel: {mode}")
    if rate not in REDUCE_RATES:
        raise ValueError(f"Tempo redukcji musi być jednym z {REDUCE_RATES}")
    out = {"mode": mode, "rate": rate, "weight": weight, "goal_weight": goal_weight,
           "garmin_available": goal_weight is not None}
    if mode == "maintain":
        return {**out, "reduce": False, "factor": 1.0, "reason": "Utrzymanie wagi."}
    if mode == "reduce":
        return {**out, "reduce": True, "factor": 1 - rate, "reason": f"Redukcja: −{rate:.0%} wydatku."}
    if goal_weight is None:
        return {**out, "reduce": False, "factor": 1.0,
                "reason": "Garmin Connect nie zwrócił wagi docelowej – liczę utrzymanie."}
    if weight is None:
        return {**out, "reduce": False, "factor": 1.0,
                "reason": "Brak ważenia z ostatnich 4 tygodni – liczę utrzymanie."}
    if weight > goal_weight + GOAL_MARGIN_KG:
        return {**out, "reduce": True, "factor": 1 - rate,
                "reason": f"Waga {weight:.1f} kg, cel {goal_weight:.1f} kg – redukcja −{rate:.0%}."}
    return {**out, "reduce": False, "factor": 1.0,
            "reason": f"Waga {weight:.1f} kg, cel {goal_weight:.1f} kg osiągnięty – utrzymanie."}


def daily_targets(profile: dict, goal: dict) -> dict:
    """Docelowe kcal na dzień bazowy i treningowy. Nigdy poniżej BMR."""
    floor = profile["bmr_kcal"]
    base = max(floor, _round10(profile["base"]["kcal"] * goal["factor"]))
    t = profile["training"]["kcal"]
    training = max(floor, _round10(t * goal["factor"])) if t is not None else base
    return {"base": base, "training": training}


def summary(daily_rows: list[dict], activities: list[dict], goal_weight: float | None, today: date,
            mode: str = "garmin", rate: float = REDUCE_RATES[0], correction: float = 1.0,
            window: int = WINDOW_DAYS, threshold: float = TRAINING_KCAL) -> dict | None:
    """Wszystko naraz: wydatek, waga, cel i docelowe kcal (None, gdy brak danych o kaloriach)."""
    prof = energy_profile(daily_rows, activities, today, window=window, threshold=threshold, correction=correction)
    if prof is None:
        return None
    goal = resolve_goal(mode, rate, current_weight(daily_rows, today), goal_weight)
    return {"expenditure": prof, "goal": goal, "targets": daily_targets(prof, goal)}
