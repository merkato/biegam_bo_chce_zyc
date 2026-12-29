"""Forma liczona wyłącznie z bazy – wspólna dla dashboardu i planu treningowego.

`compute` składa dane z bazy i woła `analysis.analyze`; gdy w zakresie nie ma
żadnego treningu (np. dłuższa przerwa), zwraca sam obraz zdrowia zamiast błędu.
`fitness_state` to ten sam wynik zawsze „na dziś”, bez zapytań do Garmina.
"""
from datetime import date, timedelta
from typing import Callable

import analysis
import metrics
import store

HRV_LEAD_DAYS = 45      # HRV/RHR sprzed zakresu – na rozbieg średnich kroczących
DAILY_MAX_DAYS = 365    # dłużej wstecz nie pobieramy danych dziennych
LOAD_WARMUP_DAYS = 84   # 2 x 42 dni: rozruch CTL, żeby wykres nie startował od zera
STATE_DAYS = 90         # okno formy „na dziś” (jak domyślny zakres dashboardu)


def daily_from(start: date, end: date) -> date:
    return max(start - timedelta(days=HRV_LEAD_DAYS), end - timedelta(days=DAILY_MAX_DAYS))


def warmup_from(start: date) -> date:
    return start - timedelta(days=LOAD_WARMUP_DAYS)


def derived_from_db(email: str, ids: list[int], max_new: int | None = None) -> list[dict | None]:
    """Wyniki z biegów (bloki, dryf, MMP) z bazy; brakujące liczone raz z zapisanych szczegółów.

    None = szczegóły jeszcze nie pobrane. `max_new` ignorujemy: dotyczy tylko pobierania.
    """
    have = store.load_derived(email, ids)
    out = []
    for i in ids:
        d = have.get(i)
        if d is None or d.get("v") != metrics.DERIVED_VERSION:
            raw = store.load_details(email, i)
            if raw is None:
                out.append(None)
                continue
            d = metrics.derive_run(raw)
            store.save_derived(email, i, d)
        out.append(d)
    return out


def compute(email: str, start: date, end: date, limits: dict, waist_cm: float | None = None,
            get_derived: Callable[..., list[dict | None]] | None = None) -> dict:
    """Wynik analizy zakresu z bazy. `limits`: hr_cap, hr_rest, hr_max (None = brak / auto)."""
    # HR max z całej historii biegów w bazie (rok) – im więcej biegów, tym pewniej
    year_ago = (end - timedelta(days=365)).isoformat()
    max_hr_history = [a.get("maxHR") for a in store.load_activities(email, year_ago, end.isoformat())
                      if (a.get("activityType") or {}).get("typeKey") in analysis.RUN_TYPES]
    daily_start = daily_from(start, end)
    common = dict(
        daily_rows=store.load_daily(email, daily_start.isoformat(), end.isoformat()),
        profile=store.get_meta(email, "profile", {}) or {},
        start=start, end=end, daily_start=daily_start,
        user_hr_rest=limits.get("hr_rest"), user_hr_max=limits.get("hr_max"),
        waist_cm=waist_cm, max_hr_history=max_hr_history,
    )
    try:
        return analysis.analyze(
            activities=store.load_activities(email, warmup_from(start).isoformat(), end.isoformat()),
            hr_cap=limits.get("hr_cap"),
            get_derived=get_derived or (lambda ids, max_new=None: derived_from_db(email, ids)),
            **common)
    except analysis.NoData as e:
        return analysis.no_training(str(e), **common)


def load_ratio(acts: list[dict], today: date) -> float | None:
    """`metrics.load_ratio` z obciążeń Garmina. Przed dzisiejszym biegiem liczymy do wczoraj, żeby
    niedokończony dzień nie zaniżał wyniku. None także wtedy, gdy któryś trening nie ma obciążenia."""
    loads, end = {}, today - timedelta(days=1)
    for a in acts:
        d, kind = date.fromisoformat(str(a["startTimeLocal"])[:10]), (a.get("activityType") or {}).get("typeKey")
        if not 0 <= (today - d).days <= 28:
            continue
        load = a.get("activityTrainingLoad")
        if load is None and kind in analysis.LOAD_TYPES and (a.get("duration") or 0) >= 600:
            return None
        loads[d] = loads.get(d, 0.0) + (load or 0.0)
        if d == today and kind in analysis.RUN_TYPES:
            end = today
    return metrics.load_ratio(loads, end)


def fitness_state(email: str, today: date, limits: dict) -> dict:
    """Forma i sygnały na dziś. `last` = daty ostatnich prawdziwych pomiarów: serie HRV
    są wypełniane w przód, więc same nie pokazują, że dane są stare."""
    start = today - timedelta(days=STATE_DAYS)
    r = compute(email, start, today, limits)
    rows = store.load_daily(email, start.isoformat(), today.isoformat())
    acts = store.load_activities(email, start.isoformat(), today.isoformat())
    last = lambda col: max((x["date"] for x in rows if x.get(col) is not None), default=None)
    i = r["dates"].index(today.isoformat())
    return {
        "today": today.isoformat(),
        "no_training": r["no_training"],
        "kpi": r["kpi"],
        "load_ratio": load_ratio(acts, today),
        "hr_rest": r["debug"]["hr_rest"], "hr_max": r["debug"]["hr_max"],
        "hrv": {k: r[k][i] for k in ("hrv_7d", "hrv_lower", "hrv_upper")},
        "last": {"activity": max((str(a["startTimeLocal"])[:10] for a in acts), default=None),
                 "rhr": last("rhr"), "hrv": last("hrv")},
    }
