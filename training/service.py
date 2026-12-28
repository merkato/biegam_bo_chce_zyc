"""Ustawienia treningowe po stronie serwera: limit tętna, HR spoczynkowe i HR max.

Zasada: puste pole w formularzu analizy nigdy niczego nie kasuje – inaczej logowanie
z nowego telefonu po cichu usunęłoby limit od lekarza. Kasuje tylko zakładka „Trening”.
"""
from datetime import date

import fitness
import store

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


def state(email: str, today: date) -> dict:
    settings = load(email)
    return {"settings": settings, "fitness": fitness.fitness_state(email, today, settings)}
