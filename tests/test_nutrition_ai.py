"""Etap 4: generator przepisów i szukacz „na mieście” – z atrapą Claude API (bez sieci)."""
import json
from datetime import timedelta
from types import SimpleNamespace as NS

import pytest

from conftest import EMAIL, TODAY
from nutrition import catalog, claude, finder, prefs, proposals

DAHL = {"name": "Dal z soczewicy ze szpinakiem", "meal": "lunch", "why": "Rozgrzewający, dużo potasu.",
        "ingredients": [{"food": "soczewica_czerwona", "grams": 150}, {"food": "cebula", "grams": 100},
                        {"food": "czosnek", "grams": 10}, {"food": "pomidory_krojone", "grams": 200},
                        {"food": "olej_rzepakowy", "grams": 10}, {"food": "curry", "grams": 3},
                        {"food": "szpinak_mrozony", "grams": 150}, {"food": "ryz_brazowy", "grams": 60}],
        "steps": ["Zeszklij cebulę.", "Dodaj resztę i duś 20 min."], "fridge_days": 4, "freezable": True,
        "freezer_tip": "Mroź w pudełku do 3 miesięcy.", "microwave_tip": "2–3 min na 800 W.",
        "substitutes": [{"food": "ryz_brazowy", "substitute": "kasza_gryczana"}]}
SALTY = {**DAHL, "name": "Słony dal", "ingredients": [*DAHL["ingredients"], {"food": "sol", "grams": 8}]}
MUSHROOM = {**DAHL, "name": "Gulasz grzybowy", "ingredients": [*DAHL["ingredients"], {"food": "pieczarki", "grams": 300}],
            "substitutes": []}


class FakeMessages:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def create(self, **kw):
        self.calls.append(kw)
        return self.replies.pop(0)


def text_msg(payload, stop="end_turn"):
    return NS(stop_reason=stop, content=[NS(type="text", text=json.dumps(payload))])


@pytest.fixture
def fake_claude(monkeypatch):
    """fake_claude(*replies) -> FakeMessages; klucz „ustawiony”, klient podmieniony."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")

    def install(*replies):
        m = FakeMessages(replies)
        monkeypatch.setattr(claude, "client", lambda: NS(beta=NS(messages=m)))
        return m
    return install


@pytest.fixture
def session(analyze):
    r = analyze(days=40)
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['session']}"}


# --- przeliczanie propozycji ------------------------------------------------------

def test_build_scales_to_1000_kcal_and_keeps_substitutes():
    item = proposals.build(DAHL, EMAIL, prefs.Prefs())
    r = item["recipe"]
    assert item["issues"] == []
    assert catalog.nutrition(r["ingredients"]).kcal == pytest.approx(1000, rel=0.03)
    assert r["substitutes"] == {"ryz_brazowy": "kasza_gryczana"} and r["freezable"]


def test_build_flags_sodium_and_dislikes():
    assert any("sodu" in i for i in proposals.build(SALTY, EMAIL, prefs.Prefs())["issues"])
    item = proposals.build(MUSHROOM, EMAIL, prefs.Prefs(dislike_traits={"grzyby": ""}))
    assert any("pieczarki" in i for i in item["issues"])


def test_build_cold_breakfast_and_not_freezable():
    raw = {**DAHL, "meal": "breakfast", "microwave_tip": " ", "freezable": True, "freezer_tip": ""}
    r = proposals.build(raw, EMAIL, prefs.Prefs())["recipe"]
    assert r["microwave_tip"] is None and not r["freezable"] and r["freezer_tip"] is None


# --- generator przez API ------------------------------------------------------------

def test_ai_disabled_without_key(client, session, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert client.post("/api/nutrition/state", headers=session, json={}).json()["ai"] is False
    r = client.post("/api/nutrition/propose", headers=session, json={})
    assert r.status_code == 422 and "ANTHROPIC_API_KEY" in r.json()["detail"]


def test_ai_disabled_without_package(client, session, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(claude, "anthropic", None)
    assert client.post("/api/nutrition/state", headers=session, json={}).json()["ai"] is False
    r = client.post("/api/nutrition/lookup", headers=session, json={"query": "kebab"})
    assert r.status_code == 422 and "pakietu" in r.json()["detail"]


def test_propose_accept_and_plan_uses_recipe(client, session, fake_claude):
    assert client.post("/api/nutrition/prefs", headers=session, json={
        "dislike_traits": {"grzyby": "nie"}, "general_notes": "lubię kminek"}).status_code == 200
    m = fake_claude(text_msg({"proposals": [DAHL, SALTY, MUSHROOM]}))
    r = client.post("/api/nutrition/propose", headers=session, json={"wish": "coś z soczewicą", "meal": "lunch"})
    assert r.status_code == 200, r.text
    props = r.json()["proposals"]
    assert [bool(p["issues"]) for p in props] == [False, True, True]

    call = m.calls[0]
    assert call["model"] == claude.MODEL and call["fallbacks"] == "default"
    assert call["output_config"]["format"]["type"] == "json_schema"
    prompt = call["messages"][0]["content"]
    assert "coś z soczewicą" in prompt and "grzyby" in prompt and "lubię kminek" in prompt
    assert "Chili z indykiem" in prompt                     # zna istniejące przepisy

    bad = client.post("/api/nutrition/proposal/accept", headers=session, json={"id": props[1]["id"]})
    assert bad.status_code == 422 and "sodu" in bad.json()["detail"]
    st = client.post("/api/nutrition/proposal/accept", headers=session, json={"id": props[0]["id"]}).json()
    mine = [r for r in st["recipes"] if r["mine"]]
    assert [r["name"] for r in mine] == [DAHL["name"]] and mine[0]["available"]
    assert [p["id"] for p in st["proposals"]] == [props[1]["id"], props[2]["id"]]

    start = (TODAY + timedelta(days=1)).isoformat()
    plan = client.post("/api/nutrition/plan", headers=session,
                       json={"start_date": start, "day_types": ["base"] * 3, "main_pots": 3, "mains": [mine[0]["id"]]})
    assert plan.status_code == 200, plan.text
    assert any(p["name"] == DAHL["name"] for p in plan.json()["plan"]["pots"])

    # notatki i „nie lubię” działają też dla własnych przepisów
    assert client.post("/api/nutrition/prefs", headers=session, json={
        "recipe_notes": {mine[0]["id"]: "dobre"}}).status_code == 200
    st = client.post("/api/nutrition/recipe/remove", headers=session, json={"id": mine[0]["id"]}).json()
    assert not any(r["mine"] for r in st["recipes"])
    assert client.post("/api/nutrition/recipe/remove", headers=session, json={"id": "chili-z-indykiem"}).status_code == 422


def test_reject_reason_goes_to_next_prompt(client, session, fake_claude):
    m = fake_claude(text_msg({"proposals": [DAHL]}), text_msg({"proposals": [DAHL]}))
    pid = client.post("/api/nutrition/propose", headers=session, json={}).json()["proposals"][0]["id"]
    r = client.post("/api/nutrition/proposal/reject", headers=session, json={"id": pid, "reason": "za mdłe"})
    assert r.json()["proposals"] == []
    client.post("/api/nutrition/propose", headers=session, json={})
    assert "za mdłe" in m.calls[1]["messages"][0]["content"]


def test_new_batch_replaces_old_proposals(client, session, fake_claude):
    fake_claude(text_msg({"proposals": [DAHL]}), text_msg({"proposals": [DAHL, DAHL]}))
    first = client.post("/api/nutrition/propose", headers=session, json={}).json()["proposals"]
    second = client.post("/api/nutrition/propose", headers=session, json={}).json()["proposals"]
    assert len(second) == 2 and first[0]["id"] not in {p["id"] for p in second}


def test_propose_errors(client, session, fake_claude):
    fake_claude(NS(stop_reason="refusal", content=[]), NS(stop_reason="end_turn", content=[NS(type="text", text="nie json")]))
    r = client.post("/api/nutrition/propose", headers=session, json={})
    assert r.status_code == 422 and "odmówił" in r.json()["detail"]
    r = client.post("/api/nutrition/propose", headers=session, json={})
    assert r.status_code == 422 and "formacie" in r.json()["detail"]
    assert client.post("/api/nutrition/propose", headers=session, json={"meal": "brunch"}).status_code == 422


def test_daily_limit(client, session, fake_claude, monkeypatch):
    monkeypatch.setattr(claude, "DAILY_LIMIT", 1)
    fake_claude(text_msg({"proposals": [DAHL]}), text_msg({"proposals": [DAHL]}))
    assert client.post("/api/nutrition/propose", headers=session, json={}).status_code == 200
    r = client.post("/api/nutrition/propose", headers=session, json={})
    assert r.status_code == 422 and "limit" in r.json()["detail"]


# --- szukacz „na mieście” --------------------------------------------------------------

REPORT = {"name": "Max Premium Burger", "serving": "1 kanapka (250 g)", "kcal": 642.4, "protein_g": 31.26,
          "fat_g": 33.0, "carbs_g": 52.0, "sodium_mg": 1180.4, "official": True,
          "source_url": "https://example.com/tabela.pdf", "note": ""}


def report_msg(data=REPORT):
    return NS(stop_reason="tool_use", content=[NS(type="text", text="Znalazłem."),
                                                 NS(type="tool_use", name="report_nutrition", input=data)])


def test_lookup_caches_and_resumes_pause_turn(client, session, fake_claude):
    m = fake_claude(NS(stop_reason="pause_turn", content=[NS(type="server_tool_use")]), report_msg())
    r = client.post("/api/nutrition/lookup", headers=session, json={"query": "  Max   Premium  "})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["kcal"] == 642 and d["sodium_mg"] == 1180 and d["official"] and not d["cached"]
    assert len(m.calls) == 2 and m.calls[1]["messages"][-1]["role"] == "assistant"
    tools = {t.get("name") for t in m.calls[0]["tools"]}
    assert tools == {"web_search", "report_nutrition"}

    again = client.post("/api/nutrition/lookup", headers=session, json={"query": "max premium"}).json()
    assert again["cached"] and len(m.calls) == 2                   # z pamięci, bez wywołania
    st = client.post("/api/nutrition/state", headers=session, json={}).json()
    assert st["lookups"][0]["query"] == "Max   Premium"


def test_lookup_counts_resume_once(fake_claude):
    import store
    store.init()
    fake_claude(NS(stop_reason="pause_turn", content=[]), report_msg())
    finder.lookup(EMAIL, "kebab")
    assert sum(store.get_meta(EMAIL, claude._META_KEY).values()) == 1


def test_lookup_errors_and_sanitizing(fake_claude):
    fake_claude(NS(stop_reason="end_turn", content=[NS(type="text", text="Nie wiem.")]),
                report_msg({**REPORT, "kcal": -5}), report_msg({**REPORT, "source_url": "javascript:alert(1)"}))
    with pytest.raises(ValueError, match="ręcznie"):
        finder.lookup(EMAIL, "coś")
    with pytest.raises(ValueError, match="błędne"):
        finder.lookup(EMAIL, "coś innego")
    assert finder.lookup(EMAIL, "trzecie")["source_url"] == ""
    with pytest.raises(ValueError):
        finder.lookup(EMAIL, "x" * 200)


def test_out_entry_keeps_sodium(client, session):
    r = client.post("/api/nutrition/out", headers=session, json={
        "date": TODAY.isoformat(), "meal": "extra", "name": "burger", "kcal": 640, "sodium_mg": 1180})
    assert r.status_code == 200 and r.json()["sodium_mg"] == 1180
