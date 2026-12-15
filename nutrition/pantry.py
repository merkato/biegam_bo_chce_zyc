"""Szafka: stan produktów, które leżą tygodniami (suche, puszki, przyprawy, tłuszcze, mrożonki).

Świeżych warzyw, nabiału i mięsa nie liczymy: kupujesz je pod plan i znikają w garnku.
Brak produktu w szafce = stan nieznany (lista zakupów działa wtedy jak dawniej),
0 g = „skończyło się”.

Stan zmieniają:
- „kupione” przy pozycji listy zakupów (dodaje całe opakowania, odznaczenie cofa),
- „Ugotowane” przy planie (zdejmuje zużyte składniki; tylko produkty o znanym stanie),
- paragon ze zdjęcia (Claude odczytuje pozycje, Ty poprawiasz, zapis dodaje do szafki
  i zapisuje ceny jako oferty „paragon” – idą przed prices.yaml),
- ręczna poprawka ilości.
"""
import base64
import json
import re
from datetime import date

import store

from . import catalog, claude

MAX_GRAMS = 100_000
MAX_IMAGE_BYTES = 5 * 1024 * 1024          # limit API na obraz; przeglądarka zmniejsza zdjęcie wcześniej
IMAGE_TYPES = ("image/jpeg", "image/png", "image/webp")


def tracked_foods() -> list[dict]:
    fs = catalog.foods()
    return [{"id": k, "name": f.name, "category": f.category}
            for k, f in sorted(fs.items(), key=lambda x: (x[1].category, x[1].name)) if catalog.tracked(k)]


def stock(email: str) -> dict[str, float]:
    """Znany stan śledzonych produktów (g części jadalnej)."""
    fs = catalog.foods()
    return {k: g for k, g in store.load_pantry(email).items() if k in fs and catalog.tracked(k)}


def listing(email: str) -> list[dict]:
    have = stock(email)
    return [{**f, "grams": round(have[f["id"]])} for f in tracked_foods() if f["id"] in have]


def _check(fid: str) -> None:
    if fid not in catalog.foods():
        raise ValueError("Nie ma takiego produktu w bazie.")
    if not catalog.tracked(fid):
        raise ValueError("Szafka liczy tylko suche, puszki, przyprawy, tłuszcze i mrożonki.")


def set_stock(email: str, fid: str, grams: float | None) -> None:
    _check(fid)
    if grams is not None and not 0 <= grams <= MAX_GRAMS:
        raise ValueError(f"Ilość od 0 do {MAX_GRAMS} g.")
    store.set_pantry(email, fid, grams)


# --- plan: kupione / ugotowane ----------------------------------------------

def _plan(email: str, start: str) -> dict:
    plan = store.load_plan(email, start)
    if plan is None:
        raise ValueError("Nie ma takiego planu.")
    return plan


def _items(plan: dict) -> dict[str, dict]:
    return {it["id"]: it for cat in plan.get("shopping", []) for it in cat["items"]}


def bought_grams(item: dict) -> float:
    """Ile części jadalnej przybywa po kupieniu pozycji: całe opakowania z paragonu
    albo (na wagę, bez ceny) tyle, ile brakowało."""
    r = item.get("receipt")
    p = catalog.prices().get(item["id"])
    if r and r.get("packages") and p:
        o = next((o for o in p.offers if o.name == r["offer"]), None)
        if o:
            return r["packages"] * o.grams * (1 - p.waste_pct / 100)
    return item.get("need", item["g"])


def set_bought(email: str, start: str, fid: str, on: bool) -> dict:
    """„Kupione” przy pozycji listy zakupów; przy produktach z szafki zmienia jej stan."""
    plan = _plan(email, start)
    item = _items(plan).get(fid)
    if item is None:
        raise ValueError("Tego produktu nie ma na liście zakupów.")
    bought = plan.setdefault("bought", {})
    if on and fid not in bought:
        g = round(bought_grams(item)) if catalog.tracked(fid) else 0
        if g:
            store.change_pantry(email, {fid: g})
        bought[fid] = g
    elif not on and fid in bought:
        g = bought.pop(fid)
        if g:
            store.change_pantry(email, {fid: -g})
    store.save_plan(email, start, plan)
    return plan


def set_cooked(email: str, start: str, on: bool) -> dict:
    """„Ugotowane”: zdejmuje ze szafki składniki garnków planu (tylko produkty o znanym stanie);
    odznaczenie oddaje dokładnie to, co zdjęto."""
    plan = _plan(email, start)
    if on and plan.get("cooked") is None:
        use = {fid: -it["g"] for fid, it in _items(plan).items() if fid in catalog.foods() and catalog.tracked(fid)}
        plan["cooked"] = store.change_pantry(email, use, only_known=True)
    elif not on and plan.get("cooked") is not None:
        store.change_pantry(email, {f: -d for f, d in plan["cooked"].items()})
        plan["cooked"] = None
    store.save_plan(email, start, plan)
    return plan


# --- paragon ze zdjęcia -------------------------------------------------------

SYSTEM = """Odczytujesz zdjęcie polskiego paragonu ze sklepu spożywczego dla aplikacji, która liczy koszt
posiłków i stan szafki. Dla każdej pozycji z towarem (bez torby, kaucji, sumy, podatków):
- text: skrót z paragonu dokładnie jak wydrukowany,
- name: czytelna nazwa produktu z marką i masą opakowania, np. "Makaron pełnoziarnisty penne 500 g",
- food_id: id pasującego produktu z listy albo "" (gdy żaden nie pasuje; nie zgaduj na siłę –
  mięta świeża to nie bazylia suszona; zioła suszone w torebce pasują do suszonych),
- loose: true dla towaru na wagę (np. "0,420 x 3,49"); wtedy count = kilogramy, package_g = 1000,
  unit_price = cena za kg,
- count: liczba sztuk/opakowań (albo kg na wagę),
- package_g: masa jednego opakowania w gramach z nazwy (puszki z zalewą: masa po odsączeniu, jeśli
  podana, np. "185 130g" -> 130); 0, gdy nie da się ustalić,
- unit_price: cena półkowa za sztukę (albo za kg) PRZED rabatem,
- discount: łączny rabat (OPUST) przypisany do tej pozycji, jako liczba dodatnia; 0 bez rabatu.
Rabat pod pozycją dotyczy pozycji bezpośrednio nad nim. Kwoty zapisuj kropką dziesiętną."""


def _schema() -> dict:
    line = {"type": "object", "additionalProperties": False,
            "required": ["text", "name", "food_id", "loose", "count", "package_g", "unit_price", "discount"],
            "properties": {"text": {"type": "string"}, "name": {"type": "string"}, "food_id": {"type": "string"},
                           "loose": {"type": "boolean"}, "count": {"type": "number"}, "package_g": {"type": "number"},
                           "unit_price": {"type": "number"}, "discount": {"type": "number"}}}
    return {"type": "object", "additionalProperties": False, "required": ["store", "date", "lines"],
            "properties": {"store": {"type": "string", "description": "sieć sklepów, np. Biedronka"},
                           "date": {"type": "string", "description": "RRRR-MM-DD albo pusty"},
                           "lines": {"type": "array", "items": line}}}


def _foods_list() -> str:
    return "\n".join(f"{k}: {f.name}" for k, f in sorted(catalog.foods().items()))


def _num(x, lo: float = 0, hi: float = 1e6) -> float:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return 0.0
    return min(hi, max(lo, x))


def _day(s: str) -> str:
    try:
        return date.fromisoformat(s).isoformat()
    except (TypeError, ValueError):
        return date.today().isoformat()


def clean(raw: dict) -> dict:
    """Odczyt (od Claude albo poprawiony przez użytkownika) -> sprawdzone pozycje."""
    fs = catalog.foods()
    lines = []
    for x in (raw.get("lines") or [])[:100]:
        fid = x.get("food_id") or ""
        loose = bool(x.get("loose"))
        name = str(x.get("name", ""))[:80].strip()
        if loose and name and not re.search(r"luz|na wagę", name, re.I):
            name += " (na wagę)"                   # receipt_line liczy takie oferty za masę
        line = {"text": str(x.get("text", ""))[:80], "name": name,
                "food_id": fid if fid in fs else "", "loose": loose,
                "count": _num(x.get("count"), 0, 1000), "package_g": 1000.0 if loose else _num(x.get("package_g"), 0, 50_000),
                "unit_price": _num(x.get("unit_price"), 0, 10_000), "discount": _num(x.get("discount"), 0, 10_000)}
        line["tracked"] = bool(line["food_id"]) and catalog.tracked(line["food_id"])
        line["food_name"] = fs[line["food_id"]].name if line["food_id"] else ""
        line["to_pantry"] = bool(x.get("to_pantry", line["tracked"])) and line["tracked"]
        lines.append(line)
    return {"store": re.sub(r"\s+", " ", str(raw.get("store") or "")).strip()[:40] or "sklep",
            "date": _day(raw.get("date", "")), "lines": lines}


def read_receipt(email: str, data: bytes, media_type: str) -> dict:
    if media_type not in IMAGE_TYPES:
        raise ValueError("Zdjęcie paragonu: JPEG, PNG albo WebP.")
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Zdjęcie jest puste albo za duże (do 5 MB).")
    content = [
        {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                     "data": base64.standard_b64encode(data).decode()}},
        {"type": "text", "text": "Produkty w bazie (id: nazwa):\n" + _foods_list() + "\n\nOdczytaj paragon."},
    ]
    msg = claude.call(email, max_tokens=8000, system=SYSTEM, messages=[{"role": "user", "content": content}],
                      output_config={"effort": "medium", "format": {"type": "json_schema", "schema": _schema()}})
    try:
        raw = json.loads(claude.texts(msg))
    except ValueError:
        raise ValueError("Nie udało się odczytać paragonu – zrób wyraźniejsze zdjęcie.")
    out = clean(raw)
    if not out["lines"]:
        raise ValueError("Na zdjęciu nie widać pozycji paragonu.")
    return out


def apply_receipt(email: str, raw: dict) -> dict:
    """Zapisuje ceny (cena półkowa + osobno po rabacie) i dodaje zaznaczone pozycje do szafki."""
    r = clean(raw)
    prices = catalog.prices()
    n_prices, added = 0, []
    for x in r["lines"]:
        fid = x["food_id"]
        if not fid or not x["count"]:
            continue
        if x["unit_price"] > 0 and x["package_g"] > 0 and x["name"]:
            base = {"store": r["store"], "name": x["name"], "grams": x["package_g"], "source": "paragon", "date": r["date"]}
            store.save_price_obs(fid, {**base, "price": round(x["unit_price"], 2), "promo": False})
            n_prices += 1
            unit_off = x["discount"] / x["count"]
            if 0 < unit_off < x["unit_price"]:
                store.save_price_obs(fid, {**base, "name": x["name"] + " (po rabacie)",
                                           "price": round(x["unit_price"] - unit_off, 2), "promo": True})
        if x["to_pantry"] and x["package_g"] > 0:
            waste = prices[fid].waste_pct if fid in prices else 0
            g = round(x["count"] * x["package_g"] * (1 - waste / 100))
            store.change_pantry(email, {fid: g})
            added.append({"name": x["food_name"], "grams": g})
    catalog.observe(store.load_price_obs())
    return {"prices": n_prices, "pantry": added}
