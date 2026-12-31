"""Reguły planu treningowego: zasady bezpieczeństwa na losowych danych i drabina powrotu."""
import random
from datetime import date, timedelta

import pytest

from training import engine as E
from training.schema import Prefs, RaceGoal, Week, config

MON = date(2027, 1, 4)
HOURS = dict(d8={"start": "08:00", "end": "16:00"}, d12={"start": "08:00", "end": "20:00"},
             sleep="23:00", earliest="06:00", commute_min=15)
day = lambda n: MON + timedelta(days=n)
shift = lambda s: {"shift": s, "start": "20:00" if s == "night" else None, "end": "06:00" if s == "night" else None}
FREE = {day(i): shift("free") for i in range(-7, 14)}


BUSY = {day(i): shift("d8") for i in range(4)}            # zwykły tydzień: 4 zmiany, 3 dni wolne


def runs(minutes=40, weeks=10, per_week=(0, 2, 4), long=60):
    """Regularne biegi przed MON."""
    out = {}
    for w in range(1, weeks + 1):
        for i, wd in enumerate(per_week):
            m = long if i == len(per_week) - 1 else minutes
            d = MON - timedelta(days=7 * w) + timedelta(days=wd)
            out[d] = E.DayLog(d, m, m, m)
    return out


def ctx(mode="return", shifts=None, logs=None, step=0, prefs=None, **kw):
    logs = logs or {}
    return E.Context(mode=mode, prefs=prefs or Prefs(mode=mode, **HOURS), shifts={**FREE, **(shifts or {})}, logs=logs,
                     ladder={"step": step, "ok": 0, "completed": False, "why": "test"},
                     trained={d for d, x in logs.items() if x.run > 0}, **kw)


def random_ctx(r: random.Random) -> E.Context:
    shifts = {day(i): shift(r.choice(["free", "free", "d8", "d8", "d12", "night"])) for i in range(-7, 7)}
    mode = r.choice(["return", "base", "build"])
    logs = runs(r.randint(20, 70), r.randint(1, 10), r.choice([(0, 2, 4), (1, 3, 5), (1, 4, 6)]), r.randint(25, 110)) \
        if mode != "return" or r.random() < .5 else {}
    prefs = Prefs(mode=mode, max_sessions=r.choice([3, 4]), prefer=r.choice(["morning", "evening"]),
                  **(HOURS if r.random() < .8 else {}))
    return ctx(mode, shifts, logs, r.randint(0, 7), prefs, ramp=r.choice([None, 2, 9]), ratio=r.choice([None, .8, 1.1, 1.5]), yellow=r.choice([0, 0, 1]),
               light=mode != "return" and r.random() < .3)


@pytest.mark.parametrize("seed", range(8))
def test_week_rules_hold_for_random_schedules(seed):
    r = random.Random(seed)
    for _ in range(40):
        c = random_ctx(r)
        plan = E.plan_week(MON, MON, c)
        days = sorted(map(date.fromisoformat, plan["sessions"]))
        assert plan["why"] and len(days) <= (4 if c.prefs.max_sessions == 4 else 3)
        every = sorted(set(days) | {d for d in c.trained if d >= MON - timedelta(days=2)})
        close = [(a, b) for a, b in zip(every, every[1:]) if (b - a).days < 2]
        assert len(close) <= (1 if len(days) == 4 else 0)
        for a, b in close:                                      # para dzień po dniu: jeden krótki, drugi zwykły
            assert a >= MON
            assert {"short"} < {plan["sessions"][str(x)]["kind"] for x in (a, b)} <= {"short", "easy"}
        longest = max((x.longest_run for d, x in c.logs.items() if (MON - d).days <= 30), default=0)
        for d in days:
            s, kind = plan["sessions"][str(d)], E.day_kind(d, c.shifts)
            assert kind != "post_night"
            if kind != "free":
                assert s["kind"] != "long"
            if kind not in ("free", "d8"):
                assert s["kind"] != "accent"
            if (top := config().day_max[kind]):
                assert s["total"] <= top
            if c.mode != "return":
                assert s["total"] <= 1.1 * longest
            if (w := s["window"]) and w["minutes"]:
                assert s["total"] <= w["minutes"]
                if w["when"] == "morning":
                    assert w["to"] == "07:15" and s["kind"] != "accent" and s["warmup"] == config().warmup_morning
                else:
                    assert w["to"] == "21:30"
        if c.mode != "return":                                  # tydzień najwyżej +10% średniej (+15% przy małym obciążeniu lub luźnym grafiku)
            loose = E.loose_week(MON, c.shifts) and (c.ratio or 0) <= 1.2
            top = 1.15 if (c.ratio == .8 or loose) and not c.yellow else 1.1
            weeks = [sum(x.run for d, x in c.logs.items() if E.monday(d) == MON - timedelta(days=7 * i)) for i in (1, 2, 3)]
            weeks = [w for w in weeks if w]
            assert sum(s["total"] for s in plan["sessions"].values()) <= top * sum(weeks) / len(weeks) + 1e-6


@pytest.mark.parametrize("seed", range(4))
def test_decision_never_exceeds_plan(seed):
    r = random.Random(100 + seed)
    signals = ["tętno", "HRV", "TSB"]
    for _ in range(60):
        c = random_ctx(r)
        for d, s in E.plan_week(MON, MON, c)["sessions"].items():
            for _ in range(6):
                feeling, minutes = r.choice([None, "good", "soso", "bad", "alarm"]), r.choice([None, 0, 5, 15, 25, 90])
                yellow = r.sample(signals, r.randint(0, 3))
                kind = r.choice(list(config().day_max))
                res = E.decide(s, kind, yellow, feeling, minutes, r.choice([None, 0, 3, 7]))
                got = res["session"]
                assert res["why"] or res["status"] == "train"      # przy zwykłym treningu powodem jest plan tygodnia
                if feeling in ("bad", "alarm") or (minutes is not None and minutes < 10):
                    assert got is None
                    continue
                assert got["total"] <= s["total"] and got["run_min"] <= s["run_min"]
                assert minutes is None or got["total"] <= minutes
                assert E.hr_ceiling(got["kind"], 140, 50, 180) <= E.hr_ceiling(s["kind"], 140, 50, 180)
                if kind == "post_night" or len(yellow) >= 2:
                    assert got["run_min"] == 0 and got["total"] <= 30
                if (got["total"], got["run_min"]) != (s["total"], s["run_min"]):
                    assert res["eased"]


def test_more_warning_signals_never_mean_more_work():
    for step in range(8):
        s = E.ladder_session(step)
        totals = [E.decide(s, "free", ["a", "b", "c"][:n])["session"] for n in range(4)]
        for a, b in zip(totals, totals[1:]):
            assert b["run_min"] <= a["run_min"]
            if a["kind"] == b["kind"]:                  # sam marsz może trwać chwilę dłużej niż marszobieg
                assert b["total"] <= a["total"]


@pytest.mark.parametrize("cap", [100, 130, 150, 200])
def test_hr_ceiling_never_above_cap_minus_5(cap):
    for kind in E.NAMES:
        for hr_max in (150, 176, 200):
            assert E.hr_ceiling(kind, cap, 50, hr_max) <= cap - 5


# --- drabina --------------------------------------------------------------------

def history(steps, start=MON, every=2, over=False, run=True):
    sessions, logs = {}, {}
    for i, k in enumerate(steps):
        d, s = start + timedelta(days=i * every), E.ladder_session(k)
        sessions[d] = s
        logs[d] = E.DayLog(d, s["total"], s["total"] if run and k else 0, 0, over)
    return sessions, logs, max(sessions)


def test_three_good_sessions_move_one_step_up():
    s, l, last = history([0, 0, 0])
    assert E.ladder_state(s, l, set(), last)["step"] == 1
    s, l, last = history([0, 0, 0, 1, 1])
    st = E.ladder_state(s, l, set(), last)
    assert (st["step"], st["ok"]) == (1, 2)


def test_walking_instead_of_running_does_not_move_up():
    s, l, last = history([0, 0, 0, 1, 1, 1], run=False)
    assert E.ladder_state(s, l, set(), last)["step"] == 1
    assert E.is_done(s[last], l[last]) is None                 # sam marsz nie zalicza biegu


def test_over_cap_and_bad_days_move_down_unknown_does_not():
    s, l, last = history([0, 0, 0, 1, 1, 1])
    after = last + timedelta(days=2)
    s[after] = E.ladder_session(2)
    over = lambda v: {**l, after: E.DayLog(after, 40, 40, 40, v)}
    assert E.ladder_state(s, over(True), set(), after)["step"] == 1
    st = E.ladder_state(s, over(None), set(), after)
    assert (st["step"], st["ok"]) == (2, 0)
    bad = {last + timedelta(days=1), last + timedelta(days=3)}
    assert E.ladder_state(s, l, bad, last + timedelta(days=3))["step"] == 1


@pytest.mark.parametrize("gap, step", [(9, 2), (10, 1), (27, 1), (28, 0)])
def test_break_lowers_step(gap, step):
    s, l, last = history([0, 0, 0, 1, 1, 1])
    assert E.ladder_state(s, l, set(), last + timedelta(days=gap))["step"] == step


def test_whole_ladder_completes():
    s, l, last = history([k for k in range(8) for _ in range(3)])
    st = E.ladder_state(s, l, set(), last)
    assert st["step"] == 7 and st["completed"]


# --- tryby, grafik, okna -----------------------------------------------------------

def test_mode_can_only_be_softened():
    build = Prefs(mode="build")
    assert E.effective_mode(Prefs(), runs(), MON, None, 2)[0] == "pause"
    assert E.effective_mode(build, {}, MON, None, 2)[0] == "return"
    assert E.effective_mode(build, runs(weeks=4), MON, None, 2)[0] == "base"
    assert E.effective_mode(build, runs(), MON, None, 6)[0] == "base"
    assert E.effective_mode(build, runs(), MON, None, None)[0] == "base"
    assert E.effective_mode(build, runs(), MON, 150, 2)[0] == "base"
    assert E.effective_mode(build, runs(), MON, None, 2) == ("build", None)
    assert E.effective_mode(Prefs(mode="build", accent_ok=True), runs(), MON, 150, 2)[0] == "build"


def test_long_run_goes_to_free_day_and_accent_appears_in_build():
    shifts = {day(i): shift("d8") for i in range(5)}
    kinds = {d: s["kind"] for d, s in E.plan_week(MON, MON, ctx("build", shifts, runs(60, long=80)))["sessions"].items()}
    assert "accent" in kinds.values()
    assert [date.fromisoformat(d).weekday() for d, k in kinds.items() if k == "long"][0] >= 5


def test_fourth_session_needs_permission_and_four_regular_weeks():
    n = lambda k, w, **kw: len(E.plan_week(MON, MON, ctx("base", {**BUSY, **kw.pop("shifts", {})}, runs(45, weeks=w),
                                                        prefs=Prefs(mode="base", max_sessions=k), **kw))["sessions"])
    assert (n(3, 10), n(4, 3), n(4, 10)) == (3, 3, 4)
    assert n(4, 10, light=True) == n(4, 10, yellow=1) == 3
    assert n(4, 10, shifts={day(2): shift("night")}) == 3


def test_week_with_single_run_does_not_lower_target():
    log = lambda n, m: (day(n), E.DayLog(day(n), m, m, m))
    logs = dict([log(-2, 70), log(-5, 30), log(-7, 50), log(-12, 30), log(-13, 45), log(-23, 20)])
    total = lambda x: sum(s["total"] for s in E.plan_week(MON, MON, ctx("base", BUSY, logs=x))["sessions"].values())
    alone = {d: x for d, x in logs.items() if d != day(-23)}
    assert total(logs) == total(alone)
    assert 0.9 * 1.1 * (150 + 75) / 2 <= total(logs) <= 1.1 * (150 + 75) / 2
    single = dict([log(-3, 40), log(-10, 40)])                       # same pojedyncze biegi: liczymy z nich
    assert 0 < total(single) <= 44


def test_load_ratio_steers_weekly_growth():
    def week(logs=None, **kw):
        plan = E.plan_week(MON, MON, ctx("base", BUSY, logs=runs() if logs is None else logs, **kw))
        return sum(s["total"] for s in plan["sessions"].values()), plan["why"]
    usual, why = week()                                               # zwykle 40 + 40 + 60 = 140 min
    assert usual == week(ratio=1.1)[0] == week(ratio=1.0)[0] == week(ratio=1.3)[0] and 150 <= usual <= 154
    more, why = week(ratio=.84)
    assert usual < more <= 161 and "0,84" in why
    same, why = week(ratio=1.35)
    assert same <= 140 and "1,35" in why
    assert week(ratio=.84, yellow=1)[0] == usual                      # przy zmęczeniu bez przyspieszania
    assert week(ratio=.84, ramp=9)[0] == same
    assert week(ratio=.84, light=True)[0] < same
    longest = max(s["total"] for s in E.plan_week(MON, MON, ctx("base", logs=runs(), ratio=.84))["sessions"].values())
    assert longest <= 66                                              # najdłuższy bieg nadal najwyżej +10%
    rested = {d: x for d, x in runs().items() if d < day(-7)}         # tydzień bez biegania to przerwa
    assert week(rested, ratio=.1)[0] == week(rested)[0]


def test_loose_schedule_allows_more():
    def week(shifts, logs=None, k=3, **kw):
        c = ctx("base", shifts, logs or runs(45, weeks=2), prefs=Prefs(mode="base", max_sessions=k), **kw)
        s = E.plan_week(MON, MON, c)["sessions"].values()
        return len(s), sum(x["total"] for x in s)
    assert week(BUSY)[1] < week({})[1] <= 1.15 * 150
    assert week(BUSY, k=4)[0] == 3 and week({}, k=4)[0] == 4                     # czwarty trening już po 2 tygodniach
    busy = week(BUSY)[1]
    assert week({}, ratio=1.25)[1] == week({}, ramp=2, ratio=1.21)[1] == busy    # obciążenie już wysokie
    assert week({}, yellow=1)[1] == busy
    assert week({}, ramp=9)[1] < busy
    for bad in ({day(-1): shift("night")}, {day(1): shift("d12"), day(3): shift("d12")}):
        assert not E.loose_week(MON, {**FREE, **bad})


# --- cel startowy -------------------------------------------------------------------

RACE = RaceGoal(name="Bieg", date=day(69), distance_km=21.0975, pace_s=385)


def road(weeks=11, pattern=("d8", "d8", "d12", "d8", "free", "free", "free"), n=4, race=RACE, hard_ok=True, skip=()):
    """Kolejne tygodnie, w których wykonuje się cały plan (poza `skip`): [(ile do startu, plan)]."""
    logs = {d: E.DayLog(d, m, m, m) for d, m in ((day(-14), 50), (day(-12), 31), (day(-9), 72), (day(-6), 37), (day(-4), 37), (day(-2), 50))}
    light, out = set(), []
    for w in range(weeks):
        mon = day(7 * w)
        shifts = {mon + timedelta(days=i): shift(pattern[i % 7]) for i in range(-1, 7)}
        c = E.Context(mode="base", prefs=Prefs(mode="base", max_sessions=n, race=race, **HOURS), shifts=shifts, logs=dict(logs), ladder={},
                      trained=set(logs), light_weeks=set(light), hard_ok=hard_ok)
        p = E.plan_week(mon, mon, c)
        out.append((E.weeks_to_race(race, mon), p))
        light |= {mon} if p["light"] else set()
        if w not in skip:
            logs |= {d: E.DayLog(d, s["total"], s["total"], s["total"]) for x, s in p["sessions"].items() for d in [date.fromisoformat(x)]}
    return out


minutes = lambda p: sum(s["total"] for s in p["sessions"].values())
longest = lambda p: max(s["total"] for s in p["sessions"].values())


@pytest.mark.parametrize("n", [3, 4])
@pytest.mark.parametrize("pattern", [("d8", "d8", "d12", "d8", "free", "free", "free"), ("d12", "free") * 3 + ("free",), ("free",) * 7])
def test_race_plan_builds_up_and_tapers(n, pattern):
    plan = dict(road(pattern=pattern, n=n))
    assert list(plan) == list(range(9, -2, -1))
    assert minutes(plan[9]) < minutes(plan[7]) < minutes(plan[5]) <= minutes(plan[3]) > minutes(plan[2]) > minutes(plan[1]) > minutes(plan[0])
    assert minutes(plan[6]) < minutes(plan[7]) and {k for k in plan if plan[k]["light"]} == {6, 2, 1, 0, -1}
    assert max(map(longest, plan.values())) == longest(plan[3]) >= 100
    assert max(map(minutes, plan.values())) <= 240
    long = 72
    for k in range(9, 0, -1):                                          # najdłuższy bieg nigdy nie skacze o ponad 10%
        assert longest(plan[k]) <= min(1.1 * long, config().base.long_max)
        long = max(long, longest(plan[k]))
    pace = {k for k in plan if any(s["kind"] == "pace" for s in plan[k]["sessions"].values())}
    assert pace == {5, 4, 3, 2, 1}
    s = next(s for s in plan[3]["sessions"].values() if s["kind"] == "pace")
    assert s["reps"] >= 2 and "10 min w tempie 6:25/km" in E.describe(s) and E.easier(s)["kind"] == "easy"
    days = {date.fromisoformat(d) for p in plan.values() for d in p["sessions"]}
    assert not days & E.race_rest(RACE) and RACE.date in E.race_rest(RACE)


def test_race_plan_is_careful():
    assert not any(s["kind"] == "pace" for _, p in road(hard_ok=False) for s in p["sessions"].values())
    normal, sick = dict(road()), dict(road(skip=(1,)))
    assert minutes(sick[7]) <= minutes(normal[9]) and "bez zwiększania" in sick[7]["why"]    # po straconym tygodniu bez skoku
    far = RACE.model_copy(update={"date": day(7 * 30)})
    assert E.weeks_to_race(far, MON) is None and E.weeks_to_race(None, MON) is None and E.weeks_to_race(RACE, day(84)) is None
    same = lambda race: E.plan_week(MON, MON, ctx("base", logs=runs(), prefs=Prefs(mode="base", race=race)))
    assert same(far) == same(None)


def test_outlook_matches_real_planning():
    plan = dict(road(n=3))
    look = {w["left"]: w for w in E.outlook(MON, RACE, minutes(plan[9]), longest(plan[9]))}
    assert list(look) == list(range(9, -1, -1))
    for k in range(9, 0, -1):
        assert abs(look[k]["minutes"] - minutes(plan[k])) <= 6 and abs(look[k]["long"] - longest(plan[k])) <= 4
    assert E.outlook(day(77), RACE, 100, 50) == []


def test_done_long_run_is_not_planned_twice():
    logs = {**runs(), day(1): E.DayLog(day(1), 66, 66, 66)}
    plan = E.plan_week(MON, day(2), ctx("base", logs=logs))
    assert plan["sessions"] and all(s["kind"] != "long" for s in plan["sessions"].values())


def test_day_kinds_around_nights():
    sh = {**FREE, day(0): shift("night"), day(1): shift("night"), day(4): shift("d12")}
    assert [E.day_kind(day(i), sh) for i in range(5)] == ["pre_night", "post_night", "post_night", "after_nights", "d12"]


def test_windows():
    sh = {**FREE, day(0): shift("d8"), day(1): shift("d12"), day(3): shift("night")}
    p = Prefs(**HOURS)
    w = E.windows(day(1), sh, p)
    assert [(x["when"], x["from"], x["to"], x["minutes"]) for x in w] == [("evening", "20:15", "21:30", 75), ("morning", "06:00", "07:15", 75)]
    assert [x["when"] for x in E.windows(day(0), sh, Prefs(**{**HOURS, "prefer": "morning"}))] == ["morning", "evening"]
    assert [x["when"] for x in E.windows(day(0), sh, p, evening_before=True)] == ["evening"]
    assert [x["when"] for x in E.windows(day(0), sh, Prefs(**{**HOURS, "sleep": "00:30"}))] == ["evening"]     # za mało snu
    assert E.windows(day(3), sh, p)[0]["to"] == "17:00"
    assert E.windows(day(0), sh, Prefs()) is None and E.windows(day(2), sh, p) is None


def test_signals_ignore_stale_measurements():
    fit = {"kpi": {"rhr_alert": True, "tsb": -30}, "last": {"rhr": str(day(0)), "hrv": str(day(0))},
           "hrv": {"hrv_7d": 30, "hrv_lower": 35}}
    assert len(E.signals(fit, "soso", day(2))[0]) == 4
    yellow, notes = E.signals(fit, None, day(3))
    assert len(yellow) == 1 and len(notes) == 2


def test_schedule_validation():
    ok = [{"shift": "free"}] * 6
    Week(days=ok + [{"shift": "night", "start": "19:00", "end": "07:00"}])
    for bad in ({"shift": "night"}, {"shift": "free", "start": "10:00"}, {"shift": ""}, {"shift": "night", "start": "25:00", "end": "07:00"}):
        with pytest.raises(ValueError):
            Week(days=ok + [bad])
    with pytest.raises(ValueError):
        Prefs(d8={"start": "15:00", "end": "07:00"})


# --- przebieżki i nogi ---------------------------------------------------------------

def test_strides_keep_total_time_and_leave_easy_part():
    s = E.steady("easy", 39)
    got = E.with_strides(s)
    assert (got["total"], got["run_min"], got["strides"], got["easy"]) == (39, s["run_min"], 3, 27)
    assert "3 × (20 s" in E.describe(got) and "przebieżkami" in got["name"] and "strides" not in s
    assert E.with_strides(E.steady("easy", 26))["strides"] == 2             # krótszy bieg, mniej przebieżek
    for other in (E.steady("easy", 24), E.ladder_session(4), E.walk(30), E.session("accent", E.Block(easy=30, reps=2, run=3, rest=2))):
        assert E.with_strides(other) == other


@pytest.mark.parametrize("answers, ran, state", [
    ({}, [], "ok"), ({0: "none"}, [0], "ok"),
    ({0: "run"}, [0], "trial"), ({0: "run"}, [0, 2], "trial"),              # następny bieg bez odpowiedzi
    ({0: "run", 1: "none"}, [0], "trial"),                                  # „nie boli”, ale jeszcze bez biegu
    ({0: "run", 2: "none"}, [0, 2], "ok"), ({0: "run", 3: "none"}, [0, 2], "ok"),
    ({0: "walk"}, [0], "stop"), ({0: "walk", 1: "none"}, [0], "trial"), ({0: "none", 2: "walk"}, [0, 2], "stop"),
    ({0: "walk", 5: "none"}, [0, 5], "ok"), ({9: "walk"}, [], "ok"),        # odpowiedź z przyszłości się nie liczy
])
def test_legs_state(answers, ran, state):
    assert E.legs_state({day(n): a for n, a in answers.items()}, {day(n) for n in ran}, day(6)) == state


def test_leg_pain_only_eases():
    long, pace = E.steady("long", 78), {**E.session("pace", E.Block(easy=10, reps=2, run=8, rest=3)), "pace": 385}
    assert E.for_legs(long, "ok") is long and E.for_legs(long, "stop") is None and E.for_legs(None, "trial") is None
    assert (E.for_legs(long, "trial")["name"], E.for_legs(long, "trial")["total"]) == ("Spokojny bieg 40 min", 40) and E.for_legs(pace, "trial")["kind"] == "easy"
    assert E.for_legs(E.steady("easy", 30), "trial")["total"] == 30
    res = E.decide({**long, "window": None}, "free", [], legs="trial")
    assert res["status"] == "train" and res["session"]["total"] == 40 and "próba po bólu nóg" in res["eased"][0]
    assert E.decide(long, "free", [], legs="stop")["status"] == "rest"
    assert E.decide(None, "d12", [], legs="stop")["session"] is None        # także bez dobrowolnego spaceru


def test_week_does_not_grow_after_leg_pain():
    minutes = lambda **kw: sum(s["total"] for s in E.plan_week(MON, MON, ctx("base", logs=runs(), **kw))["sessions"].values())
    assert minutes(sore=True) < minutes()
    plan = E.plan_week(MON, MON, ctx("base", logs=runs(), sore=True, ratio=.8))
    assert "bolały nogi" in plan["why"]
