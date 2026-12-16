"""Szafka: stan zapasów, lista zakupów bez tego, co masz, „kupione”/„Ugotowane”, paragon ze zdjęcia."""
import base64
import json
from datetime import timedelta
from types import SimpleNamespace as NS

import pytest

import store
from conftest import EMAIL, TODAY
from nutrition import catalog, claude, pantry, planner, prefs
from test_nutrition_plan import plan

CHOICES = {c.id: c for c in prefs.choices(prefs.Prefs())}


@pytest.fixture(autouse=True)
def no_observed_prices():
    yield
    catalog.observe({})                      # ceny z paragonów nie przeciekają do innych testów


@pytest.fixture
def session(analyze):
    r = analyze(days=40)
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['session']}"}


def items(p):
    return {i["id"]: i for c in p["shopping"] for i in c["items"]}


# --- planer -------------------------------------------------------------------

def test_tracked_products():
    assert catalog.tracked("ryz_brazowy") and catalog.tracked("pieprz") and catalog.tracked("brokul_mrozony")
    assert not catalog.tracked("cebula") and not catalog.tracked("indyk_mielony")


def test_shopping_list_subtracts_known_stock():
    full = items(plan())
    need = full["pomidory_krojone"]["g"]
    it = items(plan(pantry={"pomidory_krojone": need + 50, "ryz_brazowy": 0}))
    assert it["pomidory_krojone"]["need"] == 0 and it["pomidory_krojone"]["receipt"] is None
    assert it["pomidory_krojone"]["buy"].startswith("masz w szafce")
    assert it["ryz_brazowy"]["need"] == full["ryz_brazowy"]["g"]           # 0 g = skończyło się, kupuj całość
    part = items(plan(pantry={"pomidory_krojone": 400}))["pomidory_krojone"]
    assert part["need"] == pytest.approx(need - 400, abs=5) and part["have"] == 400
    assert part["receipt"]["packages"] < full["pomidory_krojone"]["receipt"]["packages"]


def test_known_spice_stock_goes_to_receipt():
    assert items(plan())["oliwa"]["receipt"] is None                     # stan nieznany: „sprawdź w szafce”
    olive = items(plan(pantry={"oliwa": 0}))["oliwa"]
    assert olive["receipt"] and not olive["buy"].startswith("sprawdź")


def test_rotation_prefers_recipes_using_stock():
    soup, other = CHOICES["minestrone-z-fasola"], CHOICES["chili-z-indykiem"]
    used = {soup.id: "2026-12-01", other.id: "2026-11-29"}               # chili jedzone dawniej
    assert planner.rotation_key(other, used) < planner.rotation_key(soup, used)
    stock = {f: 10_000 for f in soup.ingredients if catalog.tracked(f)}
    assert planner.stock_coverage(soup, stock) == 1
    assert planner.rotation_key(soup, used, stock) < planner.rotation_key(other, used, stock)
    used[other.id] = "2026-11-01"                                        # ale bez przymusu: dawno niejedzone wygrywa
    assert planner.rotation_key(other, used, stock) < planner.rotation_key(soup, used, stock)


# --- API ------------------------------------------------------------------------

def test_pantry_set_and_validation(client, session):
    r = client.post("/api/nutrition/pantry/set", headers=session, json={"food_id": "ryz_brazowy", "grams": 800})
    assert r.status_code == 200 and r.json()["pantry"][0]["grams"] == 800
    assert client.post("/api/nutrition/pantry/set", headers=session, json={"food_id": "cebula", "grams": 5}).status_code == 422
    assert client.post("/api/nutrition/pantry/set", headers=session, json={"food_id": "xxx", "grams": 5}).status_code == 422
    r = client.post("/api/nutrition/pantry/set", headers=session, json={"food_id": "ryz_brazowy", "grams": None})
    assert r.json()["pantry"] == []
    st = client.post("/api/nutrition/state", headers=session, json={}).json()
    assert st["pantry"] == [] and any(f["id"] == "pieprz" for f in st["pantry_foods"])


def test_bought_and_cooked_change_stock(client, session):
    s1 = (TODAY + timedelta(days=1)).isoformat()
    p = client.post("/api/nutrition/plan", headers=session, json={"start_date": s1, "day_types": ["base"] * 3}).json()["plan"]
    it = items(p)
    dry = next(i for i in it.values() if catalog.tracked(i["id"]) and i["receipt"] and i["receipt"]["packages"])
    fresh = next(i for i in it.values() if not catalog.tracked(i["id"]))

    def bought(fid, on):
        return client.post("/api/nutrition/plan/bought", headers=session, json={"start": s1, "food_id": fid, "on": on}).json()

    st = bought(dry["id"], True)
    have = {x["id"]: x["grams"] for x in st["pantry"]}
    assert have[dry["id"]] == round(pantry.bought_grams(dry)) >= dry["g"]
    assert dry["id"] in st["plan"]["bought"]
    st = bought(dry["id"], True)                                          # drugi raz nic nie dodaje
    assert {x["id"]: x["grams"] for x in st["pantry"]}[dry["id"]] == have[dry["id"]]
    st = bought(fresh["id"], True)                                        # świeże: tylko odhaczenie
    assert st["plan"]["bought"][fresh["id"]] == 0 and fresh["id"] not in {x["id"] for x in st["pantry"]}

    st = client.post("/api/nutrition/plan/cooked", headers=session, json={"start": s1, "on": True}).json()
    left = {x["id"]: x["grams"] for x in st["pantry"]}[dry["id"]]
    assert left == pytest.approx(have[dry["id"]] - dry["g"], abs=1)
    assert st["plan"]["cooked"] == {dry["id"]: pytest.approx(-dry["g"], abs=1)}   # tylko produkty o znanym stanie
    st = client.post("/api/nutrition/plan/cooked", headers=session, json={"start": s1, "on": False}).json()
    assert {x["id"]: x["grams"] for x in st["pantry"]}[dry["id"]] == have[dry["id"]]
    st = bought(dry["id"], False)
    assert {x["id"]: x["grams"] for x in st["pantry"]}[dry["id"]] == 0
    assert client.post("/api/nutrition/plan/bought", headers=session,
                       json={"start": s1, "food_id": "nie_ma", "on": True}).status_code == 422


def test_next_plan_uses_stock(client, session):
    s1 = (TODAY + timedelta(days=1)).isoformat()
    p = client.post("/api/nutrition/plan", headers=session, json={"start_date": s1, "day_types": ["base"] * 3}).json()["plan"]
    dry = next(i for i in items(p).values() if catalog.tracked(i["id"]) and i["receipt"])
    client.post("/api/nutrition/pantry/set", headers=session, json={"food_id": dry["id"], "grams": 50_000})
    p = client.post("/api/nutrition/plan", headers=session, json={"start_date": s1, "day_types": ["base"] * 3}).json()["plan"]
    assert items(p)[dry["id"]]["need"] == 0


# --- paragon -----------------------------------------------------------------------

RECEIPT = {"store": "Biedronka", "date": "2026-12-15", "lines": [
    {"text": "Banan Luz", "name": "Banany", "food_id": "banan", "loose": True, "count": 0.96,
     "package_g": 0, "unit_price": 6.99, "discount": 2.88},
    {"text": "MakPełnoPenPas500g", "name": "Makaron pełnoziarnisty penne 500 g", "food_id": "makaron_pelnoziarnisty",
     "loose": False, "count": 2, "package_g": 500, "unit_price": 4.59, "discount": 1.46},
    {"text": "MIĘTA XL VITAL FRESH", "name": "Mięta świeża", "food_id": "", "loose": False, "count": 1,
     "package_g": 0, "unit_price": 7.99, "discount": 0},
    {"text": "Pieprz Culineo 80g", "name": "Pieprz czarny Culineo 80 g", "food_id": "pieprz", "loose": False,
     "count": 1, "package_g": 80, "unit_price": 3.25, "discount": 0},
]}


@pytest.fixture
def fake_claude(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")

    def install(payload):
        calls = []

        def create(**kw):
            calls.append(kw)
            return NS(stop_reason="end_turn", content=[NS(type="text", text=json.dumps(payload))])
        monkeypatch.setattr(claude, "client", lambda: NS(beta=NS(messages=NS(create=create))))
        return calls
    return install


def test_receipt_read_and_apply(client, session, fake_claude):
    calls = fake_claude(RECEIPT)
    img = base64.b64encode(b"\xff\xd8\xff fake jpeg").decode()
    r = client.post("/api/nutrition/receipt/read", headers=session, json={"image": img, "media_type": "image/jpeg"})
    assert r.status_code == 200
    rd = r.json()
    block = calls[0]["messages"][0]["content"][0]
    assert block["type"] == "image" and block["source"]["data"] == img
    assert calls[0]["output_config"]["format"]["type"] == "json_schema"
    by = {x["text"]: x for x in rd["lines"]}
    assert by["Banan Luz"]["package_g"] == 1000 and by["Banan Luz"]["name"].endswith("(na wagę)")
    assert not by["Banan Luz"]["to_pantry"] and by["MakPełnoPenPas500g"]["to_pantry"]
    assert by["MIĘTA XL VITAL FRESH"]["food_id"] == ""

    by["Pieprz Culineo 80g"]["to_pantry"] = False                         # użytkownik odznacza
    lines = [{k: v for k, v in x.items() if k not in ("tracked", "food_name")} for x in rd["lines"]]
    r = client.post("/api/nutrition/receipt/apply", headers=session, json={**rd, "lines": lines})
    assert r.status_code == 200
    assert r.json()["result"] == {"prices": 3, "pantry": [{"name": catalog.foods()["makaron_pelnoziarnisty"].name, "grams": 1000}]}
    assert [x["id"] for x in r.json()["pantry"]] == ["makaron_pelnoziarnisty"]

    p = catalog.prices()["makaron_pelnoziarnisty"]
    assert p.offers[0].source == "paragon" and p.offers[0].price == 4.59 and not p.offers[0].promo
    promo = next(o for o in p.offers if o.promo and o.source == "paragon")
    assert promo.price == pytest.approx(4.59 - 0.73)
    banana = catalog.prices()["banan"].offers[0]
    assert banana.price == 6.99 and banana.grams == 1000
    # cena z paragonu jest ceną odniesienia w koszcie
    assert planner.receipt_line("pieprz", 40)["price"] == 3.25


def test_receipt_image_checks(client, session, fake_claude):
    fake_claude(RECEIPT)
    bad = client.post("/api/nutrition/receipt/read", headers=session, json={"image": "!!!", "media_type": "image/jpeg"})
    assert bad.status_code == 422
    gif = client.post("/api/nutrition/receipt/read", headers=session,
                      json={"image": base64.b64encode(b"GIF").decode(), "media_type": "image/gif"})
    assert gif.status_code == 422 and "JPEG" in gif.json()["detail"]


def test_price_observations_order():
    store.save_price_obs("pieprz", {"store": "A", "name": "stara", "price": 3.0, "grams": 80, "source": "paragon",
                                    "date": "2026-11-01", "promo": False})
    store.save_price_obs("pieprz", {"store": "A", "name": "nowa promo", "price": 2.0, "grams": 80, "source": "paragon",
                                    "date": "2026-12-20", "promo": True})
    store.save_price_obs("pieprz", {"store": "B", "name": "nowa", "price": 4.0, "grams": 80, "source": "paragon",
                                    "date": "2026-12-10", "promo": False})
    assert [o["name"] for o in store.load_price_obs()["pieprz"]][:3] == ["nowa", "stara", "nowa promo"]


# --- dania gotowe (mrożonki z Lidla) -------------------------------------------------

def test_ready_meal_values_from_label():
    n = catalog.ready_portion(catalog.ready_meals()["penne-gorgonzola"])
    assert round(n.kcal) == 480 and n.sodium_mg == pytest.approx(1125)      # 375 g, sól 0,75 g/100 g
    assert round(catalog.ready_portion(catalog.ready_meals()["farfalle-srodziemnomorskie"]).kcal) == 375


def test_ready_meal_goes_to_freezer_and_plan(client, session):
    st = client.post("/api/nutrition/state", headers=session, json={}).json()
    penne = next(m for m in st["ready_meals"] if m["id"] == "penne-gorgonzola")
    assert penne["kcal"] == 480 and penne["cost"] == 6.5 and penne["estimated"]
    r = client.post("/api/nutrition/freezer/ready", headers=session, json={"id": "penne-gorgonzola", "packs": 2})
    frz = r.json()["freezer"]
    assert len(frz) == 4 and all(x["ready"] and x["recipe_id"] == "gotowe:penne-gorgonzola" for x in frz)
    s1 = (TODAY + timedelta(days=1)).isoformat()
    p = client.post("/api/nutrition/plan", headers=session,
                    json={"start_date": s1, "day_types": ["base"] * 3, "main_pots": 2}).json()["plan"]
    boxes = [b for d in p["days"] for b in d["boxes"].values() if b["source"] == "freezer"]
    assert len(boxes) == 2 and all(b["ready"] and b["kcal"] == 480 and b["cost"] == 6.5 for b in boxes)
    day = next(d for d in p["days"] if any(b["source"] == "freezer" for b in d["boxes"].values()))
    assert abs(sum(b["kcal"] for b in day["boxes"].values()) - day["kcal"]) <= 3   # świeże pudełka domykają dzień
    # ponowne ułożenie planu nie kasuje kupionych porcji
    st = client.post("/api/nutrition/plan", headers=session, json={"start_date": s1, "day_types": ["base"] * 3}).json()
    assert sum(x["ready"] for x in st["freezer"]) == 4


def test_ready_meal_validation(client, session):
    def add(**kw):
        return client.post("/api/nutrition/freezer/ready", headers=session, json={"id": "bami-goreng", **kw})
    assert client.post("/api/nutrition/freezer/ready", headers=session, json={"id": "paella"}).status_code == 422
    assert add(packs=0).status_code == 422 and add(packs=11).status_code == 422
    assert add(eat_by="2020-01-01").status_code == 422
    ok = add(eat_by=(TODAY + timedelta(days=200)).isoformat())
    assert ok.status_code == 200 and ok.json()["freezer"][0]["eat_by"] == (TODAY + timedelta(days=200)).isoformat()


def test_ready_meal_disliked_traits(client, session):
    client.post("/api/nutrition/prefs", headers=session, json={"dislike_traits": {"laktoza": ""}})
    st = client.post("/api/nutrition/state", headers=session, json={}).json()
    by = {m["id"]: m for m in st["ready_meals"]}
    assert by["penne-gorgonzola"]["disliked"] == ["Nabiał z laktozą"] and by["farfalle-srodziemnomorskie"]["disliked"] == []
