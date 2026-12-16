"""Wczytywanie konfiguracji, bazy produktów i przepisów (YAML) + liczenie wartości odżywczych.

Wartości odżywcze przepisu zawsze liczymy z foods.yaml – w przepisach są tylko
gramatury. Pliki wczytujemy raz na proces (zmiana = restart usługi).
"""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

import store

from .schema import Config, Food, Price, ReadyMeal, Recipe

ROOT = Path(__file__).parent
NUTRIENTS = ("kcal", "protein", "fat", "carbs", "sodium_mg", "potassium_mg")


def _yaml(path: Path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


@lru_cache
def config() -> Config:
    return Config.model_validate(_yaml(ROOT / "config.yaml"))


@lru_cache
def foods() -> dict[str, Food]:
    return {k: Food.model_validate(v) for k, v in _yaml(ROOT / "foods.yaml").items()}


@lru_cache
def ready_meals() -> dict[str, ReadyMeal]:
    """Dania gotowe z ready.yaml (id bez prefiksu; w zamrażarce recipe_id = „gotowe:<id>”)."""
    return {k: ReadyMeal.model_validate(v) for k, v in _yaml(ROOT / "ready.yaml").items()}


def ready_portion(r: ReadyMeal) -> "Nutrition":
    """Wartości jednej porcji (sód z soli: 1 g soli = 400 mg sodu; potasu etykiety nie podają -> 0)."""
    g = r.pack_g / r.portions / 100
    p = r.per_100g
    return Nutrition(p.kcal * g, p.protein * g, p.fat * g, p.carbs * g, p.salt_g * 400 * g, 0.0)


_observed: dict[str, list[dict]] = {}


def observe(offers: dict[str, list[dict]]) -> None:
    """Ceny z paragonów zapisane w bazie ({id: [oferty od najnowszej]}); idą przed prices.yaml."""
    global _observed
    if offers != _observed:
        _observed = offers
        prices.cache_clear()


@lru_cache
def prices() -> dict[str, Price]:
    """Ceny z prices.yaml (id jak w foods.yaml) + ceny z paragonów (pierwsze = cena odniesienia)."""
    out = {}
    for k, v in _yaml(ROOT / "prices.yaml").items():
        seen = {(o["store"], o["name"]) for o in _observed.get(k, [])}
        offers = _observed.get(k, []) + [o for o in v["offers"] if (o["store"], o["name"]) not in seen]
        out[k] = Price.model_validate({**v, "offers": offers})
    return out


@lru_cache
def recipes() -> dict[str, Recipe]:
    """{id (nazwa pliku bez .yaml): przepis}; sprawdza, że składniki są w bazie."""
    known = foods()
    out = {}
    for path in sorted((ROOT / "recipes").glob("*.yaml")):
        r = Recipe.model_validate(_yaml(path))
        missing = (set(r.ingredients) | set(r.substitutes.values())) - set(known)
        if missing:
            raise ValueError(f"{path.name}: produkty spoza foods.yaml: {sorted(missing)}")
        out[path.stem] = r
    return out


USER_PREFIX = "u"                    # id przepisów przyjętych z generatora: u<numer>


def user_recipes(email: str) -> dict[str, Recipe]:
    """Przepisy przyjęte z generatora (w bazie, bo kod na serwerze jest tylko do odczytu)."""
    known = foods()
    out = {}
    for row in store.load_user_recipes(email):
        r = Recipe.model_validate(row["recipe"])
        if set(r.ingredients) <= set(known):
            out[f"{USER_PREFIX}{row['id']}"] = r
    return out


def recipes_for(email: str) -> dict[str, Recipe]:
    return {**recipes(), **user_recipes(email)}


@dataclass(frozen=True)
class Nutrition:
    kcal: float
    protein: float
    fat: float
    carbs: float
    sodium_mg: float
    potassium_mg: float

    def scaled(self, k: float) -> "Nutrition":
        return Nutrition(*(getattr(self, n) * k for n in NUTRIENTS))

    def __add__(self, other: "Nutrition") -> "Nutrition":
        return Nutrition(*(getattr(self, n) + getattr(other, n) for n in NUTRIENTS))


ZERO = Nutrition(0, 0, 0, 0, 0, 0)


def nutrition(ingredients: dict[str, float], food_db: dict[str, Food] | None = None) -> Nutrition:
    """Suma wartości odżywczych dla {id produktu: gramy}."""
    db = food_db if food_db is not None else foods()
    total = ZERO
    for fid, grams in ingredients.items():
        f = db[fid]
        total = total + Nutrition(*(getattr(f, n) * grams / 100 for n in NUTRIENTS))
    return total


def cost(ingredients: dict[str, float]) -> float:
    """Koszt zużytych składników {id produktu: gramy jadalne} w zł, wg cen odniesienia.

    Liczy zużytą część opakowania, nie cały paragon."""
    db = prices()
    return sum(db[fid].per_100g * grams / 100 for fid, grams in ingredients.items())


PANTRY_CATEGORIES = ("Suche i sypkie", "Przyprawy i tłuszcze")


def tracked(fid: str) -> bool:
    """Produkt „do szafki”: suche, puszki, przyprawy, tłuszcze i mrożonki – leżą tygodniami.
    Świeże warzywa, nabiał i mięso kupujemy pod plan, więc ich stanu nie liczymy."""
    f = foods()[fid]
    return f.category in PANTRY_CATEGORIES or "mrożon" in f.name.lower()


def estimated_prices(ids) -> list[str]:
    """Nazwy produktów (z podanych id), których cena odniesienia to tylko szacunek."""
    db, fs = prices(), foods()
    return sorted({fs[f].name for f in ids if db[f].offers[0].source == "szacunek"})
