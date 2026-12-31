"""Logika zakładki „Trening”: ustawienia, grafik tygodnia, plan i karta „Dziś”.

Reguły są w `engine.py` (czyste funkcje); tutaj tylko odczyt bazy, zapis i składanie
odpowiedzi. Żadnych zapytań do Garmina.

Limity tętna: puste pole w formularzu analizy nigdy niczego nie kasuje – inaczej logowanie
z nowego telefonu po cichu usunęłoby limit od lekarza. Kasuje tylko zakładka „Trening”.
"""
from datetime import date, datetime, timedelta

import analysis
import fitness
import metrics
import store

from . import engine, garmin_calendar, weather
from .schema import Prefs, Week, config

WALK_TYPES = analysis.LOAD_TYPES & {"walking", "casual_walking", "speed_walking", "indoor_walking", "hiking"}
SETTINGS_META = "training_settings"
FIELDS = {                       # pole: (min, max, nazwa w komunikatach)
    "hr_cap": (80, 220, "Limit tętna"),
    "hr_rest": (30, 100, "Tętno spoczynkowe"),
    "hr_max": (120, 230, "Tętno maksymalne"),
}


def check(values: dict) -> None:
    for f, (lo, hi, label) in FIELDS.items():
        v = values.get(f)
        if v is not None and not lo <= v <= hi:
            raise ValueError(f"{label}: od {lo} do {hi} uderzeń na minutę.")
    rest, top, cap = (values.get(f) for f in ("hr_rest", "hr_max", "hr_cap"))
    if rest and top and top < rest + 20:
        raise ValueError("Tętno maksymalne musi być wyższe od spoczynkowego o co najmniej 20.")
    if rest and cap and cap <= rest:
        raise ValueError("Limit tętna musi być wyższy od tętna spoczynkowego.")


def load(email: str) -> dict:
    s = store.get_meta(email, SETTINGS_META) or {}
    return {f: s.get(f) for f in FIELDS}


def save(email: str, values: dict) -> dict:
    """Zapis z zakładki: komplet pól, None = brak limitu / wykrywaj automatycznie."""
    new = {f: values.get(f) for f in FIELDS}
    check(new)
    store.set_meta(email, SETTINGS_META, new)
    return new


def merge(email: str, given: dict, only_missing: bool = False) -> dict:
    """Wartości z formularza analizy: podane aktualizują zapis, puste niczego nie zmieniają.

    `only_missing`: wartości pamiętane przez starą wersję strony w przeglądarce – mogą być
    nieaktualne, więc tylko uzupełniają braki.
    """
    old = load(email)
    new = {f: (old[f] if v is None or (only_missing and old[f] is not None) else v)
           for f, v in ((f, given.get(f)) for f in FIELDS)}
    return save(email, new) if new != old else old


# --- ustawienia planu i grafik ---------------------------------------------------

PREFS_META = "training_prefs"
HISTORY_DAYS = 26 * 7            # tyle wstecz odtwarzamy drabinę i regularność
WEEKS_AHEAD = 4                  # tyle tygodni grafiku można wpisać na ekranie


def load_prefs(email: str) -> Prefs:
    return Prefs.model_validate(store.get_meta(email, PREFS_META) or {})


def save_prefs(email: str, today: date, prefs: Prefs) -> None:
    old = load_prefs(email)
    store.set_meta(email, PREFS_META, prefs.model_dump(mode="json"))
    if prefs != old and prefs.mode != "pause":
        replan(email, today, strict=False)


def save_week(email: str, today: date, mon: date, week: Week) -> None:
    this = engine.monday(today)
    if mon.weekday() != 0:
        raise ValueError("Tydzień zaczyna się w poniedziałek.")
    if not this - timedelta(days=7) <= mon <= this + timedelta(days=7 * 12):
        raise ValueError("Grafik można wpisać od poprzedniego tygodnia do 12 tygodni naprzód.")
    if week.place and week.place not in {p.name for p in load_prefs(email).places}:
        raise ValueError("Nieznane miejsce – dodaj je najpierw w ustawieniach.")
    store.save_training("training_weeks", email, mon.isoformat(), week.model_dump())
    if mon <= this and load_prefs(email).mode != "pause":
        replan(email, today, strict=False)


# --- dane dla silnika ---------------------------------------------------------------

def _over_cap(acts: list[dict], cap: int | None, derived: dict[int, dict]) -> bool | None:
    """Czy limit był przekroczony przez co najmniej minutę. None = był, ale nie wiadomo, jak długo."""
    if not cap:
        return False
    unknown = False
    for a in acts:
        if (a.get("maxHR") or 0) <= cap:
            continue
        secs = (derived.get(a.get("activityId")) or {}).get("hr_secs")
        if secs is None:
            unknown = True
        elif sum(n for hr, n in secs.items() if int(hr) > cap) >= config().hr.over_cap_s:
            return True
    return None if unknown else False


def day_logs(email: str, start: date, end: date, cap: int | None) -> dict[date, engine.DayLog]:
    by_day: dict[date, list[dict]] = {}
    for a in store.load_activities(email, start.isoformat(), end.isoformat()):
        if (a.get("activityType") or {}).get("typeKey") in analysis.LOAD_TYPES:
            by_day.setdefault(date.fromisoformat(str(a["startTimeLocal"])[:10]), []).append(a)
    over = [a["activityId"] for acts in by_day.values() for a in acts if cap and (a.get("maxHR") or 0) > cap]
    derived = store.load_derived(email, over) if over else {}
    out = {}
    for d, acts in by_day.items():
        mins = lambda a: (a.get("duration") or 0) / 60
        runs = [mins(a) for a in acts if a["activityType"]["typeKey"] in analysis.RUN_TYPES]
        walks = sum(mins(a) for a in acts if a["activityType"]["typeKey"] in WALK_TYPES)
        out[d] = engine.DayLog(d, sum(map(mins, acts)), sum(runs), max(runs, default=0), _over_cap(acts, cap, derived), walks)
    return out


class _Data:
    """Jednorazowy odczyt bazy na potrzeby jednego żądania."""

    def __init__(self, email: str, today: date):
        self.email, self.today, self.mon = email, today, engine.monday(today)
        self.limits, self.prefs = load(email), load_prefs(email)
        self.fit = fitness.fitness_state(email, today, self.limits)
        since, until = self.mon - timedelta(days=HISTORY_DAYS), self.mon + timedelta(days=7 * 13)
        read = lambda table: store.load_training(table, email, since.isoformat(), until.isoformat())
        self.weeks = read("training_weeks")
        self.plans = {k: p for k, p in read("training_plans").items() if p.get("v") == engine.PLAN_VERSION}
        self.days = read("training_days")
        self.logs = day_logs(email, since, today, self.limits["hr_cap"])
        self.shifts = {date.fromisoformat(m) + timedelta(days=i): s
                       for m, w in self.weeks.items() for i, s in enumerate(w["days"])}
        self.mode, self.mode_note = engine.effective_mode(
            self.prefs, self.logs, today, self.limits["hr_cap"], self.fit["kpi"].get("decoupling"))
        self.feeling = (self.days.get(today.isoformat()) or {}).get("feeling")
        self.yellow, self.notes = engine.signals(self.fit, self.feeling, today)
        self.leg_answers = {date.fromisoformat(d): x["legs"] for d, x in self.days.items() if x.get("legs")}
        self.run_days = {d for d, x in self.logs.items() if x.run > 0}
        self.legs = engine.legs_state(self.leg_answers, self.run_days, today)
        self.hard_ok = self.limits["hr_cap"] is None or self.prefs.accent_ok
        self._forecasts: dict[tuple, dict | None] = {}
        self.today_done = False
        self.today_session: dict | None = None     # dzisiejszy trening po złagodzeniu (ustawia `_today`)

    def forecast(self, d: date) -> dict | None:
        """Prognoza dla miejsca z tygodnia dnia `d` (raz na żądanie)."""
        p = _place(self, d)
        if self.mode == "pause" or not p or p["lat"] is None or p["lon"] is None:
            return None
        key = (p["lat"], p["lon"])
        if key not in self._forecasts:
            self._forecasts[key] = weather.forecast(*key)
        return self._forecasts[key]

    def sessions(self) -> dict[date, dict]:
        return {date.fromisoformat(d): s for p in self.plans.values() for d, s in p["sessions"].items()}

    def bad_days(self) -> set[date]:
        return {date.fromisoformat(d) for d, x in self.days.items() if x.get("feeling") in ("bad", "alarm") or x.get("legs") in ("run", "walk")}

    def ladder(self) -> dict:
        return engine.ladder_state(self.sessions(), self.logs, self.bad_days(), self.today)

    def trained(self) -> set[date]:
        """Dni z biegiem albo z wykonanym treningiem z planu."""
        sessions = self.sessions()
        return {d for d, x in self.logs.items()
                if x.run > 0 or (d in sessions and engine.is_done(sessions[d], x))}

    def context(self, mon: date, extra: set[date] = frozenset()) -> engine.Context:
        before = [self.plans.get((mon - timedelta(days=7 * i)).isoformat())
                  for i in range(1, config().base.light_every)]
        light = all(p and p["mode"] in ("base", "build") and not p["light"] for p in before)
        return engine.Context(mode=self.mode, prefs=self.prefs, shifts=self.shifts, logs=self.logs, ladder=self.ladder(),
                              trained=self.trained() | set(extra), ramp=self.fit["kpi"].get("ramp"),
                              ratio=self.fit["load_ratio"],
                              yellow=len(self.yellow), light=light and self.mode in ("base", "build"),
                              light_weeks={date.fromisoformat(m) for m, p in self.plans.items() if p["light"]},
                              hard_ok=self.hard_ok,
                              sore=any(a != "none" and (self.today - d).days <= config().legs.hold_days
                                       for d, a in self.leg_answers.items()))

    def dress(self, d: date, s: dict | None, slot: dict | None = None) -> dict | None:
        """Dokłada przebieżki, gdy nic nie każe tego dnia zwolnić."""
        rested = d != self.today or not (self.yellow or self.today_done)      # odbytego już nie zmieniamy
        if (s is None or self.mode not in ("base", "build") or self.legs != "ok" or not self.hard_ok or not rested
                or (slot and (slot["easy"] or slot["level"] != "ok"))
                or engine.weeks_to_race(self.prefs.race, engine.monday(d)) == -1):
            return s
        return engine.with_strides(s)


def _build(data: _Data) -> dict:
    """Układa bieżący tydzień od dziś; dni wcześniejsze zostają takie, jakie były."""
    key = data.mon.isoformat()
    old = data.plans.get(key) or {"sessions": {}}
    today = data.today.isoformat()
    past = {d: s for d, s in old["sessions"].items()
            if d < today or (d == today and data.today in data.trained())}
    plan = engine.plan_week(data.mon, data.today, data.context(data.mon))
    plan["sessions"] = {**past, **{d: s for d, s in plan["sessions"].items() if d not in past}}
    store.save_training("training_plans", data.email, key, plan)
    data.plans[key] = plan
    return plan


def replan(email: str, today: date, strict: bool = True) -> None:
    """Ułóż tydzień od nowa. `strict`: błąd, gdy się nie da (kliknięcie użytkownika)."""
    data = _Data(email, today)
    if data.mode == "pause" or data.mon.isoformat() not in data.weeks:
        if strict:
            raise ValueError("Plan jest w trybie Pauza." if data.mode == "pause" else "Najpierw wpisz grafik na ten tydzień.")
        return
    _build(data)


# --- karta „Dziś” ---------------------------------------------------------------------

def save_day(email: str, today: date, answers: dict) -> None:
    """`answers`: feeling, minutes, legs; pominięte pole zostaje bez zmian."""
    old = store.load_training("training_days", email, today.isoformat(), today.isoformat()).get(today.isoformat()) or {}
    store.save_training("training_days", email, today.isoformat(), {**old, **answers})
    feeling = answers.get("feeling")
    if feeling == "alarm":                      # wyjście z pauzy tylko ręcznie, w ustawieniach
        store.set_meta(email, PREFS_META, load_prefs(email).model_copy(update={"mode": "pause"}).model_dump(mode="json"))


def move(email: str, today: date, to: date) -> None:
    data = _Data(email, today)
    plan = data.plans.get(data.mon.isoformat())
    if data.mode == "pause" or not plan:
        raise ValueError("Nie ma planu na ten tydzień.")
    options = engine.move_options(plan, today, today, data.context(data.mon))
    if to not in options:
        raise ValueError("Na ten dzień nie da się przełożyć treningu.")
    del plan["sessions"][today.isoformat()]
    plan["sessions"] = dict(sorted({**plan["sessions"], to.isoformat(): options[to]}.items()))
    store.save_training("training_plans", email, data.mon.isoformat(), plan)


def _slots(data: _Data, d: date, s: dict) -> list[tuple[dict, dict, dict | None]]:
    """Możliwe pory dnia `d` z oceną pogody: [(ocena, trening w tej porze, okno)], planowana pora pierwsza."""
    hours, w = data.forecast(d), config().weather
    if hours is None or d not in data.shifts:
        return []
    kind, now, chosen = engine.day_kind(d, data.shifts), weather.now(), s.get("window")
    yesterday = data.sessions().get(d - timedelta(days=1))
    evening_before = bool(yesterday and (yesterday.get("window") or {}).get("when") != "morning")
    wins = engine.windows(d, data.shifts, data.prefs, evening_before)
    if wins is None:
        if kind in ("d8", "d12"):
            return []                              # nie znamy godzin zmiany, więc nie zgadujemy pory
        wins = [None]
    out = []
    for win in sorted(wins, key=lambda x: (x or {}).get("when") != (chosen or {}).get("when")):
        same = win is None or (chosen or {}).get("when") == win["when"]
        fitted = s if same else engine.refit(s, kind, win)
        if fitted is None:
            continue
        a, b = (win or {}).get("from") or w.day_from, (win or {}).get("to") or w.day_to
        at = lambda hhmm: datetime.fromisoformat(f"{d}T{hhmm}")
        start, end = at(a), at(b)
        if end <= start:                           # sen po północy
            end = at("23:59")
        if d == now.date():
            start = max(start, now.replace(second=0, microsecond=0) + timedelta(minutes=1))
        slot = weather.best_slot(hours, start, end, fitted["total"])
        if slot:
            out.append((slot, fitted, win))
    return out


def _pick(slots: list[tuple]) -> tuple | None:
    """Planowana pora, chyba że druga jest wyraźnie lepsza."""
    if not slots:
        return None
    best = min(slots, key=lambda x: x[0]["cost"])
    return best if best[0]["cost"] + config().weather.switch_cost <= slots[0][0]["cost"] else slots[0]


def _forecast_status(data: _Data, d: date) -> str:
    """ok / off (pauza) / no_place / no_coords / down – żeby karta mówiła, czemu nie ma pogody."""
    if data.mode == "pause":
        return "off"
    p = _place(data, d)
    if not p:
        return "no_place"
    if p["lat"] is None or p["lon"] is None:
        return "no_coords"
    return "ok" if data.forecast(d) is not None else "down"


def _dark(d: date, win: dict | None) -> bool:
    """Bez położenia nie znamy zachodu słońca, więc ostrożnie: w półroczu zimowym szerzej."""
    if not win or not (win["from"] or win["to"]):
        return False
    winter = d.month >= 10 or d.month <= 3
    if win["when"] == "morning":
        return win["from"] < ("07:30" if winter else "05:00")
    return win["when"] == "evening" and (win["to"] or "23:59") > ("16:00" if winter else "20:30")


def _show(data: _Data, d: date, s: dict | None, window: dict | None = None, slot: dict | None = None) -> dict | None:
    """Trening do pokazania: opis i granica tętna liczone teraz, więc zawsze z aktualnym limitem."""
    if not s:
        return None
    if slot:                                       # koniec według treningu po złagodzeniu
        end = datetime.fromisoformat(f"{d}T{slot['from']}") + timedelta(minutes=s["total"])
        slot = {**slot, "to": f"{end:%H:%M}"}
    return {**{k: s[k] for k in ("kind", "name", "total", "run_min", "step")}, "strides": s.get("strides", 0), "text": engine.describe(s),
            "hr_max": engine.hr_ceiling(s["kind"], data.limits["hr_cap"], data.fit["hr_rest"], data.fit["hr_max"]),
            "window": window, "dark": slot["dark"] if slot else _dark(d, window),
            "weather": {k: slot[k] for k in ("from", "to", "level", "notes", "text")} if slot else None}


def _place(data: _Data, d: date) -> dict | None:
    name = (data.weeks.get(engine.monday(d).isoformat()) or {}).get("place")
    return next((p.model_dump() for p in data.prefs.places if p.name == name), None)


def _today(data: _Data, plan: dict | None) -> dict:
    d = data.today
    if data.prefs.mode == "pause":
        status = "alarm" if data.feeling == "alarm" else "pause"
        return {"status": status, "session": None, "planned": None, "eased": [], "why": "", "warnings": [],
                "short": None, "move_to": [], "indoor": False, "move_weather": {}}
    if data.prefs.race and data.prefs.race.date == d:
        race = data.prefs.race
        warnings = ["Sygnały zmęczenia: " + ", ".join(data.yellow) + ". Pobiegnij bez walki o czas albo odpuść."] if data.yellow else []
        if data.legs == "stop":
            warnings = ["Nogi bolą w chodzie: nie startuj. Będą następne biegi."]
        if data.feeling == "bad":
            warnings = ["Przy gorszym samopoczuciu, gorączce albo infekcji nie startuj. Będą następne biegi."]
        return {"status": "race", "session": None, "planned": None, "eased": [], "warnings": warnings, "short": None,
                "why": f"{race.name}. Cel: {metrics.fmt_time(race.distance_km * race.pace_s / 60)}, tempo {engine.pace_text(race.pace_s)}/km. "
                       "Pierwsze 3 km odrobinę wolniej, przyspieszać warto dopiero po połowie. Pij na każdym punkcie.",
                "move_to": [], "indoor": False, "move_weather": {}}
    if plan is None:
        return {"status": "no_schedule", "session": None, "planned": None, "eased": [],
                "why": "Wpisz grafik na ten tydzień, a ułożę plan.", "warnings": [], "short": None, "move_to": [],
                "indoor": False, "move_weather": {}}
    planned, kind = plan["sessions"].get(d.isoformat()), engine.day_kind(d, data.shifts)
    window, slot, changed = planned.get("window") if planned else None, None, None
    basis = planned
    slots = _slots(data, d, planned) if planned else []
    if picked := _pick(slots):
        slot, basis, new_window = picked
        when = lambda w: (w or {}).get("when")
        if when(new_window) != when(window):
            changed = "Inna pora niż w planie: " + ("wtedy będzie lepsza pogoda." if when(slots[0][2]) == when(window)
                                                    else "planowana już minęła.")
        window = new_window
    log = data.logs.get(d)
    ran_today = bool(log and log.run > 0)           # wtedy odpowiedź o nogach dotyczy już następnego biegu
    res = engine.decide(basis, kind, data.yellow, data.feeling, (data.days.get(d.isoformat()) or {}).get("minutes"),
                        data.ladder()["step"], "ok" if ran_today else data.legs)
    done = engine.is_done(res["session"] or planned, log) if planned else ("done" if d in data.trained() else None)
    if not done and ran_today and data.leg_answers.get(d) in ("run", "walk"):
        done = "active"                            # przerwany z powodu bólu: dziś już nie wracamy do biegu
    if done:                                       # po treningu pogoda niczego już nie zmienia
        slot = None
    elif slot is None and res["status"] == "optional" and (free := _pick(_slots(data, d, res["session"]))):
        slot = free[0]
    res = engine.apply_weather(res, slot, data.prefs.indoor)
    if done and res["status"] not in ("alarm", "rest"):
        res["status"] = done
    elif done and not planned:
        res["status"] = done
    if res["indoor"]:
        slot = None
    data.today_done = bool(done)
    if res["status"] == "train" and not res["indoor"]:
        res["session"] = data.dress(d, res["session"], slot)
    data.today_session = res["session"] if res["status"] == "train" else None
    shown, warnings = _show(data, d, res["session"], window, slot), []
    if shown and slot:
        warnings += [n[0].upper() + n[1:] + "." for n in slot["notes"] if not any(n in e for e in res["eased"])]
        if changed and not done:
            warnings.append(changed)
    if res["status"] in ("train", "walk"):
        warnings += data.notes
    place = _place(data, d)
    if shown and res["status"] == "train":
        if shown["dark"] and not res["indoor"]:
            warnings.append("Po zmroku: oświetlona, znana trasa, czołówka i odblaski.")
        if place and place["hilly"] and not res["indoor"]:
            warnings.append("W górach po zmroku nie biegaj w terenie: tylko oświetlona droga, choćby marszem." if shown["dark"]
                            else "W górach pilnuj tętna, nie tempa; pod górę marsz.")
    if log and log.over_cap is not False:
        warnings.append("Dziś tętno przekroczyło limit" + (" (nie wiem, na jak długo)." if log.over_cap is None else "."))
    if res["status"] == "train" and not res["why"]:
        res["why"] = plan["why"] + "."
    active = res["status"] in ("train", "walk")
    options = engine.move_options(plan, d, d, data.context(data.mon)) if planned and not done else {}
    return {**res, "session": shown, "planned": _show(data, d, planned), "warnings": warnings,
            "kind": engine.DAY_LABELS[kind],
            "short": _show(data, d, engine.walk(20)) if active and shown["total"] > 20 else None,
            "move_to": [x.isoformat() for x in sorted(options)],
            "move_weather": {x.isoformat(): _brief(p[0]) for x, s in options.items() if (p := _pick(_slots(data, x, s)))}}


def _race_view(data: _Data, plan: dict | None) -> dict | None:
    """Cel startowy: ile zostało, prognoza z obecnej formy i droga tydzień po tygodniu."""
    race = data.prefs.race
    if race is None or race.date < data.today:
        return None
    goal, vdot = race.distance_km * race.pace_s / 60, data.fit["kpi"].get("vdot")
    predicted = metrics.race_time_from_vdot(vdot, race.distance_km * 1000) if vdot else None
    weeks, active = [], data.mode in ("base", "build")
    if plan and active:
        log = [x for d, x in data.logs.items() if data.mon <= d <= data.today]
        ahead = [s for d, s in plan["sessions"].items() if d > data.today.isoformat() or
                 (d == data.today.isoformat() and data.today not in data.trained())]
        longest = max((x.longest_run for d, x in data.logs.items() if (data.today - d).days <= 30), default=0)
        weeks = engine.outlook(data.mon, race, sum(x.run for x in log) + sum(s["total"] for s in ahead),
                               max([longest, *(s["total"] for s in ahead)]))
        if weeks:                                  # słupek pokazuje najdłuższy bieg tego tygodnia, nie z 30 dni
            weeks[0]["long"] = round(max([x.longest_run for x in log] + [s["total"] for s in ahead], default=0))
    return {"name": race.name, "date": race.date.isoformat(), "days": (race.date - data.today).days,
            "distance_km": race.distance_km, "pace": engine.pace_text(race.pace_s), "goal": metrics.fmt_time(goal),
            "predicted": predicted and metrics.fmt_time(predicted),
            "predicted_pace": predicted and engine.pace_text(predicted * 60 / race.distance_km),
            "gap_pct": predicted and round(100 * (predicted / goal - 1), 1), "active": active,
            "starts": (engine.monday(race.date) - timedelta(days=7 * config().race.weeks)).isoformat(), "weeks": weeks}


def _brief(slot: dict) -> str:
    return f"{slot['text']}; {', '.join(slot['notes'])}" if slot["level"] == "out" else slot["text"]


def _planned_view(data: _Data, d: date, s: dict | None) -> dict | None:
    """Trening z planu na przyszły dzień razem z prognozą (jeśli sięga tak daleko)."""
    s, slot, window = _ahead(data, d, s) if d >= data.today else (s, None, s and s.get("window"))
    return _show(data, d, s, window, slot)


def _ahead(data: _Data, d: date, s: dict | None) -> tuple[dict | None, dict | None, dict | None]:
    """(trening, pogoda, okno) na dziś z planu albo przyszły dzień: po uwzględnieniu nóg, z przebieżkami."""
    if d > data.today:
        s = engine.for_legs(s, data.legs)
    elif data.today_done:                          # po treningu pogoda niczego już nie zmienia
        return s, None, s and s.get("window")
    if picked := s and _pick(_slots(data, d, s)):
        return data.dress(d, picked[1], picked[0]), picked[0], picked[2]
    return data.dress(d, s), None, s and s.get("window")


def _tomorrow(data: _Data, plan: dict | None) -> dict | None:
    """Podgląd jutra. Poniedziałek liczymy na próbę – zapisze się dopiero, gdy tydzień się zacznie."""
    d = data.today + timedelta(days=1)
    if plan is None:
        return None
    if d.weekday() == 0:
        if d.isoformat() not in data.weeks:
            return {"date": d.isoformat(), "session": None, "no_schedule": True}
        planned_today = {data.today} if data.today.isoformat() in plan["sessions"] else set()
        s = engine.plan_week(d, d, data.context(d, planned_today))["sessions"].get(d.isoformat())
    else:
        s = plan["sessions"].get(d.isoformat())
    return {"date": d.isoformat(), "session": _planned_view(data, d, s), "no_schedule": False}


def _week_view(data: _Data, plan: dict | None) -> list[dict]:
    out, trained = [], data.trained()
    for i in range(7):
        d = data.mon + timedelta(days=i)
        s, log = (plan or {"sessions": {}})["sessions"].get(d.isoformat()), data.logs.get(d)
        status = engine.is_done(s, log) if s else ("extra" if d in trained else None)
        if s and not status and log and log.run > 0 and (d < data.today or data.today_done):
            status = "short"
        out.append({"date": d.isoformat(), "kind": engine.DAY_LABELS[engine.day_kind(d, data.shifts)] if d in data.shifts else None,
                    "session": _planned_view(data, d, s),
                    "race": data.prefs.race.name if data.prefs.race and data.prefs.race.date == d else None,
                    "status": status or ("missed" if s and d < data.today else "planned" if s else None),
                    "minutes": {"run": round(log.run), "walk": round(log.walk), "other": round(log.total - log.run - log.walk)} if log else None})
    return out


def _meteo(data: _Data, days: list[dict]) -> dict[str, list[dict]]:
    """Dobowe przebiegi pogody (24 godziny) dla dni z treningiem, który jeszcze przed nami."""
    out = {}
    for x in days:
        d = date.fromisoformat(x["date"])
        if x["session"] and d >= data.today and not (d == data.today and data.today_done) and (hours := data.forecast(d)):
            if rows := weather.day_rows(hours, d):
                out[x["date"]] = rows
    return out


def _runs(data: _Data, plan: dict | None) -> list[tuple[date, dict, dict]]:
    """Biegi do wysłania od dziś: [(dzień, trening w formacie Garmina, trening)]. Wołać po `_today`."""
    options = [(data.today, data.today_session)]
    for day, s in sorted((plan or {"sessions": {}})["sessions"].items()):
        if (d := date.fromisoformat(day)) > data.today:
            options.append((d, _ahead(data, d, s)[0]))
    top = lambda kind: engine.hr_ceiling(kind, data.limits["hr_cap"], data.fit["hr_rest"], data.fit["hr_max"])
    return [(d, garmin_calendar.build(d, s, top("easy"), top(s["kind"]), data.fit["hr_rest"], data.fit["hr_max"]), s)
            for d, s in options if s and s["kind"] != "walk"]


def _done_days(data: _Data) -> set[date]:
    """Dni z wykonanym treningiem. Dziś liczy się dopiero, gdy karta uzna trening za zrobiony."""
    return {d for d in data.trained() if d != data.today} | ({data.today} if data.today_done else set())


def _legs_view(data: _Data) -> dict:
    """Czy pytać o nogi: po biegu bez odpowiedzi, przy dzisiejszej odpowiedzi i dopóki ból nie minął."""
    last = max(data.run_days, default=None)
    waiting = last is not None and (data.today - last).days <= config().legs.ask_days \
        and max(data.leg_answers, default=date.min) < last
    return {"state": data.legs, "trial_max": config().legs.trial_max,
            "ask": data.mode != "pause" and (waiting or data.legs != "ok" or data.today in data.leg_answers)}


def _garmin_view(data: _Data, plan: dict | None) -> dict:
    """Co jest w kalendarzu Garmin od dziś, a co trzeba wysłać, zmienić albo usunąć."""
    runs, have = _runs(data, plan), garmin_calendar.items(data.email)
    diff = garmin_calendar.changes(have, {d: w for d, w, _ in runs}, data.today, _done_days(data))
    state = lambda d: "ok" if d not in diff["send"] else "new" if d not in have else \
        "changed" if have[d]["status"] == "scheduled" else "unfinished"
    return {"key": garmin_calendar.week_key([(d, w) for d, w, _ in runs]) if runs else None,
            "runs": [{"date": d.isoformat(), "name": s["name"], "state": state(d)} for d, _, s in runs],
            "remove": [{"date": d.isoformat(), "name": have[d]["name"]} for d in diff["remove"]],
            "changes": len(diff["send"]) + len(diff["remove"]), "own": len(have)}


def week_to_send(email: str, today: date, key: str) -> tuple[dict[date, dict], set[date]]:
    """(treningi do wysłania, dni z treningiem) – dokładnie to, co użytkownik zobaczył przed kliknięciem."""
    data = _Data(email, today)
    plan = data.plans.get(data.mon.isoformat()) if data.mode != "pause" and data.mon.isoformat() in data.weeks else None
    _today(data, plan)
    runs = _runs(data, plan)
    if not runs or garmin_calendar.week_key([(d, w) for d, w, _ in runs]) != key:
        raise ValueError("Plan zmienił się od otwarcia karty. Sprawdź go i wyślij jeszcze raz.")
    return {d: w for d, w, _ in runs}, _done_days(data)


def state(email: str, today: date) -> dict:
    data = _Data(email, today)
    key, plan = data.mon.isoformat(), None
    if data.mode != "pause" and key in data.weeks:
        plan = data.plans.get(key)
        if plan is None or engine.MODES.index(data.mode) < engine.MODES.index(plan["mode"]):
            plan = _build(data)                  # nowy tydzień albo tryb złagodniał (np. przerwa w bieganiu)
    ladder = data.ladder()
    suggest = None
    if data.prefs.mode == "return" and ladder["completed"]:
        suggest = "Drabina powrotu ukończona. Możesz przejść na tryb Baza."
    mondays = [data.mon + timedelta(days=7 * i) for i in range(WEEKS_AHEAD)]
    card = _today(data, plan)
    days = _week_view(data, plan)
    return {
        "today": today.isoformat(), "settings": data.limits, "fitness": data.fit,
        "prefs": data.prefs.model_dump(mode="json"),
        "mode": {"chosen": data.prefs.mode, "effective": data.mode, "note": data.mode_note, "suggest": suggest},
        "ladder": {**ladder, "steps": len(config().ladder)} if data.mode == "return" else None,
        "answers": data.days.get(today.isoformat()) or {"feeling": None, "minutes": None}, "legs": _legs_view(data),
        "card": card, "garmin": _garmin_view(data, plan), "race": _race_view(data, plan), "tomorrow": _tomorrow(data, plan),
        "week": {"monday": key, "why": plan["why"] if plan else None, "days": days,
                 "load": {"ratio": data.fit["load_ratio"], "low": config().base.ratio_low, "high": config().base.ratio_high}},
        "schedule": [{"monday": m.isoformat(), "week": data.weeks.get(m.isoformat())} for m in mondays],
        "weather": _forecast_status(data, today), "meteo": _meteo(data, days),
        "previous": data.weeks.get((data.mon - timedelta(days=7)).isoformat()),
    }
