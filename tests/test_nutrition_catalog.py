"""Moduł żywieniowy, etap 2: konfiguracja, baza produktów, przepisy, preferencje."""
import pytest
from pydantic import ValidationError

from conftest import EMAIL
from nutrition import catalog, energy, prefs
from nutrition.schema import MEAL_LABELS, Recipe

RECIPES = catalog.recipes()
FOODS = catalog.foods()
CFG = catalog.config()


# --- konfiguracja ------------------------------------------------------------

def test_config_defaults_match_energy_module():
    assert CFG.energy.window_days == energy.WINDOW_DAYS
    assert CFG.energy.training_kcal == energy.TRAINING_KCAL
    assert CFG.goal.reduce_rate in energy.REDUCE_RATES and CFG.goal.mode in energy.GOAL_MODES


# --- przepisy ----------------------------------------------------------------

@pytest.mark.parametrize("rid", sorted(RECIPES))
def test_recipe_is_normalized_and_dash_friendly(rid):
    r, n = RECIPES[rid], catalog.nutrition(RECIPES[rid].ingredients)
    assert 970 <= n.kcal <= 1030, f"{rid}: {n.kcal:.0f} kcal"
    # Dzień 2400 kcal z samych takich posiłków musi zmieścić się w limicie sodu.
    assert n.sodium_mg <= CFG.limits.sodium_max_mg * 1000 / 2400, f"{rid}: {n.sodium_mg:.0f} mg Na"
    assert set(r.ingredients) | set(r.substitutes.values()) <= set(FOODS)
    assert all(a != b for a, b in r.substitutes.items())
    if r.meal == "lunch":
        assert r.microwave_tip, "obiad jest do mikrofali"


def test_every_meal_has_a_choice():
    for meal in MEAL_LABELS:
        assert sum(r.meal == meal for r in RECIPES.values()) >= 2, meal


def test_typical_day_meets_potassium_target():
    """Najuboższy w potas zestaw (po jednym z każdego posiłku) przy 2400 kcal."""
    k = sum(CFG.meals[m] * 2.4 * min(catalog.nutrition(r.ingredients).potassium_mg
                                     for r in RECIPES.values() if r.meal == m) for m in MEAL_LABELS)
    assert k >= CFG.limits.potassium_min_mg


@pytest.mark.parametrize("bad", [
    {"fridge_days": 2},
    {"freezable": True},                        # bez freezer_tip
    {"substitutes": {"cebula": "czosnek"}},     # zamiennik składnika spoza przepisu
    {"ingredients": {"jablko": 0}},
    {"kolor": "zielony"},                       # nieznane pole
])
def test_recipe_schema_rejects(bad):
    base = {"name": "x", "meal": "breakfast", "ingredients": {"jablko": 100}, "steps": ["zjedz"],
            "fridge_days": 3, "freezable": False}
    with pytest.raises(ValidationError):
        Recipe.model_validate({**base, **bad})


def test_nutrition_sums_per_100g():
    n = catalog.nutrition({"jablko": 200, "sol": 1})
    assert n.kcal == pytest.approx(104) and n.sodium_mg == pytest.approx(2 + 387.58)


# --- ceny --------------------------------------------------------------------

def test_every_food_has_a_price_and_no_orphans():
    assert set(catalog.prices()) == set(FOODS)


def test_prices_have_dates_where_known():
    for fid, p in catalog.prices().items():
        for o in p.offers:
            assert (o.date is not None) == (o.source in ("paragon", "sklep", "gazetka", "artykul")), fid


def test_cost_counts_waste_and_used_part_of_package():
    b = catalog.prices()["banan"]
    o = b.offers[0]
    assert catalog.cost({"banan": 100}) == pytest.approx(o.price / o.grams * 100 / (1 - b.waste_pct / 100))
    assert catalog.cost({"banan": 200, "sol": 1}) > catalog.cost({"banan": 200})


# --- preferencje -------------------------------------------------------------

def test_disliked_food_is_swapped_when_recipe_has_substitute():
    c = prefs.apply("minestrone-z-fasola", RECIPES["minestrone-z-fasola"],
                    prefs.Prefs(dislike_foods={"seler_naciowy": "łykowaty"}))
    assert c.available and c.swaps == [("seler_naciowy", "papryka_czerwona")]
    assert "seler_naciowy" not in c.ingredients
    assert c.ingredients["papryka_czerwona"] == RECIPES["minestrone-z-fasola"].ingredients["seler_naciowy"]


def test_swap_merges_with_existing_ingredient():
    r = RECIPES["owsianka-nocna-z-jablkiem"]
    c = prefs.apply("x", r.model_copy(update={"ingredients": {**r.ingredients, "kefir": 50}}),
                    prefs.Prefs(dislike_foods={"jogurt_naturalny": ""}))
    assert c.ingredients["kefir"] == 50 + r.ingredients["jogurt_naturalny"]


def test_food_without_substitute_excludes_recipe():
    c = prefs.apply("zupa-z-soczewicy", RECIPES["zupa-z-soczewicy"],
                    prefs.Prefs(never_foods={"soczewica_czerwona": "wzdęcia"}))
    assert not c.available and "nie jesz" in c.excluded


def test_substitute_cannot_be_blocked_food():
    c = prefs.apply("chili-z-indykiem", RECIPES["chili-z-indykiem"],
                    prefs.Prefs(dislike_foods={"fasola_czerwona_puszka": ""}, never_foods={"fasola_biala_puszka": ""}))
    assert not c.available and "nie lubisz" in c.excluded


def test_spicy_trait_excludes_whole_dish():
    p = prefs.Prefs(dislike_traits={"pikantne": ""})
    assert all(c.available for c in prefs.choices(p))              # obecne przepisy są łagodne
    hot = RECIPES["chili-z-indykiem"].model_copy(update={"traits": ["pikantne"]})
    c = prefs.apply("x", hot, p)
    assert not c.available and "pikantne" in c.excluded


def test_food_trait_swaps_or_excludes():
    c = prefs.apply("chili-z-indykiem", RECIPES["chili-z-indykiem"], prefs.Prefs(dislike_traits={"straczki": ""}))
    assert not c.available and "strączki" in c.excluded            # zamiennik fasoli to też fasola
    c = prefs.apply("chili-z-indykiem", RECIPES["chili-z-indykiem"], prefs.Prefs(dislike_traits={"mieso": ""}))
    assert not c.available                                          # indyk -> kurczak, nadal mięso
    by_id = {c.id: c for c in prefs.choices(prefs.Prefs(dislike_traits={"owoce_morza": "", "ryby": ""}))}
    assert {i for i, c in by_id.items() if not c.available} == {"mintaj-w-pomidorach", "losos-z-komosa-i-brokulem"}
    assert by_id["salatka-z-tunczykiem-i-ziemniakami"].swaps == [("tunczyk_puszka", "ciecierzyca_puszka")]


def test_traits_of_dish():
    by_id = {c.id: c for c in prefs.choices(prefs.Prefs())}
    assert prefs.traits_of(by_id["chili-z-indykiem"]) == ["mieso", "drob", "straczki"]
    assert "laktoza" in prefs.traits_of(by_id["owsianka-nocna-z-jablkiem"])


def test_unknown_trait_is_rejected():
    with pytest.raises(ValueError):
        prefs.Prefs.model_validate({"dislike_traits": {"kolendra": ""}})


def test_disliked_recipe_and_notes():
    p = prefs.Prefs(dislike_recipes={"jaglanka-kakaowa-z-bananem": "znudziła się"},
                    recipe_notes={"chili-z-indykiem": "dolać wody przy podgrzewaniu"})
    by_id = {c.id: c for c in prefs.choices(p)}
    assert "znudziła się" in by_id["jaglanka-kakaowa-z-bananem"].excluded
    assert by_id["chili-z-indykiem"].available and by_id["chili-z-indykiem"].note.startswith("dolać")
    assert len(by_id) == len(RECIPES)


def test_prefs_roundtrip_and_validation():
    assert prefs.load(EMAIL) == prefs.Prefs()
    p = prefs.Prefs(dislike_foods={"seler_naciowy": ""}, general_notes="nie lubię kolendry")
    prefs.save(EMAIL, p)
    assert prefs.load(EMAIL) == p
    with pytest.raises(ValueError, match="kolendra"):
        prefs.save(EMAIL, prefs.Prefs(dislike_foods={"kolendra": ""}))


def test_prefs_load_drops_removed_ids():
    import store
    store.set_meta(EMAIL, prefs.META_KEY, {"dislike_foods": {"usuniety": "", "cebula": ""},
                                           "recipe_notes": {"stary-przepis": "x"}})
    assert prefs.load(EMAIL) == prefs.Prefs(dislike_foods={"cebula": ""})
