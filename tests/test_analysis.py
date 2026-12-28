"""Wynik /api/analyze: kafelki, serie i odporność na brak danych."""
import json

import pytest

from datetime import date, timedelta

import store
from conftest import EMAIL, TODAY


def test_kpis_from_synthetic_data(analyze):
    r = analyze(days=90, hr_cap=160, waist_cm=98)
    assert r.status_code == 200, r.text
    j = r.json()
    json.dumps(j, allow_nan=False)                     # brak NaN/inf w JSON
    k = j["kpi"]
    assert 38 < k["vdot"] < 43                        # dane generowane z VDOT 38–41
    assert k["own_10k"] and k["own_hm"] and k["garmin_10k"] == "51:40"
    assert k["rhr_alert"] is True                     # ostatnie 4 dni +6 bpm
    assert k["weight_rate"] < 0 and k["bmi"] and k["target_kg"]
    assert k["waist"]["risk"] == "podwyższone"
    assert k["hr_cap"]["cap"] == 160
    assert k["decoupling"] is not None and 0 < k["decoupling"] < 5
    assert j["debug"]["hr_rest"] == 49                # mediana 30 dni, odporna na skok
    assert j["debug"]["hr_max"] == 176                # skoki czujnika (215) pominięte
    assert k["vdot_seg"] > 0 and k["vdot_seg"] <= k["vdot_runs"]
    assert k["hr_ref"] == 160                         # limit od lekarza ma pierwszeństwo
    store.set_meta(EMAIL, "training_settings", {})      # limit usunięty w zakładce „Trening”
    assert analyze(days=90).json()["kpi"]["hr_ref"] == 130   # 49 + 65% rezerwy = 131,6 → co 5 bpm


def test_uncertain_and_old_drift_not_in_tile(analyze, monkeypatch):
    import metrics
    from conftest import settle
    k = settle(analyze, days=90).json()["kpi"]
    assert k["decoupling"] is not None
    # starszy niż 6 tygodni zakres: biegi są na wykresie, ale nie w kafelku
    import analysis
    monkeypatch.setattr(analysis, "DECOUPLING_RECENT_DAYS", 10)   # krótsze okno: część biegów jest „stara”
    j = analyze(days=60).json()
    cutoff = str(TODAY - timedelta(days=10))
    dec = j["fitness"]["decoupling"]
    assert any(d["date"] <= cutoff for d in dec)
    recent = [d["pct"] for d in dec if d["date"] > cutoff][-4:]
    assert j["kpi"]["decoupling"] == pytest.approx(sorted(recent)[len(recent) // 2] if len(recent) % 2
                                                   else sum(sorted(recent)[len(recent) // 2 - 1:len(recent) // 2 + 1]) / 2, abs=0.05)
    # a w zakresie zakończonym 50 dni temu kafelek liczy się z 6 tygodni przed końcem zakresu
    assert analyze(days=60, end_offset=50).json()["kpi"]["decoupling"] is not None
    # wszystkie biegi niepewne: słupki zostają (z powodem), kafelek pusty
    monkeypatch.setattr(metrics, "decoupling_issue", lambda det: "postoje i marsz: 20% czasu")
    monkeypatch.setattr(metrics, "DERIVED_VERSION", metrics.DERIVED_VERSION + 1)
    j = analyze(days=90).json()
    dec = j["fitness"]["decoupling"]
    assert dec and all(d["issue"] for d in dec)
    assert j["kpi"]["decoupling"] is None


def test_series_are_aligned(analyze):
    j = analyze(days=90).json()
    n = len(j["dates"])
    assert len(set(j["dates"])) == n                   # dwa biegi jednego dnia = jeden wiersz
    for key in ("ctl", "atl", "tsb", "ef", "pace", "hrv_7d", "hrv_upper"):
        assert len(j[key]) == n, key
    f = j["fitness"]
    assert len(f["run_dates"]) == len(f["vdot_run"]) == len(f["pace_ref_run"])
    assert len(f["trend_dates"]) == len(f["vdot_trend"]) == len(f["own_10k"])


def test_ctl_has_warmup(analyze):
    assert analyze(days=60).json()["ctl"][0] > 5      # bez rozbiegu startowałoby od 0


def test_mmp_from_details(analyze):
    assert analyze().json()["mmp_vals"][3] == 300.0


def test_details_filled_gradually_then_cached(analyze, garmin):
    """Szczegóły biegów dociągają się w kilku analizach (limit na analizę), potem 0 zapytań."""
    counts, seg = [], []
    for _ in range(6):
        r = analyze(days=90)
        counts.append(garmin.kinds().count("details"))
        seg.append(r.json()["kpi"]["vdot_seg"])
        if counts[-1] == 0:
            break
    assert counts[0] > 0 and counts[-1] == 0, counts
    assert all(c <= 30 + 5 + 20 for c in counts)     # odcinki + MMP + dryf
    assert seg[-1] == r.json()["kpi"]["vdot_runs"]    # w końcu wszystkie biegi z odcinków
    assert seg == sorted(seg)


def test_segment_vdot_close_to_truth(analyze):
    """Dane testowe mają VDOT ~41 dziś; średnie z całego biegu zaniżają, odcinki nie."""
    for _ in range(4):
        k = analyze(days=60).json()["kpi"]
    assert k["vdot_seg"] == k["vdot_runs"]
    assert k["vdot"] == pytest.approx(40.6, abs=1.0)
    f = analyze(days=60).json()["fitness"]
    recent = [src for d, src in zip(f["run_dates"], f["ref_src"]) if d >= str(TODAY - timedelta(days=42))]
    assert recent and all(src == "seg" for src in recent if src)   # tempo przy HR też z odcinków


def test_missing_health_data_and_profile(analyze):
    analyze()
    store.set_meta(EMAIL, "profile", {})
    with store.connect() as db:
        db.execute("UPDATE daily SET weight=NULL, rhr=NULL, hrv=NULL, pred_10k=NULL, pred_hm=NULL")
        db.execute("DELETE FROM activity_details")
    r = analyze()
    assert r.status_code == 200, r.text
    k = r.json()["kpi"]
    assert k["bmi"] is None and k["weight"] is None and k["garmin_10k"] is None


def _offset_for(remainder14: int) -> int:
    return next(o for o in range(1, 15) if (TODAY - timedelta(days=o)).toordinal() % 14 == remainder14)


def test_only_excluded_types_in_range_is_no_training(analyze):
    # ordinal % 14 == 13: tylko rower szosowy i bieg na stadionie – oba pomijane
    r = analyze(days=0, end_offset=_offset_for(13))
    assert r.status_code == 200, r.text
    assert "Brak treningów" in r.json()["no_training"]


def test_day_with_only_hike_counts_load_but_not_running(analyze):
    r = analyze(days=0, end_offset=_offset_for(1))
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["hm_z"] and max(max(row) for row in j["hm_z"]) > 0      # wędrówka jest w obciążeniu
    assert j["fitness"]["run_dates"] == []                            # ale nie w analizach biegowych
    assert all(p is None for p in j["pace"])


def test_load_includes_walks_hikes_and_bike_only(analyze):
    j = analyze(days=60).json()
    k = j["kpi"]
    assert 0 < k["load_other_pct"] < 100
    by_date = dict(zip(j["dates"], j["pace"]))
    trimp_days = {d for d, w, z in _heatmap_days(j) if z > 0}
    for off in (_offset_for(1), _offset_for(3), _offset_for(6)):     # wędrówka, rowerek, marsz
        d = str(TODAY - timedelta(days=off))
        assert d in trimp_days and by_date[d] is None, d
    assert str(TODAY - timedelta(days=_offset_for(13))) not in trimp_days   # pomijane typy
    run_dates = set(j["fitness"]["run_dates"])
    assert all(date.fromisoformat(d).toordinal() % 7 in (0, 2, 4, 5) for d in run_dates)   # tylko dni biegowe


def _heatmap_days(j):
    for col, week in enumerate(j["hm_x"]):
        monday = date.fromisoformat(week)
        for dow in range(7):
            yield str(monday + timedelta(days=dow)), week, j["hm_z"][dow][col]


def test_hr_cap_counts_all_training_types(analyze):
    k = analyze(days=90, hr_cap=160).json()["kpi"]["hr_cap"]
    assert "wędrówka" in k["over_types"]          # wędrówka z tętnem 165
    assert not {"cycling", "track_running"} & set(k["over_types"])   # rower szosowy (170) i stadion pomijane


def test_low_vdot_does_not_crash(analyze):
    # bardzo stare dane testowe dają VDOT < 15 (poza tablicami) – bez prognozy, ale bez błędu
    r = analyze(days=30, end_offset=2000)
    assert r.status_code == 200, r.text
    assert r.json()["kpi"]["own_10k"] is None


def test_derived_results_recomputed_from_db_after_version_bump(analyze, garmin, monkeypatch):
    import metrics
    from conftest import settle
    settle(analyze, days=30)
    with store.connect() as db:
        n_before = db.execute("SELECT COUNT(*) FROM activity_derived").fetchone()[0]
    assert n_before > 0
    monkeypatch.setattr(metrics, "DERIVED_VERSION", metrics.DERIVED_VERSION + 1)
    r = analyze(days=30)
    assert r.status_code == 200 and "details" not in garmin.kinds()   # z bazy, bez Garmina
    with store.connect() as db:
        versions = {json.loads(d)["v"] for (d,) in db.execute("SELECT data FROM activity_derived")}
    assert metrics.DERIVED_VERSION in versions
