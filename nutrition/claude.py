"""Wspólny klient Claude API dla generatora przepisów i szukacza „na mieście”.

Klucz: zmienna ANTHROPIC_API_KEY (na serwerze z /etc/biegam.env, ładowanego
przez systemd). Bez klucza albo bez pakietu anthropic obie funkcje są
wyłączone, a reszta aplikacji działa.

Dzienny limit wywołań na użytkownika chroni przed przypadkowym klikaniem
(każde wywołanie kosztuje).
"""
import logging
import os
import threading
from datetime import date
from functools import lru_cache

try:                       # bez pakietu aplikacja działa, tylko funkcje Claude są ukryte
    import anthropic
except ImportError:
    anthropic = None

import store

log = logging.getLogger(__name__)

MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"   # odmowa modelu -> automatyczny drugi model
DAILY_LIMIT = 30
TIMEOUT_S = 150                                     # gunicorn ma --timeout 180
_META_KEY = "ai_calls"
_lock = threading.Lock()


def enabled() -> bool:
    return anthropic is not None and bool(os.environ.get("ANTHROPIC_API_KEY"))


@lru_cache
def client():
    return anthropic.Anthropic(timeout=TIMEOUT_S, max_retries=1)


def _count_call(email: str, today: date) -> None:
    with _lock:
        used = store.get_meta(email, _META_KEY, {}) or {}
        n = used.get(today.isoformat(), 0)
        if n >= DAILY_LIMIT:
            raise ValueError(f"Dzisiejszy limit zapytań do Claude ({DAILY_LIMIT}) wyczerpany – spróbuj jutro.")
        store.set_meta(email, _META_KEY, {today.isoformat(): n + 1})


def call(email: str, count: bool = True, **kwargs):
    """Jedno wywołanie Messages API (beta: fallback po odmowie). Błędy jako ValueError z polskim opisem."""
    if anthropic is None:
        raise ValueError("Brak pakietu anthropic na serwerze (pip install -r requirements.txt) – ta funkcja jest wyłączona.")
    if not enabled():
        raise ValueError("Brak klucza Claude API (ANTHROPIC_API_KEY) – ta funkcja jest wyłączona.")
    if count:                                       # wznowienie po pause_turn to to samo zapytanie
        _count_call(email, date.today())
    try:
        msg = client().beta.messages.create(model=MODEL, betas=[FALLBACK_BETA], fallbacks="default", **kwargs)
    except anthropic.AuthenticationError:
        raise ValueError("Klucz Claude API jest nieprawidłowy.")
    except anthropic.RateLimitError:
        raise ValueError("Claude API: za dużo zapytań naraz – spróbuj za minutę.")
    except anthropic.APIStatusError as e:
        log.warning("Claude API %s: %s (request %s)", e.status_code, e.message, getattr(e, "request_id", None))
        raise ValueError(f"Claude API zwróciło błąd {e.status_code} – spróbuj później.")
    except anthropic.APIConnectionError:
        raise ValueError("Brak połączenia z Claude API (albo przekroczony czas) – spróbuj później.")
    if msg.stop_reason == "refusal":
        raise ValueError("Claude odmówił odpowiedzi na to zapytanie – spróbuj sformułować je inaczej.")
    return msg


def texts(msg) -> str:
    return "".join(b.text for b in msg.content if b.type == "text")
