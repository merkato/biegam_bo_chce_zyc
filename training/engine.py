"""Reguły planu treningowego – czyste funkcje, bez bazy i sieci.

Zasada nadrzędna: plan tygodnia ustala najwięcej, ile można zrobić; decyzja dnia
(`decide`) może trening tylko złagodzić, skrócić albo zamienić na spacer.
Opis i uzasadnienie reguł: docs/PLAN_TRENINGOWY.md.
"""
from dataclasses import dataclass, field
from datetime import date, timedelta
from itertools import combinations
from statistics import mean

from .schema import Block, Config, Prefs, RaceGoal, config

PLAN_VERSION = 1
RUN_KINDS = frozenset({"runwalk", "easy", "long", "short", "accent", "pace"})
HARD = frozenset({"accent", "pace"})                  # z odcinkami szybszymi niż spokojny bieg
NAMES = {"walk": "Marsz", "runwalk": "Marszobieg", "easy": "Spokojny bieg", "long": "Dłuższy spokojny bieg",
         "short": "Krótki spokojny bieg", "accent": "Bieg z mocniejszym akcentem", "pace": "Bieg z tempem startowym"}
DAY_LABELS = {"free": "dzień wolny", "d8": "zmiana 8 h", "d12": "zmiana 12 h", "pre_night": "przed zmianą nocną",
              "post_night": "po zmianie nocnej", "after_nights": "pierwszy wolny dzień po serii nocnych"}
_DAY_SCORE = {"free": 3, "after_nights": 2.5, "d8": 2, "d12": 1, "pre_night": 0.4}   # brak = nie planujemy


MODES = ("pause", "return", "base", "build")          # od najłagodniejszego


def monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


# --- trening --------------------------------------------------------------------

def session(kind: str, block: Block, step: int | None = None, warmup: int | None = None) -> dict:
    c = config()
    s = {"kind": kind, "step": step, "warmup": c.warmup if warmup is None else warmup, "cooldown": c.cooldown,
         **block.model_dump()}
    return _finish(s)


def _finish(s: dict) -> dict:
    s["total"] = s["warmup"] + s["walk"] + s["easy"] + s["reps"] * (s["run"] + s["rest"]) + s["cooldown"]
    jog = s["rest"] if s["kind"] in HARD else 0
    s["run_min"] = s["easy"] + s["reps"] * (s["run"] + jog)
    s["name"] = f"{NAMES[s['kind']]} {s['total']} min"
    return s


def ladder_session(step: int, warmup: int | None = None) -> dict:
    b = config().ladder[step]
    return session("walk" if b.walk else "easy" if b.easy else "runwalk", b, step, warmup)


def steady(kind: str, total: int, warmup: int | None = None) -> dict:
    """Ciągły bieg o podanym czasie razem z marszem na początku i końcu."""
    c = config()
    w = c.warmup if warmup is None else warmup
    return session(kind, Block(easy=max(1, total - w - c.cooldown)), None, w)


def walk(total: int) -> dict:
    return _finish({"kind": "walk", "step": None, "warmup": 0, "cooldown": 0,
                    **Block(walk=max(0, int(total))).model_dump()})


def easier(s: dict) -> dict:
    """Akcent zamienia się w spokojny bieg o tym samym czasie; reszta bez zmian."""
    return steady("easy", s["total"], s["warmup"]) if s["kind"] in HARD else s


def trim(s: dict, max_total: int) -> dict:
    """Skraca do pełnych powtórzeń. Gdy nie zostaje sensowny bieg – marsz."""
    if s["total"] <= max_total:
        return s
    over = s["total"] - max_total
    if s["kind"] in HARD and s["easy"] - over >= 5:      # najpierw ubywa spokojnej części
        return _finish({**s, "easy": s["easy"] - over})
    s = dict(easier(s))
    if s["kind"] == "walk":
        s["walk"] = max(0, s["walk"] - (s["total"] - max_total))
        s = _finish(s)
        return s if s["total"] <= max_total else walk(max_total)
    if s["reps"]:
        s["reps"] = (max_total - s["warmup"] - s["cooldown"] - s["easy"]) // (s["run"] + s["rest"])
    else:
        s["easy"] = max_total - s["warmup"] - s["cooldown"]
    if s["reps"] < 1 and s["easy"] < 5:
        return walk(max_total)
    return _finish(s)


def with_strides(s: dict) -> dict:
    """Ten sam czas całości, ale pod koniec kilka przebieżek. Nakładka na gotowy trening, nie zapisujemy jej w planie."""
    c = config().strides
    each = (c.run_s + c.rest_s) // 60
    n = min(c.reps, (s["easy"] - c.min_easy) // each)
    if s["kind"] not in ("easy", "long", "short") or s["reps"] or n < 2:
        return s
    return {**s, "easy": s["easy"] - n * each, "strides": n, "name": f"{s['name']} z przebieżkami"}


def pace_text(sec: float) -> str:
    return f"{round(sec) // 60}:{round(sec) % 60:02d}"


def describe(s: dict) -> str:
    parts = [f"{s['warmup']} min marszu"] if s["warmup"] else []
    if s["walk"]:
        parts.append(f"{s['walk']} min żwawego marszu")
    if s["easy"]:
        parts.append(f"{s['easy']} min spokojnego biegu")
    if s.get("strides"):
        c = config().strides
        parts.append(f"{s['strides']} × ({c.run_s} s przebieżki + {c.rest_s} s truchtu lub marszu)")
    if s["reps"]:
        on, off = ("żwawszego biegu", "truchtu") if s["kind"] == "accent" else \
                  (f"w tempie {pace_text(s['pace'])}/km", "truchtu") if s["kind"] == "pace" else ("biegu", "marszu")
        parts.append(f"{s['reps']} × ({s['run']} min {on} + {s['rest']} min {off})")
    if s["cooldown"]:
        parts.append(f"{s['cooldown']} min marszu")
    return " · ".join(parts)


def hr_ceiling(kind: str, cap: int | None, hr_rest: int, hr_max: int) -> int:
    h = config().hr
    top = hr_rest + (h.accent_reserve if kind in HARD else h.easy_reserve) * (hr_max - hr_rest)
    return int(min(top, cap - h.below_cap) if cap else top)


# --- historia ---------------------------------------------------------------------

@dataclass(frozen=True)
class DayLog:
    """Jeden dzień z bazy: minuty aktywności liczonych do obciążenia."""
    date: date
    total: float = 0
    run: float = 0
    longest_run: float = 0
    over_cap: bool | None = False    # None = tętno maks. ponad limit, ale nie wiadomo, jak długo
    walk: float = 0


def is_done(s: dict, log: DayLog | None) -> str | None:
    """„done” = trening zaliczony, None = nie. Bieg zalicza tylko bieg: codzienne spacery go nie zastąpią."""
    if not log:
        return None
    minutes = log.total if s["kind"] == "walk" else log.run
    return "done" if minutes > 0 and minutes >= config().done_share * s["total"] else None


def ladder_state(sessions: dict[date, dict], logs: dict[date, DayLog], bad: set[date], today: date) -> dict:
    """Krok drabiny odtworzony z historii: {step, ok, completed, why}."""
    c = config()
    step = ok = n_bad = 0
    last, completed, why = None, False, "początek planu powrotu"

    def gap(until: date) -> None:
        nonlocal step, ok, n_bad, completed, why
        days = (until - last).days if last else 0
        if days >= c.gap_reset_days:
            step, ok, n_bad, completed, why = 0, 0, 0, False, f"{days} dni bez biegania: zaczynamy od początku"
        elif days >= c.gap_down_days:
            step, ok, n_bad, completed, why = max(0, step - 1), 0, 0, False, f"{days} dni przerwy: krok niżej"

    for d in sorted(set(sessions) | set(logs) | bad):
        if d > today:
            break
        log, s = logs.get(d), sessions.get(d)
        res = is_done(s, log) if s else None
        if res == "done" or (log and log.run > 0):
            gap(d)
            last = d
        if d in bad:
            n_bad += 1
            if n_bad >= c.ladder_bad:
                step, ok, n_bad, completed, why = max(0, step - 1), 0, 0, False, "dwa gorsze dni: krok niżej"
            continue
        if s is None or s.get("step") is None or res != "done":
            continue
        if log.over_cap:
            step, ok, n_bad, completed, why = max(0, step - 1), 0, 0, False, "limit tętna przekroczony: krok niżej"
        elif log.over_cap is False and s["step"] >= step:
            ok += 1
            if ok >= c.ladder_ok:
                if step == len(c.ladder) - 1:
                    completed, why = True, "drabina powrotu ukończona"
                else:
                    step, ok, n_bad, why = step + 1, 0, 0, f"{c.ladder_ok} dobre treningi: krok wyżej"
    gap(today)
    return {"step": step, "ok": ok, "completed": completed, "why": why}


def legs_state(answers: dict[date, str], runs: set[date], today: date) -> str:
    """Nogi: ok / trial (krótki bieg na próbę) / stop (boli w chodzie). `answers`: odpowiedzi z karty.

    Po bólu wracamy do planu dopiero, gdy później był bieg i odpowiedź „nie boli”.
    """
    known = {d: a for d, a in answers.items() if a and d <= today}
    pain = max((d for d, a in known.items() if a != "none"), default=None)
    if pain is None:
        return "ok"
    last = max(known)
    if known[last] == "walk":
        return "stop"
    return "ok" if known[last] == "none" and any(pain < d <= last for d in runs) else "trial"


def for_legs(s: dict | None, legs: str) -> dict | None:
    """Trening z planu przy bólu nóg: bez zmian, skrócony i bez mocniejszych odcinków albo żaden."""
    if s is None or legs == "stop":
        return None
    if legs == "ok":
        return s
    top, out = config().legs.trial_max, easier(s)
    if out["kind"] == "long" and out["total"] > top:            # skrócony nie jest już „dłuższym biegiem”
        out = steady("easy", top, out["warmup"])
    return {**trim(out, top), "window": s.get("window")}


def regular_weeks(logs: dict[date, DayLog], this_monday: date) -> int:
    """Ile ostatnich pełnych tygodni z rzędu miało co najmniej 3 dni z biegiem."""
    n = 0
    while n < 52:
        start = this_monday - timedelta(days=7 * (n + 1))
        if sum(1 for i in range(7) if (x := logs.get(start + timedelta(days=i))) and x.run > 0) < 3:
            break
        n += 1
    return n


def effective_mode(prefs: Prefs, logs: dict[date, DayLog], today: date, cap: int | None,
                   drift: float | None) -> tuple[str, str | None]:
    """Tryb, w którym naprawdę planujemy: może być łagodniejszy niż wybrany, nigdy ostrzejszy."""
    c, mode = config(), prefs.mode
    if mode in ("pause", "return"):
        return mode, None
    recent = sum(1 for d, x in logs.items() if x.run > 0 and 0 <= (today - d).days < 28)
    if recent < c.base.min_runs_28d:
        return "return", f"W ostatnich 28 dniach biegów: {recent}. Najpierw plan powrotu."
    if mode == "build":
        weeks = regular_weeks(logs, monday(today))
        if weeks < c.build.after_weeks:
            return "base", f"Akcent dopiero po {c.build.after_weeks} regularnych tygodniach (jest {weeks})."
        if drift is None or drift >= c.build.max_drift:
            return "base", f"Akcent dopiero przy dryfie tętna poniżej {c.build.max_drift:g}%."
        if cap and not prefs.accent_ok:
            return "base", "Jest limit tętna, a w ustawieniach nie ma zgody na akcent."
    return mode, None


# --- grafik ------------------------------------------------------------------------

def day_kind(d: date, shifts: dict[date, dict]) -> str:
    """Rodzaj dnia dla planu. `shifts`: {data: {"shift", "start", "end"}}, także z poprzedniego tygodnia."""
    night = lambda n: (shifts.get(d - timedelta(days=n)) or {}).get("shift") == "night"
    if night(1):
        return "post_night"
    own = shifts[d]["shift"]
    if own == "night":
        return "pre_night"
    if own == "free" and night(2) and night(3):
        return "after_nights"
    return own


def _min(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:])


def _hhmm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def windows(d: date, shifts: dict[date, dict], prefs: Prefs, evening_before: bool = False) -> list[dict] | None:
    """Okna na trening: [{when, from, to, minutes}] w kolejności ulubionej pory.

    None = brak godzin w ustawieniach, więc pory nie znamy i niczego nie ograniczamy.
    Pusta lista = grafik nie zostawia czasu.
    """
    w, kind, own = config().windows, day_kind(d, shifts), shifts[d]
    if kind in ("free", "after_nights", "post_night"):
        return None
    sleep = _min(prefs.sleep) if prefs.sleep else None
    if sleep is not None and sleep < 12 * 60:       # sen po północy
        sleep += 24 * 60
    if kind == "pre_night":
        end = _min(own["start"]) - w.before_night_min
        return [{"when": "day", "from": None, "to": _hhmm(end), "minutes": None}] if end > 8 * 60 else []
    hours = getattr(prefs, own["shift"])
    if hours is None:
        return None
    out = []
    if prefs.earliest and not evening_before:
        a, b = _min(prefs.earliest), _min(hours.start) - prefs.commute_min - w.shower_min
        slept = (a + 24 * 60 - sleep) / 60 if sleep is not None else None
        if b - a >= 20 and (slept is None or slept >= w.min_sleep_h):
            out.append({"when": "morning", "from": _hhmm(a), "to": _hhmm(b), "minutes": b - a})
    a = _min(hours.end) + prefs.commute_min
    if sleep is None:
        out.append({"when": "evening", "from": _hhmm(min(a, 1439)), "to": None, "minutes": None})
    elif (b := sleep - w.before_sleep_min) - a >= 20:
        out.append({"when": "evening", "from": _hhmm(a), "to": _hhmm(b % 1440), "minutes": b - a})
    return sorted(out, key=lambda x: x["when"] != prefs.prefer)


def _fit(s: dict, kind: str, wins: list[dict] | None) -> tuple[dict, dict | None] | None:
    """Trening dopasowany do dnia: (trening, okno). None = nie ma jak go tu zmieścić."""
    c = config()
    limit = c.day_max[kind] or 10_000
    enough = min(c.min_session, s["total"])
    if kind not in ("free", "d8"):
        s = easier(s)
    if s["kind"] == "long" and kind != "free":
        s = steady("easy", s["total"], s["warmup"])
    if wins is None:
        s = trim(s, limit)
        return (s, None) if s["total"] >= enough else None
    best = None
    for win in wins:
        x = s
        if win["when"] == "morning":                # rano: spokojnie i dłuższy marsz na początek
            x = dict(easier(x))
            if x["step"] is None:                   # w trybie Baza czas całości się nie zmienia (limit +10%)
                x["easy"] = max(1, x["easy"] - (c.warmup_morning - x["warmup"]))
            x["warmup"] = c.warmup_morning
            x = _finish(x)
        x = trim(x, min(limit, win["minutes"] or 10_000))
        if x["total"] >= enough and (best is None or x["run_min"] > best[0]["run_min"]):
            best = (x, win)
    return best


# --- plan tygodnia -------------------------------------------------------------------

@dataclass
class Context:
    """Wszystko, czego potrzebuje układanie tygodnia."""
    mode: str                                   # tryb po effective_mode
    prefs: Prefs
    shifts: dict[date, dict]
    logs: dict[date, DayLog]
    ladder: dict
    trained: set[date] = field(default_factory=set)       # dni z treningiem (wykonanym) przed `start`
    ramp: float | None = None
    ratio: float | None = None                  # stosunek obciążeń (metrics.load_ratio)
    yellow: int = 0                             # liczba żółtych sygnałów przy układaniu
    light: bool = False                         # lżejszy tydzień (co 4.)
    light_weeks: set[date] = field(default_factory=set)   # poniedziałki lżejszych tygodni z zapisanych planów
    hard_ok: bool = False                       # brak limitu tętna albo zgoda na mocniejsze odcinki
    sore: bool = False                          # niedawno bolały nogi: tydzień nie rośnie


def weeks_to_race(race: RaceGoal | None, mon: date) -> int | None:
    """Ile tygodni do tygodnia zawodów (0 = to ten, -1 = pierwszy po). None = plan bez startu."""
    if race is None:
        return None
    k = (monday(race.date) - mon).days // 7
    return k if -1 <= k <= config().race.weeks else None


def race_rest(race: RaceGoal | None) -> set[date]:
    """Dni wokół startu bez treningu, razem z dniem zawodów."""
    r = config().race
    return {race.date + timedelta(days=i) for i in range(-r.rest_before, r.rest_after + 1)} if race else set()


def loose_week(mon: date, shifts: dict[date, dict]) -> bool:
    """Luźny grafik: dużo dni wolnych, żadnej nocnej (także w niedzielę przed) i najwyżej jedna zmiana 12 h."""
    own = [(shifts.get(mon + timedelta(days=i)) or {}).get("shift") for i in range(-1, 7)]
    return "night" not in own and own[1:].count("free") >= config().base.loose_free_days and own[1:].count("d12") <= 1


def race_size(k: int, ref: float, longest: float, factor: float) -> tuple[int, int, bool]:
    """(minuty tygodnia, najdłuższy bieg, czy lżejszy) na `k` tygodni przed startem. Tylko k >= 1."""
    c, r = config(), config().race
    easy = r.taper.get(k) or (c.base.light_factor if k in r.light else None)
    target = int(min(ref * (easy or factor), r.week_max))
    long = longest * (r.long_taper.get(k, 1.0) if easy else min(factor, c.base.growth))
    return target, int(min(long, c.base.long_max, target * r.long_share)), easy is not None


def outlook(mon: date, race: RaceGoal, minutes: float, longest: float) -> list[dict]:
    """Droga do startu, jeśli wszystko pójdzie zgodnie z planem: od bieżącego tygodnia (`minutes`, `longest`)."""
    c = config()
    k = weeks_to_race(race, mon)
    if k is None or k < 0:
        return []
    out = [{"monday": mon.isoformat(), "left": k, "minutes": round(minutes), "long": round(longest), "light": False}]
    ref, longs = minutes, [longest]
    for n in range(k - 1, 0, -1):
        target, long, easy = race_size(n, ref, max(longs[-4:]), c.base.growth)
        ref = ref if easy else target
        longs.append(long)
        out.append({"monday": (mon + timedelta(days=7 * (k - n))).isoformat(), "left": n, "minutes": target, "long": long, "light": easy})
    if k:
        out.append({"monday": monday(race.date).isoformat(), "left": 0, "minutes": sum(c.race.last_week), "long": 0, "light": True})
    return out


def _templates(ctx: Context, mon: date) -> tuple[list[dict], str, bool]:
    """Treningi na pełny tydzień od najważniejszego + powód + czy tydzień jest lżejszy."""
    c = config()
    if ctx.mode == "return":
        n = ctx.ladder["step"]
        return [ladder_session(n)] * 3, f"Krok {n + 1} z {len(c.ladder)} powrotu ({ctx.ladder['why']})", False
    b, r, race, k = c.base, c.race, ctx.prefs.race, weeks_to_race(ctx.prefs.race, mon)
    if k == 0:
        return [steady("easy", m) for m in r.last_week], "Tydzień startu: krótko i lekko, świeżość jest teraz ważniejsza niż trening", True
    if k == -1:
        return [steady("easy", m) for m in r.recovery], "Regeneracja po starcie", True
    by_week = [[x.run for j in range(7) if (x := ctx.logs.get(mon - timedelta(days=7 * i - j))) and x.run > 0]
               for i in range(1, 7)]
    # Pojedynczy bieg w tygodniu to przerwa, a nie zwykły tydzień – zaniżałby średnią po powrocie.
    weeks = [sum(w) for w in by_week if len(w) >= b.min_week_runs] or [sum(w) for w in by_week if w]
    avg = mean(weeks[:3]) if weeks else 0
    longest = max((x.longest_run for d, x in ctx.logs.items() if 0 < (mon - d).days <= 30), default=0)
    # Mały stosunek po tygodniu bez biegania to przerwa, a nie rezerwa: wtedy bez przyspieszania.
    steady_on = len(by_week[0]) >= b.min_week_runs and not ctx.yellow
    catch_up = steady_on and ctx.ratio is not None and ctx.ratio < b.ratio_low
    loose = loose_week(mon, ctx.shifts)
    ratio = "" if ctx.ratio is None else f"{ctx.ratio:.2f}".replace(".", ",")
    light = ctx.light if k is None or k > max(r.light) + b.light_every - 1 else k in r.light or k in r.taper
    if light and k in r.taper:
        factor, why = r.taper[k], f"odciążenie przed startem, zostało tygodni: {k}"
    elif light:
        factor, why = b.light_factor, "lżejszy tydzień, co czwarty"
    elif ctx.sore:
        factor, why = 1.0, "bez zwiększania: niedawno bolały nogi"
    elif ctx.ramp is not None and ctx.ramp > b.max_ramp:
        factor, why = 1.0, "bez zwiększania: obciążenie rośnie za szybko"
    elif ctx.ratio is not None and ctx.ratio > b.ratio_high:
        factor, why = 1.0, f"bez zwiększania: stosunek obciążeń {ratio}"
    elif catch_up:
        factor, why = b.growth_catch_up, f"do 15% więcej niż średnio ostatnio, bo stosunek obciążeń to {ratio}"
    elif loose and steady_on and (ctx.ratio is None or ctx.ratio <= b.ratio_loose):
        factor, why = b.growth_catch_up, "do 15% więcej niż średnio ostatnio, bo masz luźny grafik"
    elif k is not None and len(by_week[0]) < b.min_week_runs:
        factor, why = 1.0, "bez zwiększania po tygodniu prawie bez biegania"
    else:
        factor, why = b.growth, "najwyżej 10% więcej niż średnio ostatnio"
    target = int(avg * factor)
    long, share = int(min(longest * (1.0 if factor < b.growth else b.growth), b.long_max)), b.long_share
    if k is not None:                               # odniesieniem jest ostatni pełny tydzień, a nie średnia z lżejszymi
        full = next((sum(w) for i, w in enumerate(by_week, 1)
                     if len(w) >= b.min_week_runs and mon - timedelta(days=7 * i) not in ctx.light_weeks), avg)
        target, long, _ = race_size(k, max(avg, min(full, r.spike * avg)), longest, 1.0 if light else factor)
        if light and not (k in r.taper or k in r.light):
            target, long = int(target * b.light_factor), int(long * b.light_factor)
        share, why = r.long_share, why.replace("średnio ostatnio", "w ostatnim pełnym tygodniu")
    n = 3
    while n > 1 and target / n < c.min_session:
        n -= 1
    long = min(long, max(int(target * share), target // n))
    fourth = (ctx.prefs.max_sessions == 4 and n == 3 and (not light or k in r.taper) and not ctx.yellow and not ctx.sore
              and regular_weeks(ctx.logs, mon) >= (b.fourth_after_loose if loose else b.fourth_after_weeks)
              and not any((ctx.shifts.get(mon + timedelta(days=i)) or {}).get("shift") == "night" for i in range(-1, 7)))
    if n > 1:
        long = min(long, target - (n - 1) * c.min_session)
    left, extra = target - long, []
    if fourth:
        short = min(b.fourth_max, max(b.fourth_min, target // 6), long)
        if (left - short) / 2 >= b.fourth_rest_min:
            extra, left = [steady("short", short)], left - short
    out = [steady("long", long)]
    if n > 1:
        rest = min(long, left // (n - 1))
        out += [steady("easy", rest) for _ in range(n - 1)]
        a, p = c.build.accent, r.pace.get(k)
        if p and ctx.hard_ok and not ctx.yellow and not ctx.sore and all(len(w) >= b.min_week_runs for w in by_week[:r.pace_after_weeks]):
            fits = [m for m in range(p.reps, 0, -1) if rest >= c.warmup + c.cooldown + m * (p.run + p.rest) + 5]
            if fits:
                easy = rest - c.warmup - c.cooldown - fits[0] * (p.run + p.rest)
                out[1] = {**session("pace", p.model_copy(update={"easy": easy, "reps": fits[0]})), "pace": race.pace_s}
        elif k is None and ctx.mode == "build" and not light and not ctx.sore and rest >= c.warmup + c.cooldown + a.reps * (a.run + a.rest) + 5:
            easy = rest - c.warmup - c.cooldown - a.reps * (a.run + a.rest)
            out[1] = session("accent", a.model_copy(update={"easy": easy}))
    return out + extra, f"Cel tygodnia ok. {target} min ({why})", light


def _spaced(days: tuple[date, ...], others: set[date], pair_ok: bool) -> bool:
    """Między treningami dzień przerwy; przy 4 treningach dopuszczamy jedną parę, nigdy z `others`."""
    if any(abs((d - o).days) < 2 for d in days for o in others):
        return False
    return sum(1 for a, b in zip(days, days[1:]) if (b - a).days < 2) <= (1 if pair_ok else 0)


def _assign(days: tuple[date, ...], items: list[dict], kinds: dict[date, str], ctx: Context) -> dict[date, tuple] | None:
    """Przypisuje treningi do dni: najdłuższy do wolnego, krótki do pary dzień po dniu."""
    left, out, given = list(days), {}, {}
    pair = next(((a, b) for a, b in zip(days, days[1:]) if (b - a).days < 2), ())
    order = sorted(items, key=lambda s: {"long": 0, "accent": 1, "pace": 1, "short": 2}.get(s["kind"], 3))
    for s in order[:len(days)] if not pair else order:
        ok = {"long": ("free",), "accent": ("free", "d8"), "pace": ("free", "d8")}.get(s["kind"])
        pool = [d for d in left if (not ok or kinds[d] in ok) and not (pair and s["kind"] in ("long", *HARD) and d in pair)]
        if s["kind"] == "short" and pair:
            pool = [d for d in left if d in pair]
        if not pool:
            if pair:
                return None
            pool = left
        # najdłuższy jak najpóźniej w tygodniu; reszta: najpierw dni z największym zapasem czasu
        d = max(pool, key=lambda x: (_DAY_SCORE[kinds[x]], x.toordinal() * (1 if s["kind"] == "long" else -1)))
        fit = _fit(s, kinds[d], windows(d, ctx.shifts, ctx.prefs))
        if fit is None:
            return None
        out[d], given[d] = fit, s
        left.remove(d)
    if pair:                                        # po treningu wieczorem nie ma treningu rano
        a, b = pair
        when = lambda d: (out[d][1] or {}).get("when")
        if when(b) == "morning" and when(a) != "morning":
            fit = _fit(given[b], kinds[b], windows(b, ctx.shifts, ctx.prefs, evening_before=True))
            if fit is None:
                return None
            out[b] = fit
    return out


def plan_week(mon: date, start: date, ctx: Context) -> dict:
    """Plan od `start` do niedzieli. Dni wcześniejsze dokłada wywołujący (są już historią)."""
    week = [mon + timedelta(days=i) for i in range(7)]
    kinds = {d: day_kind(d, ctx.shifts) for d in week}
    items, why, light = _templates(ctx, mon)
    blocked = race_rest(ctx.prefs.race)
    done = {d for d in ctx.trained if mon <= d < start or d == start}
    for d in sorted(done):                          # wykonane: skreślamy najdłuższy, jeśli już był, albo ostatni z listy
        if items:
            was_long = items[0]["kind"] == "long" and (x := ctx.logs.get(d)) and x.longest_run >= 0.9 * items[0]["total"]
            items.pop(0 if was_long else -1)
    n = len(items)
    free = [d for d in week if d >= start and d not in ctx.trained | blocked and kinds[d] in _DAY_SCORE]
    best, best_score = {}, None
    for size in range(min(n, len(free)), 0, -1):
        pair_ok = size == 4
        for days in combinations(free, size):
            if not _spaced(days, ctx.trained, pair_ok):
                continue
            got = _assign(days, items[:size], kinds, ctx)
            if got is None:
                continue
            gaps = [(b - a).days for a, b in zip(days, days[1:])]
            has_long = any(s["kind"] == "long" for s, _ in got.values())
            score = (sum(_DAY_SCORE[kinds[d]] for d in days) + (1 if has_long else 0),
                     sum(s["run_min"] for s, _ in got.values()), min(gaps, default=7), -days[0].toordinal())
            if best_score is None or score > best_score:
                best, best_score = got, score
        if best:
            break
    sessions = {d.isoformat(): {**s, "window": win} for d, (s, win) in sorted(best.items())}
    if n and len(sessions) < n:
        why += f". Grafik mieści {len(sessions) + len(done)} z {len(items) + len(done)} treningów i to wystarczy"
    return {"v": PLAN_VERSION, "monday": mon.isoformat(), "mode": ctx.mode, "light": light, "why": why,
            "sessions": sessions}


def move_options(plan: dict, day: date, today: date, ctx: Context) -> dict[date, dict]:
    """Dni tego tygodnia, na które można przełożyć trening z `day` (z treningiem po dopasowaniu)."""
    s = plan["sessions"].get(day.isoformat())
    if not s:
        return {}
    base = {k: v for k, v in s.items() if k != "window"}
    others = {date.fromisoformat(x) for x in plan["sessions"] if x != day.isoformat()} | ctx.trained
    out, mon, blocked = {}, monday(day), race_rest(ctx.prefs.race)
    for i in range(7):
        d = mon + timedelta(days=i)
        if d <= today or d == day or d in others | blocked or not _spaced((d,), others, False):
            continue
        kind = day_kind(d, ctx.shifts)
        fit = _fit(base, kind, windows(d, ctx.shifts, ctx.prefs)) if kind in _DAY_SCORE else None
        if fit and fit[0]["total"] <= s["total"] and fit[0]["run_min"] <= s["run_min"]:
            out[d] = {**fit[0], "window": fit[1]}
    return out


def refit(s: dict, kind: str, win: dict) -> dict | None:
    """Ten sam trening w innym oknie tego dnia, nigdy dłuższy. None = nie mieści się."""
    base = {k: v for k, v in s.items() if k != "window"}
    fit = _fit(base, kind, [win])
    if fit is None:
        return None
    out = trim(fit[0], s["total"])
    return out if out["run_min"] <= s["run_min"] else None


# --- decyzja na dziś ------------------------------------------------------------------

def signals(fit: dict, feeling: str | None, today: date) -> tuple[list[str], list[str]]:
    """(żółte sygnały, uwagi o brakach). Brak danych to nie zielone światło, ale i nie alarm."""
    c, kpi, last = config().signals, fit["kpi"], fit["last"]
    fresh = lambda k: last.get(k) and (today - date.fromisoformat(last[k])).days <= c.fresh_days
    yellow, notes = [], []
    if not fresh("rhr"):
        notes.append("Brak świeżego tętna spoczynkowego – oceń samopoczucie.")
    elif kpi.get("rhr_alert"):
        yellow.append("tętno spoczynkowe od 3 dni wyraźnie ponad normę")
    h = fit["hrv"]
    if not fresh("hrv") or h["hrv_7d"] is None or h["hrv_lower"] is None:
        notes.append("Brak świeżego HRV – oceń samopoczucie.")
    elif h["hrv_7d"] < h["hrv_lower"]:
        yellow.append("HRV poniżej Twojej normy")
    if kpi.get("tsb") is not None and kpi["tsb"] < c.tsb_low:
        yellow.append(f"duże zmęczenie z ostatnich dni (TSB {kpi['tsb']:g})")
    if feeling == "soso":
        yellow.append("samopoczucie „tak sobie”")
    return yellow, notes


def decide(planned: dict | None, kind: str, yellow: list[str], feeling: str | None = None,
           minutes: int | None = None, step: int | None = None, legs: str = "ok") -> dict:
    """Co dziś zrobić: {status, session, eased, why}. Nigdy więcej niż w planie.

    status: alarm / rest / optional (dobrowolny spacer) / walk (zamiast treningu) / train.
    `step` = krok drabiny liczony dzisiaj; niższy niż w planie obniża trening.
    """
    c = config()
    out = lambda status, s=None, eased=(), why="": {"status": status, "session": s, "eased": list(eased), "why": why}
    if feeling == "alarm":
        return out("alarm", why="Zgłoszone niepokojące objawy.")
    if feeling == "bad":
        return out("rest", why="Gorsze samopoczucie: dziś odpoczynek. Nic nie trzeba odrabiać.")
    if legs == "stop":
        return out("rest", why="Nogi bolą także w chodzie: przerwa od biegania. Gdy ból minie, zaznacz „Nie”. "
                               "Gdy jest punktowy, nocny albo nie mija po kilku dniach, idź do lekarza.")
    if planned is not None and minutes is not None and minutes < 10:
        return out("rest", why="Dziś nie ma czasu na trening. Możesz go przełożyć albo odpuścić bez odrabiania.")
    cap = min(c.signals.walk_max, minutes if minutes is not None else 10_000)
    if planned is None:
        if kind == "d12" and len(yellow) < 2 and cap >= 10:
            return out("optional", walk(cap), why="Dziś bez treningu. Po długiej zmianie możesz przejść się dla oczyszczenia głowy – bez zobowiązań.")
        return out("rest", why="Dziś w planie jest odpoczynek. To też część treningu.")
    if kind == "post_night":
        return out("walk", walk(min(cap, planned["total"])), ["po zmianie nocnej najpierw sen, potem najwyżej spokojny marsz"],
                   "Zejście ze zmiany nocnej.")
    if len(yellow) >= 2:
        return out("walk", walk(min(cap, int(c.signals.yellow_factor * planned["total"]))), yellow, "Kilka sygnałów zmęczenia naraz: spacer albo odpoczynek.")
    s, eased = {k: v for k, v in planned.items() if k != "window"}, []

    def ease(new: dict, reason: str) -> None:
        nonlocal s
        if new["total"] < s["total"] or new["run_min"] < s["run_min"] or new["kind"] != s["kind"]:
            eased.append(f"{reason} (było: {s['name'].lower()})")
        s = new

    if s["step"] is not None and step is not None and step < s["step"]:
        lower = trim(ladder_session(step, s["warmup"]), s["total"])
        if lower["run_min"] <= s["run_min"]:
            ease(lower, "krok niżej w planie powrotu")
    if legs == "trial":
        ease({k: v for k, v in for_legs(s, legs).items() if k != "window"}, "próba po bólu nóg")
    if yellow:
        ease(trim(easier(s), int(c.signals.yellow_factor * s["total"])), f"skrócone, bo {yellow[0]}")
    if minutes is not None and minutes < s["total"]:
        ease(trim(s, minutes) if minutes >= c.min_session else walk(minutes), f"masz dziś {minutes} min")
    limit = c.day_max[kind]
    if limit and s["total"] > limit:
        ease(trim(s, limit), DAY_LABELS[kind])
    if s["kind"] == "walk" and planned["kind"] != "walk":
        return out("walk", s, eased, "Dziś zamiast biegu wystarczy marsz.")
    return out("train", s, eased)


def apply_weather(res: dict, slot: dict | None, indoor: bool) -> dict:
    """Łagodzi decyzję dnia według najlepszej pory (`weather.best_slot`). Bez prognozy nic nie zmienia."""
    if slot is None or res["session"] is None or res["status"] not in ("train", "walk", "optional"):
        return {**res, "indoor": False}
    s, eased, note = res["session"], list(res["eased"]), ", ".join(slot["notes"])
    if slot["level"] == "out":
        if indoor:
            return {**res, "indoor": True, "session": easier(s), "eased": eased + [f"pod dachem zamiast na zewnątrz: {note}"]}
        return {**res, "status": "rest", "session": None, "indoor": False,
                "why": f"Pogoda nie pozwala wyjść: {note}. Przełóż trening albo odpocznij."}
    new = easier(s) if slot["easy"] else s
    if slot["level"] == "ease":
        new = trim(new, int(config().weather.ease_factor * s["total"]))
    if new["total"] < s["total"] or new["run_min"] < s["run_min"] or new["kind"] != s["kind"]:
        eased.append(f"pogoda: {note} (było: {s['name'].lower()})")
    return {**res, "session": new, "eased": eased, "indoor": False}
