"""Schematy plików YAML modułu żywieniowego (walidowane przy wczytaniu i w testach).

Ten sam schemat przepisu posłuży w Etapie 4 jako wymuszony format odpowiedzi
generatora propozycji, więc trzymamy go w jednym miejscu.
"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Category = Literal["Warzywa i owoce", "Mięso i nabiał", "Suche i sypkie", "Przyprawy i tłuszcze"]
Meal = Literal["breakfast", "lunch", "dinner"]
MEAL_LABELS = {"breakfast": "Śniadanie", "lunch": "Obiad", "dinner": "Kolacja"}

# Cechy do „nie lubię”: część wynika ze składników (owoce morza, laktoza…),
# część z dania jako całości (pikantne) – wtedy są w przepisie.
Trait = Literal["pikantne", "owoce_morza", "ryby", "mieso", "drob", "wieprzowina", "wolowina",
                "laktoza", "gluten", "orzechy", "straczki", "grzyby", "kokos"]
TRAIT_LABELS = {
    "pikantne": "Pikantne / ostre", "owoce_morza": "Owoce morza", "ryby": "Ryby",
    "mieso": "Mięso (każde)", "drob": "Drób", "wieprzowina": "Wieprzowina", "wolowina": "Wołowina",
    "laktoza": "Nabiał z laktozą", "gluten": "Gluten", "orzechy": "Orzechy",
    "straczki": "Strączki (fasola, ciecierzyca, soczewica)", "grzyby": "Grzyby", "kokos": "Kokos",
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Food(_Strict):
    """Produkt; wartości odżywcze na 100 g części jadalnej."""
    name: str
    kcal: float = Field(ge=0, le=900)
    protein: float = Field(ge=0, le=100)
    fat: float = Field(ge=0, le=100)
    carbs: float = Field(ge=0, le=100)
    sodium_mg: float = Field(ge=0)
    potassium_mg: float = Field(ge=0)
    category: Category
    package_g: float | None = Field(default=None, gt=0)    # typowe opakowanie w sklepie
    piece_g: float | None = Field(default=None, gt=0)      # masa jednej sztuki (cebula, papryka)
    piece_name: str | None = None                           # „szt.”, „ząbek”, „puszka”
    note: str | None = None                                 # np. „bez dodatku soli”
    traits: list[Trait] = []                                # np. [mieso, drob]


class Offer(_Strict):
    """Cena jednego opakowania (albo kilograma) w konkretnym sklepie."""
    store: str
    name: str
    price: float = Field(gt=0)                              # zł
    grams: float = Field(gt=0)                              # masa, za którą jest cena (puszki: po odsączeniu)
    source: Literal["paragon", "sklep", "indeks", "gazetka", "artykul", "dostawa", "szacunek"]
    date: str | None = None                                 # RRRR-MM-DD; None = dzień nieznany
    promo: bool = False


class ReadyPer100g(_Strict):
    kcal: float = Field(gt=0)
    protein: float = Field(ge=0)
    fat: float = Field(ge=0)
    carbs: float = Field(ge=0)
    salt_g: float = Field(ge=0)


class ReadyMeal(_Strict):
    """Danie gotowe, mrożone (ready.yaml): do zamrażarki jako `portions` porcji z opakowania."""
    name: str
    store: str
    pack_g: float = Field(gt=0)
    portions: int = Field(ge=1, le=6)
    price: float = Field(gt=0)
    price_source: Literal["paragon", "sklep", "indeks", "gazetka", "artykul", "dostawa", "szacunek"]
    per_100g: ReadyPer100g
    heat: str | None = None
    traits: list[Trait] = []


class Price(_Strict):
    """Ceny produktu; pierwsza oferta to cena odniesienia."""
    offers: list[Offer] = Field(min_length=1)
    waste_pct: float = Field(default=0, ge=0, lt=100)       # obierki, skórka, pestki

    @property
    def per_100g(self) -> float:
        """zł za 100 g części jadalnej."""
        o = self.offers[0]
        return o.price / o.grams * 100 / (1 - self.waste_pct / 100)


class Recipe(_Strict):
    """Przepis; gramatury składników na ok. 1000 kcal całości."""
    name: str
    meal: Meal
    ingredients: dict[str, float]                 # id produktu -> gramy
    steps: list[str] = Field(min_length=1)
    fridge_days: int = Field(ge=3, le=4)          # ile dni wytrzyma w lodówce po ugotowaniu
    freezable: bool
    freezer_tip: str | None = None
    microwave_tip: str | None = None              # None = jemy na zimno
    substitutes: dict[str, str] = {}              # składnik -> zamiennik (te same gramy)
    traits: list[Trait] = []                      # cechy całego dania (np. pikantne)

    @model_validator(mode="after")
    def _check(self):
        if any(g <= 0 for g in self.ingredients.values()):
            raise ValueError("gramatury muszą być dodatnie")
        if self.freezable and not self.freezer_tip:
            raise ValueError("przepis do mrożenia potrzebuje freezer_tip")
        unknown = set(self.substitutes) - set(self.ingredients)
        if unknown:
            raise ValueError(f"zamienniki dla składników spoza przepisu: {sorted(unknown)}")
        return self


class EnergyCfg(_Strict):
    window_days: int = Field(ge=7, le=90)
    training_kcal: float = Field(gt=0)
    correction: float = Field(ge=0.7, le=1.3)


class GoalCfg(_Strict):
    mode: Literal["maintain", "reduce", "garmin"]
    reduce_rate: Literal[0.10, 0.15]


class MacrosCfg(_Strict):
    protein_g_per_kg: float = Field(ge=0.8, le=2.5)
    fat_pct: float = Field(ge=15, le=40)


class LimitsCfg(_Strict):
    sodium_max_mg: float = Field(gt=0)
    potassium_min_mg: float = Field(ge=0)


class PlanCfg(_Strict):
    days: Literal[3, 4]
    round_g: int = Field(ge=1, le=25)


class Config(_Strict):
    energy: EnergyCfg
    goal: GoalCfg
    macros: MacrosCfg
    limits: LimitsCfg
    meals: dict[Meal, float]
    plan: PlanCfg

    @model_validator(mode="after")
    def _meals_sum(self):
        if set(self.meals) != set(MEAL_LABELS) or abs(sum(self.meals.values()) - 1) > 0.001:
            raise ValueError("meals: trzy posiłki, udziały sumują się do 1")
        return self
