"""Schematy modułu treningowego: progi (config.yaml), ustawienia, grafik tygodnia."""
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


Clock = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
Mode = Literal["pause", "return", "base", "build"]
Shift = Literal["free", "d8", "d12", "night"]
Feeling = Literal["good", "soso", "bad", "alarm"]
Legs = Literal["none", "run", "walk"]                 # ból nóg: nie / tylko w biegu / także w chodzie


# --- config.yaml ----------------------------------------------------------------

class Block(_Model):
    walk: int = 0
    easy: int = 0
    reps: int = 0
    run: int = 0
    rest: int = 0


class Hr(_Model):
    below_cap: int
    easy_reserve: float
    accent_reserve: float
    watch_low_reserve: float
    watch_tolerance: int
    over_cap_s: int


class Strides(_Model):
    reps: int
    run_s: int
    rest_s: int
    min_easy: int

    @model_validator(mode="after")
    def _check(self):
        if (self.run_s + self.rest_s) % 60:
            raise ValueError("Przebieżka z odpoczynkiem musi trwać pełne minuty.")
        return self


class LegRules(_Model):
    trial_max: int
    hold_days: int
    ask_days: int


class Base(_Model):
    min_runs_28d: int
    min_week_runs: int
    growth: float = Field(ge=1, le=1.1)
    growth_catch_up: float = Field(ge=1, le=1.15)
    ratio_low: float
    ratio_high: float
    loose_free_days: int
    ratio_loose: float
    fourth_after_loose: int
    light_every: int
    light_factor: float
    max_ramp: float
    long_share: float
    long_max: int
    fourth_after_weeks: int
    fourth_min: int
    fourth_max: int
    fourth_rest_min: int


class Build(_Model):
    after_weeks: int
    max_drift: float
    accent: Block


class Race(_Model):
    weeks: int
    light: list[int]
    taper: dict[int, Annotated[float, Field(gt=0, le=1)]]
    long_taper: dict[int, Annotated[float, Field(gt=0, le=1)]]
    long_share: float
    week_max: int
    spike: float
    pace: dict[int, Block]
    pace_after_weeks: int
    last_week: list[int]
    rest_before: int
    rest_after: int
    recovery: list[int]


class Signals(_Model):
    fresh_days: int
    tsb_low: float
    yellow_factor: float = Field(gt=0, le=1)
    walk_max: int


class Windows(_Model):
    shower_min: int
    before_sleep_min: int
    before_night_min: int
    min_sleep_h: float


class Weather(_Model):
    timeout_s: float
    cache_min: int
    retry_min: int
    stale_h: float
    gust_out: float
    heat_out: float
    heat_ease: float
    cold_easy: float
    cold_out: float
    ice_temp: float
    ice_rain: float
    aqi_ease: float
    aqi_out: float
    ease_factor: float = Field(gt=0, le=1)
    switch_cost: float
    day_from: Clock
    day_to: Clock


class Config(_Model):
    weather: Weather
    hr: Hr
    ladder: list[Block]
    ladder_ok: int
    ladder_bad: int
    gap_down_days: int
    gap_reset_days: int
    warmup: int
    warmup_morning: int
    cooldown: int
    min_session: int
    done_share: float
    strides: Strides
    legs: LegRules
    base: Base
    build: Build
    race: Race
    signals: Signals
    day_max: dict[str, int | None]
    windows: Windows


@lru_cache
def config() -> Config:
    with open(Path(__file__).parent / "config.yaml", encoding="utf-8") as f:
        return Config.model_validate(yaml.safe_load(f))


# --- dane użytkownika -------------------------------------------------------------

class Hours(_Model):
    start: Clock
    end: Clock


class Place(_Model):
    name: str = Field(min_length=1, max_length=40)
    hilly: bool = False
    lat: float | None = Field(default=None, ge=-90, le=90)     # środek miejscowości, nie adres
    lon: float | None = Field(default=None, ge=-180, le=180)
    label: str = Field(default="", max_length=120)             # co znalazła wyszukiwarka


class RaceGoal(_Model):
    """Cel startowy. Plan przygotowuje do dystansów do półmaratonu."""
    name: str = Field(min_length=1, max_length=80)
    date: date
    distance_km: float = Field(ge=5, le=21.1)
    pace_s: int = Field(ge=180, le=720)                        # docelowe tempo, sekundy na km


class Prefs(_Model):
    """Ustawienia planu. Godzin nie zgadujemy: puste = karta nie podaje pory."""
    mode: Mode = "pause"
    max_sessions: Literal[3, 4] = 3
    accent_ok: bool = False                  # zgoda na mocniejszy akcent mimo limitu tętna
    earliest: Clock | None = None            # najwcześniejszy start porannego treningu
    sleep: Clock | None = None
    prefer: Literal["morning", "evening"] = "evening"
    indoor: bool = False                     # dostęp do bieżni albo rowerka
    commute_min: int = Field(default=0, ge=0, le=180)
    d8: Hours | None = None
    d12: Hours | None = None
    places: list[Place] = Field(default=[], max_length=10)
    race: RaceGoal | None = None

    @model_validator(mode="after")
    def _check(self):
        for label, h in (("8 h", self.d8), ("12 h", self.d12)):
            if h and h.end <= h.start:
                raise ValueError(f"Zmiana {label}: koniec musi być później niż początek (nocną wpisz przy konkretnym dniu).")
        names = [p.name for p in self.places]
        if len(set(names)) != len(names):
            raise ValueError("Nazwy miejsc nie mogą się powtarzać.")
        return self


class DayShift(_Model):
    shift: Shift
    start: Clock | None = None               # tylko nocna: godziny bywają różne
    end: Clock | None = None

    @model_validator(mode="after")
    def _check(self):
        if self.shift == "night" and not (self.start and self.end):
            raise ValueError("Zmiana nocna: podaj godzinę rozpoczęcia i zakończenia.")
        if self.shift != "night" and (self.start or self.end):
            raise ValueError("Godziny przy dniu wpisuje się tylko dla zmiany nocnej.")
        return self


class Week(_Model):
    days: list[DayShift] = Field(min_length=7, max_length=7)
    place: str | None = None
