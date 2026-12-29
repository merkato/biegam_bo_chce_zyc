"""Treningi biegowe w kalendarzu Garmin Connect: budowanie, wysłanie i usunięcie jednego treningu.

Zmieniamy i kasujemy wyłącznie to, co sami utworzyliśmy (tabela `garmin_workouts`). Stan zapisujemy
po każdym zapytaniu, więc przerwaną wysyłkę można dokończyć albo cofnąć bez duplikatów:

    pending   wysłaliśmy trening, ale nie wiemy, czy doszedł (brak odpowiedzi)
    created   trening jest w bibliotece Garmina, jeszcze nie w kalendarzu
    scheduled trening jest w kalendarzu
"""
import hashlib
import json
import logging
from datetime import date

from garminconnect import GarminConnectConnectionError, GarminConnectNotFoundError
from garminconnect.workout import (
    CustomHeartRateTarget,
    RunningWorkout,
    WorkoutSegment,
    create_cooldown_step,
    create_recovery_step,
    create_repeat_group,
    create_targeted_interval_step,
    create_warmup_step,
)

import store
from garmin_session import FATAL, BudgetExceeded, Gateway

from . import engine
from .schema import config

log = logging.getLogger("biegam.calendar")

BUDGET = 8
TABLE = "garmin_workouts"
TALK = "Swobodna rozmowa pełnymi zdaniami."
TALK_HARD = "Mocniejsze odcinki bez zadyszki, reszta spokojnie."
SEARCH_LIMIT = 20                # tylu najnowszych treningów szukamy po niepewnej wysyłce


# --- trening (czyste funkcje) ------------------------------------------------------

def build(d: date, s: dict, easy_top: int, top: int, hr_rest: int, hr_max: int) -> dict:
    """Trening w formacie Garmina. `easy_top` i `top`: granice tętna spokojnego biegu i powtórzeń."""
    if s["kind"] == "walk" or not s["run_min"]:
        raise ValueError("Garmin nie ma typu treningu dla marszu, więc zostaje on w aplikacji.")
    # Dolna granica jest nisko, żeby zegarek pilnował góry, a nie poganiał.
    low = int(hr_rest + config().hr.watch_low_reserve * (hr_max - hr_rest))
    target = lambda hi: CustomHeartRateTarget(lower_limit=min(low, hi - 10), upper_limit=hi)
    steps, n = [], 1
    if s["warmup"]:
        steps.append(create_warmup_step(s["warmup"] * 60, n))
        n += 1
    if s["easy"]:
        steps.append(create_targeted_interval_step(s["easy"] * 60, n, target(easy_top)))
        n += 1
    if s["reps"]:
        steps.append(create_repeat_group(s["reps"], [
            create_targeted_interval_step(s["run"] * 60, n + 1, target(top)),
            create_recovery_step(s["rest"] * 60, n + 2)], n))
        n += 3
    if s["cooldown"]:
        steps.append(create_cooldown_step(s["cooldown"] * 60, n))
    sport = {"sportTypeId": 1, "sportTypeKey": "running"}
    return RunningWorkout(
        workoutName=f"Biegam: {s['name']} ({d:%d.%m})", estimatedDurationInSecs=s["total"] * 60,
        description=f"{engine.describe(s)}. {TALK_HARD if s['kind'] in engine.HARD else TALK}",
        workoutSegments=[WorkoutSegment(segmentOrder=1, sportType=sport, workoutSteps=steps)]).to_dict()


def key(d: date, workout: dict) -> str:
    """Skrót treści: wysyłamy dokładnie to, co użytkownik widział na karcie."""
    return hashlib.sha256(json.dumps([d.isoformat(), workout], sort_keys=True).encode()).hexdigest()[:16]


def hr_top(workout: dict) -> int:
    """Najwyższa granica tętna w treningu."""
    steps = [y for x in workout["workoutSegments"][0]["workoutSteps"] for y in (x, *x.get("workoutSteps", []))]
    return int(max(x.get("targetValueTwo") or 0 for x in steps))


def outdated(item: dict, workout: dict | None) -> bool:
    """Czy wysłany trening trzeba wymienić. Drobne wahania tętna spoczynkowego nie są zmianą planu."""
    return (workout is None or workout["description"] != item["text"]
            or hr_top(workout) < item["hr_top"] - config().hr.watch_tolerance)


def _id(obj, *names) -> int | None:
    """Pierwszy dodatni identyfikator o jednej z nazw (format odpowiedzi jest nieudokumentowany)."""
    if isinstance(obj, dict):
        for n in names:
            v = obj.get(n)
            if isinstance(v, (int, str)) and not isinstance(v, bool) and str(v).isdigit() and int(v) > 0:
                return int(v)
    return None


SCHEDULE_IDS = ("workoutScheduleId", "scheduledWorkoutId", "scheduleId")


def _keys(obj) -> list | str:
    """Do logu: same nazwy pól, bez wartości."""
    return sorted(obj) if isinstance(obj, dict) else type(obj).__name__


# --- zapis do Garmina -----------------------------------------------------------------

class Rejected(Exception):
    """Garmin odpowiedział odmową (4xx), więc na pewno nic nie zapisał."""


def _write(gw: Gateway, method: str, *args):
    try:
        res = gw.call(method, *args)
    except (*FATAL, BudgetExceeded, GarminConnectNotFoundError):
        raise
    except Exception as e:
        code = getattr(getattr(e, "response", None), "status_code", None)
        log.warning("%s: %s (HTTP %s)", method, type(e).__name__, code)
        if code and 400 <= code < 500:
            raise Rejected(f"HTTP {code}") from e
        raise GarminConnectConnectionError(f"{method}: brak pewnej odpowiedzi") from e
    log.info("%s: pola odpowiedzi %s", method, _keys(res))
    return res


def current(email: str) -> dict | None:
    """Trening wysłany przez aplikację (w próbie najwyżej jeden)."""
    rows = store.load_training(TABLE, email, "0000-00-00", "9999-99-99")
    return next(({**x, "date": d} for d, x in rows.items()), None)


def _save(email: str, item: dict, **change) -> dict:
    item = {**item, **change}
    store.save_training(TABLE, email, item["date"], {k: v for k, v in item.items() if k != "date"})
    return item


def _find_lost(gw: Gateway, item: dict) -> int | None:
    """Po niepewnej wysyłce: czy trening o naszej nazwie jednak powstał?"""
    rows = gw.call("get_workouts", 0, SEARCH_LIMIT) or []
    return next((i for w in rows if isinstance(w, dict) and w.get("workoutName") == item["name"]
                 and (i := _id(w, "workoutId"))), None)


def _find_schedule(gw: Gateway, item: dict) -> int | None:
    rows = gw.call("get_scheduled_workouts_by_period", item["date"], item["date"]) or []
    rows = rows if isinstance(rows, list) else [rows]
    for r in rows:
        if isinstance(r, dict) and item["workout_id"] in (_id(r, "workoutId"), _id(r.get("workout"), "workoutId")):
            return _id(r, *SCHEDULE_IDS)
    log.info("Kalendarz %s: brak wpisu, pola %s", item["date"], [_keys(r) for r in rows[:3]])
    return None


def send(gw: Gateway, email: str, d: date, workout: dict) -> dict:
    """Tworzy trening i wpisuje go do kalendarza. Zwykle 2 zapytania."""
    item, k = current(email), key(d, workout)
    if item and item["key"] != k:
        raise ValueError("W kalendarzu Garmin jest już trening z aplikacji. Najpierw go usuń.")
    if item and item["status"] == "scheduled":
        return item
    if item and item["status"] == "pending" and (found := _find_lost(gw, item)):
        item = _save(email, item, workout_id=found, status="created")
    if not item or item["status"] == "pending":
        # Zapis przed wysłaniem: gdy odpowiedź nie dojdzie, wiemy, czego szukać.
        item = _save(email, {"date": d.isoformat(), "key": k, "name": workout["workoutName"],
                             "text": workout["description"], "hr_top": hr_top(workout), "workout_id": None,
                             "schedule_id": None, "status": "pending"})
        try:
            res = _write(gw, "upload_workout", workout)
        except (Rejected, GarminConnectNotFoundError, *FATAL):
            store.delete_training(TABLE, email, item["date"])
            raise
        new_id = _id(res, "workoutId") or _find_lost(gw, item)
        if not new_id:
            raise GarminConnectConnectionError("upload_workout: odpowiedź bez identyfikatora")
        item = _save(email, item, workout_id=new_id, status="created")
    # Po nieudanym wpisie do kalendarza mógł on jednak dojść do skutku.
    schedule_id = _find_schedule(gw, item) if item.get("tried") else None
    if not schedule_id:
        item = _save(email, item, tried=True)
        res = _write(gw, "schedule_workout", item["workout_id"], item["date"])
        schedule_id = _id(res, *SCHEDULE_IDS) or _find_schedule(gw, item)
    return _save(email, item, schedule_id=schedule_id, status="scheduled")


def remove(gw: Gateway, email: str) -> None:
    """Usuwa z Garmina trening utworzony przez aplikację. Skasowany ręcznie = usunięty."""
    item = current(email)
    if not item:
        return
    if not item["workout_id"]:
        item = _save(email, item, workout_id=_find_lost(gw, item))
    if item["workout_id"]:
        if not item["schedule_id"] and item.get("tried"):
            item = _save(email, item, schedule_id=_find_schedule(gw, item))
        if item["schedule_id"]:
            try:
                _write(gw, "unschedule_workout", item["schedule_id"])
            except GarminConnectNotFoundError:
                pass
            item = _save(email, item, schedule_id=None, tried=False, status="created")
        try:
            _write(gw, "delete_workout", item["workout_id"])
        except GarminConnectNotFoundError:
            pass
    store.delete_training(TABLE, email, item["date"])
