"""Moduł żywieniowy, etap 1: wydatek energii, waga, cel (czyste funkcje + synchronizacja)."""
from datetime import date, timedelta

import pytest

import store
import sync
from conftest import BMR_KCAL, EMAIL, NEAT_KCAL
from nutrition import energy

T = date(2026, 12, 5)


def day(n: int) -> str:
    return (T - timedelta(days=n)).isoformat()


def act(n: int, kind: str, kcal: float) -> dict:
    return {"activityType": {"typeKey": kind}, "startTimeLocal": f"{day(n)} 07:00:00", "calories": kcal}


def rows(spec: dict[int, tuple]) -> list[dict]:
    """{dni_temu: (aktywne, bmr[, waga])} -> wiersze jak ze store.load_daily."""
    out = []
    for n, v in sorted(spec.items(), reverse=True):
        out.append({"date": day(n), "kcal_active": v[0], "kcal_bmr": v[1], "weight": v[2] if len(v) > 2 else None})
    return out


# --- klasyfikacja dni i mediany --------------------------------------------

def test_training_kcal_sums_all_recorded_activities():
    acts = [act(1, "running", 500), act(1, "walking", 100), act(2, "strength_training", 400),
            act(3, "cycling", 900), act(4, "hiking", None)]
    assert energy.training_kcal_by_day(acts) == {day(1): 600, day(2): 400, day(3): 900}


def test_profile_splits_base_and_training_days():
    daily = {n: (500, 1700) for n in range(1, 21)}
    acts = []
    for n in (2, 5, 9, 12):                       # 4 dni treningowe
        daily[n] = (1100, 1700)
        acts.append(act(n, "running", 600))
    daily[3] = (740, 1700)
    acts.append(act(3, "walking", 240))           # marsz poniżej progu: dzień bazowy
    daily[7] = (3500, 1700)
    acts.append(act(7, "hiking", 2900))           # góry: jeden ogromny dzień
    p = energy.energy_profile(rows(daily), acts, T)
    assert p["base"] == {"kcal": 2200, "days": 15, "estimated": False}
    assert p["training"] == {"kcal": 2800, "days": 5, "estimated": False}   # mediana, nie średnia
    assert p["bmr_kcal"] == 1700


def test_profile_skips_today_unworn_watch_and_old_days():
    daily = {n: (500, 1700) for n in range(1, 11)}
    daily[0] = (50, 1700)         # dziś – niezakończony
    daily[4] = (0, 1700)          # zegarek nienoszony
    daily[40] = (5000, 1700)      # poza oknem 28 dni
    p = energy.energy_profile(rows(daily), [], T)
    assert p["base"]["days"] == 9 and p["skipped_days"] == 1 and p["base"]["kcal"] == 2200


def test_profile_estimates_training_day_from_few_workouts():
    daily = {n: (500, 1700) for n in range(1, 15)}
    daily[3] = (1300, 1700)
    p = energy.energy_profile(rows(daily), [act(3, "running", 800)], T)
    assert p["training"] == {"kcal": 3000, "days": 1, "estimated": True}   # 2200 + 800


def test_profile_without_workouts_and_without_data():
    p = energy.energy_profile(rows({n: (500, 1700) for n in range(1, 8)}), [], T)
    assert p["training"]["kcal"] is None
    assert energy.energy_profile([], [], T) is None
    assert energy.energy_profile(rows({1: (None, None)}), [], T) is None


def test_correction_factor_scales_expenditure():
    p = energy.energy_profile(rows({n: (500, 1700) for n in range(1, 8)}), [], T, correction=0.9)
    assert p["base"]["kcal"] == 1980


# --- waga i cel ------------------------------------------------------------

def test_current_weight_median_then_fallback():
    assert energy.current_weight(rows({1: (0, 0, 84.0), 3: (0, 0, 85.0), 5: (0, 0, 84.4), 20: (0, 0, 90)}), T) == 84.4
    assert energy.current_weight(rows({15: (0, 0, 86.0), 20: (0, 0, 87.0)}), T) == 86.0
    assert energy.current_weight(rows({40: (0, 0, 86.0)}), T) is None


@pytest.mark.parametrize("mode,weight,goal,reduce", [
    ("maintain", 90, 80, False),
    ("reduce", 70, 80, True),
    ("garmin", 84.0, 80, True),
    ("garmin", 80.8, 80, False),      # w granicach marginesu 1 kg
    ("garmin", 84.0, None, False),    # Connect bez wagi docelowej
    ("garmin", None, 80, False),      # brak ważeń
])
def test_resolve_goal(mode, weight, goal, reduce):
    g = energy.resolve_goal(mode, 0.15, weight, goal)
    assert g["reduce"] is reduce and g["factor"] == (0.85 if reduce else 1.0) and g["reason"]
    assert g["garmin_available"] is (goal is not None)


def test_resolve_goal_rejects_unknown_values():
    with pytest.raises(ValueError):
        energy.resolve_goal("bulk", 0.10, 80, None)
    with pytest.raises(ValueError):
        energy.resolve_goal("reduce", 0.30, 80, None)


def test_targets_never_below_bmr():
    prof = {"base": {"kcal": 1900}, "training": {"kcal": None}, "bmr_kcal": 1750}
    t = energy.daily_targets(prof, {"factor": 0.85})
    assert t == {"base": 1750, "training": 1750}


# --- waga docelowa z odpowiedzi Garmina -----------------------------------

@pytest.mark.parametrize("res,kg", [
    ([{"goalType": "WEIGHT_GRAMS", "goalValue": 78000}], 78.0),
    ({"weightGoal": {"goalValue": 81.5}}, 81.5),
    ([{"goalValue": 90000}, {"goalValue": 79000}], 79.0),    # najnowszy
    ({"weight": 84000}, None),                               # aktualna waga to nie cel
    ({"goalValue": 5}, None),                                # bzdura
    (None, None), ([], None),
])
def test_goal_parsing(res, kg):
    assert sync._goal_kg(res) == kg


# --- synchronizacja i wynik w analizie -------------------------------------

def test_analysis_returns_energy_with_two_extra_requests(analyze, garmin):
    r = analyze()
    assert r.status_code == 200, r.text
    k = garmin.kinds()
    assert k.count("calories") == 1 and k.count("weight_goal") == 1
    e = r.json()["energy"]
    assert e["expenditure"]["base"]["kcal"] == NEAT_KCAL + BMR_KCAL
    assert e["expenditure"]["training"]["kcal"] >= e["expenditure"]["base"]["kcal"] + energy.TRAINING_KCAL
    assert e["expenditure"]["skipped_days"] >= 1                 # dni bez zegarka
    assert e["goal"]["goal_weight"] == 80.0 and e["goal"]["reduce"]
    assert e["targets"]["base"] == round(e["expenditure"]["base"]["kcal"] * 0.9 / 10) * 10


def test_without_garmin_goal_falls_back_to_maintenance(analyze, garmin):
    garmin.weight_goal = None
    e = analyze().json()["energy"]
    assert not e["goal"]["reduce"] and not e["goal"]["garmin_available"]
    assert store.get_meta(EMAIL, "weight_goal", "brak") is None   # zapamiętane: nie pytamy w kółko


def test_past_range_still_syncs_recent_energy(analyze, garmin):
    r = analyze(days=30, end_offset=200)
    assert r.status_code == 200
    recent = [c for c in garmin.calls if c[0] == "calories" and c[2] == str(date.today())]
    assert recent and r.json()["energy"] is not None
