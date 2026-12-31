"""Pogoda z Open-Meteo: pobieranie z pamięcią podręczną i ocena godzin.

Do serwisu trafiają tylko współrzędne środka miejscowości (albo wpisana nazwa przy jej
szukaniu), z serwera, bez danych użytkownika. Awaria = `None`: plan działa bez pogody.
Ocena (`rate_hour`, `best_slot`) to czyste funkcje.
"""
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import store

from .schema import config

log = logging.getLogger("biegam.weather")

TZ = "Europe/Warsaw"
FORECAST = "https://api.open-meteo.com/v1/forecast"
AIR = "https://air-quality-api.open-meteo.com/v1/air-quality"
GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
HOURLY = {"temp": "temperature_2m", "feels": "apparent_temperature", "rain": "precipitation",
          "prob": "precipitation_probability", "gust": "wind_gusts_10m", "code": "weather_code", "day": "is_day"}
PRECEDING = {"rain", "prob", "gust", "code"}   # Open-Meteo: wartość o 18:00 dotyczy godziny 17–18
_failed: dict[str, float] = {}           # miejsce -> kiedy ostatnio się nie udało (żeby nie czekać co klik)


def now() -> datetime:
    """Czas lokalny bez strefy, jak w prognozie (serwer może chodzić w UTC)."""
    return datetime.now(ZoneInfo(TZ)).replace(tzinfo=None)


def _get(url: str, params: dict) -> dict:
    req = Request(f"{url}?{urlencode(params)}", headers={"User-Agent": "training-weather"})
    with urlopen(req, timeout=config().weather.timeout_s) as r:
        return json.load(r)


def _download(lat: float, lon: float) -> dict[str, dict]:
    """{"2027-01-04T17:00": {temp, feels, rain, prob, gust, code, day, aqi}}"""
    place = {"latitude": lat, "longitude": lon, "timezone": TZ, "past_days": 1}

    def air() -> dict:
        try:                                     # bez jakości powietrza prognoza nadal jest przydatna
            h = _get(AIR, {**place, "hourly": "european_aqi", "forecast_days": 5})["hourly"]
            return dict(zip(h["time"], h["european_aqi"]))
        except (URLError, OSError, ValueError, KeyError, TypeError) as e:
            log.warning("Jakość powietrza niedostępna: %s", type(e).__name__)
            return {}

    with ThreadPoolExecutor(1) as pool:
        aqi = pool.submit(air)
        h = _get(FORECAST, {**place, "hourly": ",".join(HOURLY.values()), "forecast_days": 7})["hourly"]
        # Wiersz 17:00 opisuje godzinę 17–18, więc sumy „za poprzednią godzinę” bierzemy z następnego wiersza.
        value = lambda k, i: h[HOURLY[k]][i + (k in PRECEDING)] if i + (k in PRECEDING) < len(h["time"]) else None
        rows = {t: {k: value(k, i) for k in HOURLY} for i, t in enumerate(h["time"])}
        extra = aqi.result()
    return {t: {**r, "aqi": extra.get(t)} for t, r in rows.items()}


def forecast(lat: float, lon: float) -> dict[str, dict] | None:
    """Prognoza godzinowa; pamięć podręczna w bazie. Przy awarii ostatnia niezbyt stara, potem None."""
    c = config().weather
    key = f"weather:{lat:.4f},{lon:.4f}"
    cached = store.get_meta("*", key)
    age = time.time() - cached["at"] if cached else float("inf")
    if age < c.cache_min * 60:
        return cached["hours"]
    if time.time() - _failed.get(key, 0) > c.retry_min * 60:
        try:
            hours = _download(lat, lon)
            store.set_meta("*", key, {"at": time.time(), "hours": hours})
            _failed.pop(key, None)
            return hours
        except (URLError, OSError, ValueError, KeyError, TypeError, IndexError) as e:
            log.warning("Pogoda niedostępna: %s", type(e).__name__)
            _failed[key] = time.time()
    return cached["hours"] if age < c.stale_h * 3600 else None


def search_place(query: str) -> list[dict]:
    query = query.strip()
    if len(query) < 2:
        raise ValueError("Wpisz co najmniej 2 litery nazwy miejscowości.")
    try:
        found = _get(GEOCODE, {"name": query, "count": 6, "language": "pl", "format": "json"}).get("results") or []
        return [{"lat": r["latitude"], "lon": r["longitude"],
                 "label": ", ".join(str(x) for x in (r["name"], r.get("admin2"), r.get("admin1") or r.get("country")) if x)[:120],
                 "elevation": r.get("elevation")} for r in found]
    except (URLError, OSError, KeyError, TypeError) as e:
        log.warning("Wyszukiwarka miejsc niedostępna: %s", type(e).__name__)
        raise ValueError("Wyszukiwarka miejsc nie odpowiada. Spróbuj za chwilę.")


# --- ocena --------------------------------------------------------------------------

SNOW = (71, 73, 75, 77, 85, 86)
LEVELS = ("ok", "ease", "out")           # out = nie na zewnątrz


def rate_hour(h: dict, wet_and_cold: bool = False) -> dict:
    """{level, easy, notes, cost}. Brakujące wartości nie są ani zakazem, ani zachętą."""
    c, notes, level, easy, cost = config().weather, [], 0, False, 0.0
    feels, gust, code, aqi, rain = h.get("feels"), h.get("gust"), h.get("code"), h.get("aqi"), h.get("rain") or 0

    def hit(lv: int, text: str) -> None:
        nonlocal level
        level = max(level, lv)
        notes.append(text)

    if code is not None and 95 <= code <= 99:
        hit(2, "burza")
    if code in (56, 57, 66, 67):
        hit(2, "marznący deszcz")
    if gust is not None and gust >= c.gust_out:
        hit(2, f"porywy wiatru do {round(gust)} km/h")
    if feels is not None:
        if feels >= c.heat_out:
            hit(2, f"upał, odczuwalne {round(feels)}°C")
        elif feels >= c.heat_ease:
            hit(1, f"ciepło, odczuwalne {round(feels)}°C: weź wodę")
        elif feels <= c.cold_out:
            hit(2, f"silny mróz, odczuwalne {round(feels)}°C")
        elif feels <= c.cold_easy:
            easy = True
            notes.append(f"mróz, odczuwalne {round(feels)}°C: cieplejszy strój i tylko spokojnie")
        cost += max(0, 5 - feels) + max(0, feels - 18) * 1.5
    if aqi is not None:
        if aqi > c.aqi_out:
            hit(2, f"bardzo złe powietrze (indeks {round(aqi)})")
        elif aqi >= c.aqi_ease:
            hit(1, f"złe powietrze (indeks {round(aqi)})")
        cost += max(0, aqi - 40) / 2
    if wet_and_cold:
        notes.append("może być ślisko")
        cost += 40
    cost += min(rain, 5) * 12 + (h.get("prob") or 0) / 10 + max(0, (gust or 0) - 30) / 2 + (0 if h.get("day") else 6)
    return {"level": LEVELS[level], "easy": easy or level == 1, "notes": notes, "cost": cost + 1000 * level + 60 * easy}


def _hour(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:00")


def _slippery(hours: dict[str, dict], t: datetime) -> bool:
    c, h = config().weather, hours.get(_hour(t)) or {}
    if h.get("temp") is None or h["temp"] > c.ice_temp:
        return False
    return sum((hours.get(_hour(t - timedelta(hours=i))) or {}).get("rain") or 0 for i in range(12)) >= c.ice_rain


def best_slot(hours: dict[str, dict], start: datetime, end: datetime, minutes: int) -> dict | None:
    """Najlepsza pora w oknie: {from, to, level, easy, notes, dark, text, cost}. None = brak prognozy lub czasu.

    O poziomie decyduje najgorsza godzina treningu, więc burza w połowie też się liczy.
    """
    best, step = None, timedelta(minutes=30)
    t = start
    while t + timedelta(minutes=minutes) <= end:
        stop, keys, x = t + timedelta(minutes=minutes), [], t.replace(minute=0)
        while x < stop:
            keys.append(x)
            x += timedelta(hours=1)
        if all((hours.get(_hour(k)) or {}).get("feels") is not None for k in keys):
            rated = [rate_hour(hours[_hour(k)], _slippery(hours, k)) for k in keys]
            worst = max(rated, key=lambda r: LEVELS.index(r["level"]))
            cost = sum(r["cost"] for r in rated) / len(rated) + 1000 * LEVELS.index(worst["level"])
            if best is None or cost < best["cost"] - 1e-9:
                rows = [hours[_hour(k)] for k in keys]
                best = {"from": f"{t:%H:%M}", "to": f"{stop:%H:%M}", "level": worst["level"],
                        "easy": any(r["easy"] for r in rated), "notes": list(dict.fromkeys(n for r in rated for n in r["notes"])),
                        "dark": any(r.get("day") == 0 for r in rows), "text": _text(rows), "cost": round(cost, 1)}
        t = (t + step).replace(minute=0 if (t + step).minute < 30 else 30)
    return best


def day_rows(hours: dict[str, dict], d: date) -> list[dict] | None:
    """24 godziny dnia `d` do meteogramu: {temp, rain, prob, snow}. None = prognoza nie obejmuje całego dnia."""
    rows = [hours.get(f"{d}T{h:02d}:00") or {} for h in range(24)]
    if any(r.get("temp") is None for r in rows):
        return None
    return [{"temp": round(r["temp"], 1), "rain": round(r.get("rain") or 0, 1), "prob": r.get("prob"),
             "snow": r.get("code") in SNOW} for r in rows]


def _text(rows: list[dict]) -> str:
    r = rows[0]
    temp = r.get("temp") if r.get("temp") is not None else r["feels"]
    out = f"{round(temp)}°C"
    if abs(r["feels"] - temp) >= 2:
        out += f" (odczuwalne {round(r['feels'])}°C)"
    rain, prob = sum(x.get("rain") or 0 for x in rows), max(x.get("prob") or 0 for x in rows)
    snow = any(x.get("code") in SNOW for x in rows)
    if rain >= 0.1:
        out += f", {'śnieg' if snow else 'deszcz'}"
    elif prob >= 40:
        out += f", możliwe opady ({round(prob)}%)"
    else:
        out += ", bez opadów"
    gust = max(x.get("gust") or 0 for x in rows)
    return out + (f", porywy do {round(gust)} km/h" if gust >= 35 else "")
