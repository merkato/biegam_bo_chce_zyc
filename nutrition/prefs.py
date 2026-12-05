"""Preferencje użytkownika: czego nie lubi, czego nie je, notatki do przepisów.

Trzymane w bazie (meta, per e-mail), edytowane w przeglądarce – kod na serwerze
jest tylko do odczytu, więc nie YAML w repo.

- dislike_foods: nie lubię składnika -> przepis dostaje zamiennik, a bez
  zamiennika wypada z rotacji,
- never_foods: nie jem (alergia, nietolerancja) -> tak samo, ale zamiennik
  nie może być innym zablokowanym produktem,
- dislike_traits: cechy (pikantne, owoce morza, laktoza…) – produkt z taką
  cechą traktujemy jak „nie lubię” (zamiennik albo wypada), a danie z taką
  cechą (np. pikantne) wypada z rotacji,
- dislike_recipes: przepis wypada z rotacji,
- recipe_notes: adnotacje po zjedzeniu, pokazywane na karcie przepisu,
- general_notes: wolny tekst (np. o produktach spoza bazy); w Etapie 4 trafi
  do generatora propozycji.

Wartości w słownikach to opcjonalny powód / treść notatki („” = bez powodu).
"""
from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict, Field

import store

from . import catalog
from .schema import TRAIT_LABELS, Recipe, Trait

META_KEY = "nutrition_prefs"


class Prefs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dislike_foods: dict[str, str] = {}
    never_foods: dict[str, str] = {}
    dislike_traits: dict[Trait, str] = {}
    dislike_recipes: dict[str, str] = {}
    recipe_notes: dict[str, str] = {}
    general_notes: str = Field(default="", max_length=2000)

    def unknown_ids(self, recipes: dict[str, Recipe] | None = None) -> list[str]:
        foods, recipes = catalog.foods(), recipes if recipes is not None else catalog.recipes()
        bad = [f for f in (*self.dislike_foods, *self.never_foods) if f not in foods]
        bad += [r for r in (*self.dislike_recipes, *self.recipe_notes) if r not in recipes]
        return bad


def load(email: str) -> Prefs:
    """Preferencje z bazy; wpisy o usuniętych produktach/przepisach pomijamy po cichu."""
    p = Prefs.model_validate(store.get_meta(email, META_KEY, {}) or {})
    foods, recipes = catalog.foods(), catalog.recipes_for(email)
    return Prefs(
        dislike_foods={k: v for k, v in p.dislike_foods.items() if k in foods},
        never_foods={k: v for k, v in p.never_foods.items() if k in foods},
        dislike_traits=p.dislike_traits,
        dislike_recipes={k: v for k, v in p.dislike_recipes.items() if k in recipes},
        recipe_notes={k: v for k, v in p.recipe_notes.items() if k in recipes},
        general_notes=p.general_notes,
    )


def save(email: str, prefs: Prefs) -> None:
    bad = prefs.unknown_ids(catalog.recipes_for(email))
    if bad:
        raise ValueError(f"Nieznane produkty lub przepisy: {', '.join(sorted(bad))}")
    store.set_meta(email, META_KEY, prefs.model_dump())


@dataclass
class Choice:
    """Przepis po uwzględnieniu preferencji."""
    id: str
    recipe: Recipe
    ingredients: dict[str, float]                   # po podmianach
    swaps: list[tuple[str, str]] = field(default_factory=list)
    excluded: str | None = None                     # powód, gdy przepis wypada z rotacji
    note: str = ""

    @property
    def available(self) -> bool:
        return self.excluded is None


def apply(rid: str, recipe: Recipe, prefs: Prefs) -> Choice:
    foods = catalog.foods()
    c = Choice(rid, recipe, dict(recipe.ingredients), note=prefs.recipe_notes.get(rid, ""))
    if rid in prefs.dislike_recipes:
        reason = prefs.dislike_recipes[rid]
        c.excluded = "Nie lubisz tego przepisu" + (f" ({reason})" if reason else "") + "."
        return c
    traits = set(prefs.dislike_traits)
    dish = [t for t in recipe.traits if t in traits]
    if dish:
        c.excluded = f"Danie: {TRAIT_LABELS[dish[0]].lower()} (nie lubisz)."
        return c
    blocked = set(prefs.dislike_foods) | set(prefs.never_foods)
    blocked |= {fid for fid, f in foods.items() if traits & set(f.traits)}
    for fid in recipe.ingredients:
        if fid not in blocked:
            continue
        sub = recipe.substitutes.get(fid)
        if sub and sub not in blocked:
            grams = c.ingredients.pop(fid)
            c.ingredients[sub] = c.ingredients.get(sub, 0) + grams
            c.swaps.append((fid, sub))
        else:
            c.excluded = f"Zawiera: {foods[fid].name.lower()} ({_why(fid, prefs)}), brak zamiennika."
            return c
    return c


def _why(fid: str, prefs: Prefs) -> str:
    if fid in prefs.never_foods:
        return "nie jesz"
    if fid in prefs.dislike_foods:
        return "nie lubisz"
    t = next(t for t in catalog.foods()[fid].traits if t in prefs.dislike_traits)
    return f"{TRAIT_LABELS[t].lower()} – nie lubisz"


def traits_of(c: Choice) -> list[str]:
    """Cechy dania po podmianach: cechy przepisu + cechy składników."""
    foods = catalog.foods()
    out = list(c.recipe.traits)
    for fid in c.ingredients:
        out += [t for t in foods[fid].traits if t not in out]
    return [t for t in TRAIT_LABELS if t in out]


def choices(prefs: Prefs, recipes: dict[str, Recipe] | None = None) -> list[Choice]:
    """Wszystkie przepisy (także wykluczone – z powodem, żeby UI mógł je pokazać)."""
    recipes = recipes if recipes is not None else catalog.recipes()
    return [apply(rid, r, prefs) for rid, r in recipes.items()]
