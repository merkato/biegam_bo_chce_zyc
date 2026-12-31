import base64
import binascii
import logging
import threading
from contextlib import contextmanager
from datetime import date

from fastapi import Cookie, FastAPI, Form, Header, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

import fitness
import garmin_session as gs
import store
import sync
from pydantic import BaseModel, ConfigDict, Field

from nutrition import catalog, finder, pantry, prefs, proposals, service
from training import garmin_calendar
from training import schema as training_schema
from training import service as training
from training import weather as training_weather

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("biegam")

app = FastAPI()
templates = Jinja2Templates(directory="templates")
store.init()

# Najwyżej jedna analiza naraz – równoległe zapytania wyglądają jak scraper.
_analysis_lock = threading.Lock()


@app.get("/", response_class=HTMLResponse)
async def read_root(request: Request):
    return templates.TemplateResponse(request=request, name="index.html", context={"request": request})


# Prefiks __Host-: ciasteczko tylko po HTTPS i tylko dla tej domeny, więc sąsiednia
# subdomena współdzielonego hostingu go nie podmieni.
DEVICE_COOKIE = "__Host-biegam"


def _set_device_cookie(response: Response, token: str) -> None:
    response.set_cookie(DEVICE_COOKIE, token, max_age=gs.DEVICE_TTL_S, path="/", secure=True, httponly=True,
                        samesite="strict")


def _clear_device_cookie(response: Response) -> None:
    response.delete_cookie(DEVICE_COOKIE, path="/", secure=True, httponly=True, samesite="strict")


def _check_cooldown() -> None:
    wait = gs.cooldown_remaining()
    if wait > 0:
        raise HTTPException(429, f"Garmin ograniczył zapytania. Spróbuj ponownie za ok. {wait // 60 + 1} min.")


@contextmanager
def _garmin(email: str, with_password: bool):
    """Jedna praca z Garminem naraz i wspólne tłumaczenie jego błędów na HTTP."""
    if not _analysis_lock.acquire(blocking=False):
        raise HTTPException(429, "Trwa inna analiza. Poczekaj chwilę.")
    try:
        yield
    except HTTPException:
        raise
    except GarminConnectTooManyRequestsError:
        gs.start_cooldown()
        raise HTTPException(429, "Garmin ograniczył zapytania (429). Odczekaj ok. 30 min.")
    except GarminConnectAuthenticationError:
        gs.drop_session(email)
        if with_password:
            raise HTTPException(401, "Logowanie do Garmin Connect nie powiodło się (błędne dane lub wygasła sesja).")
        # 403, a nie 401: sesja przeglądarki jest dobra, to Garmin chce hasła
        raise HTTPException(403, "Garmin prosi o ponowne logowanie. Wyloguj się i zaloguj hasłem.")
    except GarminConnectConnectionError:
        log.exception("Błąd połączenia z Garmin Connect")
        raise HTTPException(502, "Garmin Connect nie odpowiada poprawnie. Spróbuj później.")
    except Exception:
        log.exception("Nieoczekiwany błąd pracy z Garminem")
        raise HTTPException(500, "Wewnętrzny błąd analizy. Szczegóły w logach serwera.")
    finally:
        _analysis_lock.release()


# Zwykłe `def` (nie `async`): FastAPI uruchomi je w puli wątków, więc blokujące
# zapytania do Garmina nie zatrzymują pętli zdarzeń ani heartbeatu workera.
@app.post("/api/analyze")
def analyze_garmin(
    response: Response,
    email: str = Form(""),
    password: str = Form(""),            # puste = sesja z zapamiętanego urządzenia (nagłówek Authorization)
    start_date: str = Form(...),
    end_date: str = Form(...),
    user_hr_rest: int = Form(None),
    user_hr_max: int = Form(None),
    hr_cap: int = Form(None),
    waist_cm: float = Form(None),
    hr_remembered: bool = Form(False),   # tętna z pamięci starej wersji strony, nie wpisane teraz
    remember: bool = Form(False),        # „Zapamiętaj to urządzenie”
    authorization: str = Header(None),
    device: str = Cookie(None, alias=DEVICE_COOKIE),
):
    _check_cooldown()
    try:
        start_d, end_d = date.fromisoformat(start_date), date.fromisoformat(end_date)
    except ValueError:
        raise HTTPException(422, "Nieprawidłowy format daty.")
    if start_d > end_d:
        raise HTTPException(422, "Data początkowa jest późniejsza niż końcowa.")
    limits = {"hr_cap": hr_cap, "hr_rest": user_hr_rest, "hr_max": user_hr_max}
    try:
        training.check(limits)           # przed logowaniem, żeby literówka nie kosztowała zapytań
    except ValueError as e:
        raise HTTPException(422, str(e))
    email = email.strip().lower() if password else _user(authorization)
    with _garmin(email, bool(password)):
        result = _analyze(email, password, start_d, end_d, limits, hr_remembered, waist_cm)
    if password:                         # o zapamiętaniu decyduje każde logowanie hasłem od nowa
        gs.forget_device(device)
        if remember:
            _set_device_cookie(response, gs.remember_device(email))
        elif device:
            _clear_device_cookie(response)
    return result


def _analyze(email: str, password: str, start: date, end: date, limits: dict, hr_remembered: bool,
             waist_cm: float | None) -> dict:
    client = gs.get_client(email, password) if password else gs.resume_client(email)
    # Dopiero po zalogowaniu: ustawienia zmienia tylko właściciel konta.
    try:
        settings = training.merge(email, limits, only_missing=hr_remembered)
    except ValueError as e:              # np. nowe HR max niezgodne z zapisanym spoczynkowym
        raise HTTPException(422, str(e))
    gw = gs.Gateway(client)
    report = sync.SyncReport()

    # 1) dociągnij braki do bazy, 2) licz wyłącznie z bazy
    sync.sync_range(gw, email, fitness.warmup_from(start), end, fitness.daily_from(start, end), report)
    sync.sync_nutrition(gw, email, catalog.config().energy.window_days, report)

    def get_derived(ids: list[int], max_new: int | None = None) -> list[dict | None]:
        """Jak fitness.derived_from_db, ale najpierw dociąga brakujące szczegóły z Garmina."""
        sync.sync_details(gw, email, ids, report, max_new)
        return fitness.derived_from_db(email, ids)

    try:
        result = fitness.compute(email, start, end, settings, waist_cm, get_derived)
    finally:
        if gw.calls:
            gs.persist_tokens(email, client)
        log.info("Analiza %s..%s: %d zapytań do Garmina%s", start, end, report.calls,
                 " (częściowa)" if report.partial else "")

    result["energy"] = _energy_summary(email)
    result["settings"] = settings
    result["session"] = gs.issue_web_session(email)
    result["sync"] = {"calls": report.calls, "partial": report.partial, "notes": report.notes}
    return result


def _energy_summary(email: str) -> dict | None:
    """Wydatek energii i cel (moduł żywieniowy). Błąd tutaj nie psuje dashboardu."""
    try:
        s = service.energy_state(email, date.today())
    except Exception:
        log.exception("Nie udało się policzyć wydatku energii")
        return None
    if s:
        e, g, t = s["expenditure"], s["goal"], s["targets"]
        log.info("Energia: baza %s kcal (%d dni), trening %s kcal (%d dni), BMR %s; waga %s, cel %s -> %s / %s kcal",
                 e["base"]["kcal"], e["base"]["days"], e["training"]["kcal"], e["training"]["days"],
                 e["bmr_kcal"], g["weight"], g["goal_weight"], t["base"], t["training"])
    return s


# --- moduł żywieniowy ---------------------------------------------------------
# Bez zapytań do Garmina: czyta bazę, którą uzupełnia analiza. Zamiast hasła
# token z /api/analyze w nagłówku Authorization: Bearer <token>.

def _user(authorization: str | None) -> str:
    token = (authorization or "").removeprefix("Bearer ").strip()
    email = gs.web_session_email(token)
    if not email:
        raise HTTPException(401, "Sesja wygasła – zaloguj się ponownie (analiza na dashboardzie).")
    return email


def _nutrition(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ValueError as e:
        raise HTTPException(422, str(e))


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StateIn(_Body):
    plan_start: str | None = None


class PlanIn(_Body):
    start_date: str
    day_types: list[str] = Field(min_length=3, max_length=4)
    breakfasts: list[str] = Field(default=[], max_length=2)
    mains: list[str] = Field(default=[], max_length=3)
    main_pots: int | None = None
    freeze: str | None = None
    use_freezer: bool = True


class GoalIn(_Body):
    mode: str
    rate: float


class EatIn(_Body):
    date: str
    meal: str
    on: bool = True


class OutIn(_Body):
    date: str
    meal: str
    name: str
    kcal: float
    spread: bool = True
    note: str = ""
    sodium_mg: float | None = None


class OutDeleteIn(_Body):
    id: int


class FreezerRemoveIn(_Body):
    id: int
    reason: str


@app.post("/api/nutrition/state")
def nutrition_state(body: StateIn, authorization: str = Header(None)):
    return _nutrition(service.state, _user(authorization), date.today(), body.plan_start)


@app.post("/api/nutrition/plan")
def nutrition_plan(body: PlanIn, authorization: str = Header(None)):
    email = _user(authorization)
    try:
        start = date.fromisoformat(body.start_date)
    except ValueError:
        raise HTTPException(422, "Nieprawidłowa data.")
    plan = _nutrition(service.make_plan, email, date.today(), start, body.day_types, body.breakfasts, body.mains,
                      body.main_pots, body.freeze, body.use_freezer)
    log.info("Plan żywieniowy od %s: %d dni", plan["start"], len(plan["days"]))
    return _nutrition(service.state, email, date.today(), plan["start"])


@app.post("/api/nutrition/goal")
def nutrition_goal(body: GoalIn, authorization: str = Header(None)):
    email = _user(authorization)
    _nutrition(service.save_goal_settings, email, body.mode, body.rate)
    return {"energy": service.energy_state(email, date.today()), "goal_settings": service.goal_settings(email)}


@app.post("/api/nutrition/prefs")
def nutrition_prefs(body: prefs.Prefs, authorization: str = Header(None)):
    email = _user(authorization)
    _nutrition(prefs.save, email, body)
    return {"ok": True}


@app.post("/api/nutrition/eat")
def nutrition_eat(body: EatIn, authorization: str = Header(None)):
    email = _user(authorization)
    _nutrition(service.tick, email, body.date, body.meal, body.on)
    return {"ok": True}


@app.post("/api/nutrition/out")
def nutrition_out(body: OutIn, authorization: str = Header(None)):
    email = _user(authorization)
    return _nutrition(service.add_out, email, date.today(), body.date, body.meal, body.name, body.kcal,
                      body.spread, body.note, body.sodium_mg)


@app.post("/api/nutrition/out/delete")
def nutrition_out_delete(body: OutDeleteIn, authorization: str = Header(None)):
    email = _user(authorization)
    _nutrition(service.delete_out, email, body.id)
    return {"ok": True}


@app.post("/api/nutrition/freezer/remove")
def nutrition_freezer_remove(body: FreezerRemoveIn, authorization: str = Header(None)):
    email = _user(authorization)
    _nutrition(service.freezer_remove, email, body.id, body.reason)
    return {"freezer": service.freezer_list(email, date.today())}


class ReadyIn(_Body):
    id: str
    packs: int = 1
    eat_by: str | None = None


@app.post("/api/nutrition/freezer/ready")
def nutrition_freezer_ready(body: ReadyIn, authorization: str = Header(None)):
    email = _user(authorization)
    _nutrition(service.add_ready, email, date.today(), body.id, body.packs, body.eat_by)
    return {"freezer": service.freezer_list(email, date.today())}


class PantrySetIn(_Body):
    food_id: str
    grams: float | None = None              # None = usuń (stan nieznany)


class BoughtIn(_Body):
    start: str
    food_id: str
    on: bool


class CookedIn(_Body):
    start: str
    on: bool


class ReceiptReadIn(_Body):
    image: str = Field(max_length=7_500_000)   # base64; przeglądarka zmniejsza zdjęcie
    media_type: str


class ReceiptLineIn(_Body):
    text: str = ""
    name: str = ""
    food_id: str = ""
    loose: bool = False
    count: float = 0
    package_g: float = 0
    unit_price: float = 0
    discount: float = 0
    to_pantry: bool = False


class ReceiptApplyIn(_Body):
    store: str
    date: str
    lines: list[ReceiptLineIn] = Field(max_length=100)


@app.post("/api/nutrition/pantry/set")
def nutrition_pantry_set(body: PantrySetIn, authorization: str = Header(None)):
    email = _user(authorization)
    _nutrition(pantry.set_stock, email, body.food_id, body.grams)
    return {"pantry": pantry.listing(email)}


@app.post("/api/nutrition/plan/bought")
def nutrition_plan_bought(body: BoughtIn, authorization: str = Header(None)):
    email = _user(authorization)
    _nutrition(pantry.set_bought, email, body.start, body.food_id, body.on)
    return service.state(email, date.today(), body.start)


@app.post("/api/nutrition/plan/cooked")
def nutrition_plan_cooked(body: CookedIn, authorization: str = Header(None)):
    email = _user(authorization)
    _nutrition(pantry.set_cooked, email, body.start, body.on)
    return service.state(email, date.today(), body.start)


@app.post("/api/nutrition/receipt/read")
def nutrition_receipt_read(body: ReceiptReadIn, authorization: str = Header(None)):
    email = _user(authorization)
    try:
        data = base64.b64decode(body.image, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "Uszkodzone zdjęcie.")
    return _nutrition(pantry.read_receipt, email, data, body.media_type)


@app.post("/api/nutrition/receipt/apply")
def nutrition_receipt_apply(body: ReceiptApplyIn, authorization: str = Header(None)):
    email = _user(authorization)
    result = _nutrition(pantry.apply_receipt, email, body.model_dump())
    return {"result": result, "pantry": pantry.listing(email)}


class ProposeIn(_Body):
    wish: str = ""
    meal: str = "any"


class ProposalIn(_Body):
    id: int
    reason: str = ""


class RecipeRemoveIn(_Body):
    id: str


class LookupIn(_Body):
    query: str
    refresh: bool = False


@app.post("/api/nutrition/propose")
def nutrition_propose(body: ProposeIn, authorization: str = Header(None)):
    email = _user(authorization)
    return {"proposals": _nutrition(proposals.generate, email, body.wish, body.meal)}


@app.post("/api/nutrition/proposal/accept")
def nutrition_proposal_accept(body: ProposalIn, authorization: str = Header(None)):
    email = _user(authorization)
    _nutrition(proposals.accept, email, body.id)
    return service.state(email, date.today())


@app.post("/api/nutrition/proposal/reject")
def nutrition_proposal_reject(body: ProposalIn, authorization: str = Header(None)):
    email = _user(authorization)
    _nutrition(proposals.reject, email, body.id, body.reason)
    return {"proposals": proposals.listing(email)}


@app.post("/api/nutrition/recipe/remove")
def nutrition_recipe_remove(body: RecipeRemoveIn, authorization: str = Header(None)):
    email = _user(authorization)
    _nutrition(proposals.remove, email, body.id)
    return service.state(email, date.today())


@app.post("/api/nutrition/lookup")
def nutrition_lookup(body: LookupIn, authorization: str = Header(None)):
    email = _user(authorization)
    return _nutrition(finder.lookup, email, body.query, body.refresh)


# --- moduł treningowy ---------------------------------------------------------
# Jak żywienie: token sesji i tylko baza. Do Garmina idą wyłącznie `refresh` i `calendar`, po kliknięciu.

REFRESH_BUDGET = 15


@app.post("/api/training/refresh")
def training_refresh(authorization: str = Header(None)):
    """Świeże aktywności, tętno spoczynkowe i HRV bez pełnej analizy i bez hasła."""
    email = _user(authorization)
    age = sync.recent_age(email)
    if age < sync.REFRESH_S:                       # nie logujemy się po nic
        left = int((sync.REFRESH_S - age) // 60) + 1
        return {"state": training.state(email, date.today()), "calls": 0,
                "note": f"Dane są świeże. Następne odświeżenie za {left} min."}
    _check_cooldown()
    report = sync.SyncReport()
    with _garmin(email, with_password=False):
        client = gs.resume_client(email)
        gw = gs.Gateway(client, REFRESH_BUDGET)
        try:
            sync.sync_recent(gw, email, report)
        finally:
            if gw.calls:
                gs.persist_tokens(email, client)
            log.info("Odświeżenie: %d zapytań do Garmina", gw.calls)
    state = training.state(email, date.today())
    if state["today"] not in (state["fitness"]["last"]["rhr"], state["fitness"]["last"]["hrv"]):
        report.notes.append("Garmin nie ma jeszcze danych z tej nocy: zsynchronizuj zegarek z telefonem i odśwież za 15 min.")
    return {"state": state, "calls": report.calls, "note": " ".join(["Dane odświeżone.", *report.notes])}


class TrainingSettingsIn(_Body):
    """Komplet pól (wszystkie wymagane): null = brak limitu / wykrywaj automatycznie."""
    hr_cap: int | None
    hr_rest: int | None
    hr_max: int | None


@app.post("/api/training/state")
def training_state(authorization: str = Header(None)):
    return training.state(_user(authorization), date.today())


class CalendarSendIn(_Body):
    key: str = Field(max_length=32)      # skrót tygodnia widocznego na karcie


def _calendar(email: str, work) -> dict:
    _check_cooldown()
    with _garmin(email, with_password=False):
        client = gs.resume_client(email)
        gw = gs.Gateway(client, garmin_calendar.BUDGET)
        try:
            work(gw)
        except ValueError as e:
            raise HTTPException(422, str(e))
        except gs.BudgetExceeded:
            raise HTTPException(502, "Za dużo zmian naraz. Część jest zapisana, kliknij jeszcze raz, żeby dokończyć.")
        except garmin_calendar.Rejected as e:
            raise HTTPException(502, f"Garmin odrzucił zapis ({e}). Na karcie widać, co zostało w Garminie.")
        except GarminConnectConnectionError:
            log.exception("Niepewny zapis w Garmin Connect")
            raise HTTPException(502, "Garmin nie potwierdził zapisu. Spróbuj ponownie za chwilę: aplikacja sprawdzi, co doszło.")
        finally:
            if gw.calls:
                gs.persist_tokens(email, client)
            log.info("Kalendarz Garmin: %d zapytań", gw.calls)
    return training.state(email, date.today())


@app.post("/api/training/calendar/send")
def training_calendar_send(body: CalendarSendIn, authorization: str = Header(None)):
    """Doprowadza kalendarz Garmin Connect do zgodności z biegami widocznymi na karcie."""
    email = _user(authorization)
    today = date.today()
    wanted, done = _nutrition(training.week_to_send, email, today, body.key)
    return _calendar(email, lambda gw: garmin_calendar.sync_week(gw, email, wanted, today, done))


@app.post("/api/training/calendar/remove")
def training_calendar_remove(authorization: str = Header(None)):
    """Usuwa z Garmin Connect wyłącznie treningi utworzone przez aplikację."""
    email = _user(authorization)
    if not garmin_calendar.items(email):
        return training.state(email, date.today())
    return _calendar(email, lambda gw: garmin_calendar.remove_all(gw, email))


@app.post("/api/training/settings")
def training_settings(body: TrainingSettingsIn, authorization: str = Header(None)):
    email = _user(authorization)
    _nutrition(training.save, email, body.model_dump())
    return training.state(email, date.today())


@app.post("/api/training/prefs")
def training_prefs(body: training_schema.Prefs, authorization: str = Header(None)):
    email = _user(authorization)
    _nutrition(training.save_prefs, email, date.today(), body)
    return training.state(email, date.today())


class PlaceSearchIn(_Body):
    query: str = Field(max_length=80)


@app.post("/api/training/place/search")
def training_place_search(body: PlaceSearchIn, authorization: str = Header(None)):
    _user(authorization)
    return {"places": _nutrition(training_weather.search_place, body.query)}


class TrainingWeekIn(_Body):
    monday: date
    week: training_schema.Week


@app.post("/api/training/week")
def training_week(body: TrainingWeekIn, authorization: str = Header(None)):
    email = _user(authorization)
    _nutrition(training.save_week, email, date.today(), body.monday, body.week)
    return training.state(email, date.today())


@app.post("/api/training/plan")
def training_plan(authorization: str = Header(None)):
    email = _user(authorization)
    _nutrition(training.replan, email, date.today())
    return training.state(email, date.today())


class TrainingDayIn(_Body):
    """Odpowiedzi na karcie „Dziś”; null = brak odpowiedzi."""
    feeling: training_schema.Feeling | None
    minutes: int | None = Field(ge=0, le=600)
    legs: training_schema.Legs | None = None        # pominięte (starsza karta) = bez zmian


@app.post("/api/training/day")
def training_day(body: TrainingDayIn, authorization: str = Header(None)):
    email = _user(authorization)
    _nutrition(training.save_day, email, date.today(), body.model_dump(exclude_unset=True))
    return training.state(email, date.today())


class TrainingMoveIn(_Body):
    to: date


@app.post("/api/training/move")
def training_move(body: TrainingMoveIn, authorization: str = Header(None)):
    email = _user(authorization)
    _nutrition(training.move, email, date.today(), body.to)
    return training.state(email, date.today())


@app.post("/api/resume")
def resume(device: str = Cookie(None, alias=DEVICE_COOKIE)):
    """Sesja dla zapamiętanego urządzenia. Bez zapytań do Garmina; `null` = trzeba się zalogować."""
    email = gs.device_email(device)
    return {"session": gs.issue_web_session(email) if email else None, "email": email}


@app.post("/api/logout")
def logout(response: Response, authorization: str = Header(None),
           device: str = Cookie(None, alias=DEVICE_COOKIE)):
    token = (authorization or "").removeprefix("Bearer ").strip()
    if token:
        gs.end_web_session(token)
    if device:
        gs.forget_device(device)
        _clear_device_cookie(response)
    return {"ok": True}
