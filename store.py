"""Lokalna baza SQLite: wszystko, co już raz pobraliśmy z Garmina.

Dane z przeszłości są niezmienne (wczorajsze HRV, zakończony bieg), więc
pobieramy je raz. Dashboard czyta stąd, a do Garmina idą tylko braki.
"""
import json
import os
import sqlite3
import time
import zlib
from contextlib import contextmanager
from pathlib import Path

DATA_DIR = Path(os.getenv("BIEGAM_DATA_DIR", Path(__file__).parent / "data"))
DB_PATH = DATA_DIR / "biegam.sqlite3"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    email       TEXT PRIMARY KEY,
    salt        BLOB NOT NULL,
    pw_digest   BLOB NOT NULL,
    created_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS activities (
    email        TEXT NOT NULL,
    activity_id  INTEGER NOT NULL,
    start_date   TEXT NOT NULL,          -- YYYY-MM-DD (czas lokalny)
    raw          TEXT NOT NULL,          -- JSON z listy aktywności
    PRIMARY KEY (email, activity_id)
);
CREATE INDEX IF NOT EXISTS ix_activities_date ON activities(email, start_date);
CREATE TABLE IF NOT EXISTS activity_details (
    email        TEXT NOT NULL,
    activity_id  INTEGER NOT NULL,
    raw          BLOB NOT NULL,          -- JSON skompresowany zlib
    fetched_at   REAL NOT NULL,
    PRIMARY KEY (email, activity_id)
);
CREATE TABLE IF NOT EXISTS activity_derived (
    email        TEXT NOT NULL,
    activity_id  INTEGER NOT NULL,
    data         TEXT NOT NULL,          -- JSON z metrics.derive_run (z wersją)
    PRIMARY KEY (email, activity_id)
);
CREATE TABLE IF NOT EXISTS daily (
    email           TEXT NOT NULL,
    date            TEXT NOT NULL,
    hrv             REAL,
    rhr             REAL,
    hrv_fetched_at  REAL,                -- NULL = jeszcze nie pytaliśmy
    rhr_fetched_at  REAL,
    PRIMARY KEY (email, date)
);
CREATE TABLE IF NOT EXISTS web_sessions (
    token_hash  TEXT PRIMARY KEY,        -- sha256 tokenu; sam token zna tylko przeglądarka
    email       TEXT NOT NULL,
    expires_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS devices (
    token_hash  TEXT PRIMARY KEY,        -- sha256 ciasteczka zapamiętanego urządzenia
    email       TEXT NOT NULL,
    expires_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS nutrition_plans (
    email       TEXT NOT NULL,
    start       TEXT NOT NULL,           -- dzień gotowania (YYYY-MM-DD)
    created_at  REAL NOT NULL,
    data        TEXT NOT NULL,           -- JSON z nutrition.planner.build_plan
    PRIMARY KEY (email, start)
);
CREATE TABLE IF NOT EXISTS nutrition_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    email       TEXT NOT NULL,
    date        TEXT NOT NULL,
    meal        TEXT NOT NULL,           -- breakfast/lunch/dinner/extra
    source      TEXT NOT NULL,           -- box („ptaszek”) albo out („na mieście”)
    data        TEXT NOT NULL,           -- JSON
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_nutrition_log ON nutrition_log(email, date);
CREATE TABLE IF NOT EXISTS freezer (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    email          TEXT NOT NULL,
    recipe_id      TEXT NOT NULL,
    frozen_on      TEXT NOT NULL,        -- dzień gotowania planu, z którego jest porcja
    eat_by         TEXT NOT NULL,
    source_plan    TEXT NOT NULL,
    status         TEXT NOT NULL,        -- in / reserved (wzięta do planu) / gone (wyjęta, wyrzucona)
    reserved_plan  TEXT,
    reserved_day   TEXT,
    data           TEXT NOT NULL         -- JSON: name, meal, kcal, per_kcal, gone_reason
);
CREATE INDEX IF NOT EXISTS ix_freezer ON freezer(email, status);
CREATE TABLE IF NOT EXISTS user_recipes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    email       TEXT NOT NULL,
    status      TEXT NOT NULL,           -- proposed / accepted / rejected / removed
    data        TEXT NOT NULL,           -- JSON: recipe (schemat Recipe), why, issues, wish
    note        TEXT NOT NULL DEFAULT '',-- powód „nie” (trafia do kolejnych zapytań)
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_user_recipes ON user_recipes(email, status);
CREATE TABLE IF NOT EXISTS out_lookup (
    email       TEXT NOT NULL,
    qkey        TEXT NOT NULL,           -- zapytanie po normalizacji (małe litery, pojedyncze spacje)
    data        TEXT NOT NULL,           -- JSON: wartości, źródło, official
    created_at  REAL NOT NULL,
    PRIMARY KEY (email, qkey)
);
CREATE TABLE IF NOT EXISTS pantry (
    email       TEXT NOT NULL,
    food_id     TEXT NOT NULL,           -- id z foods.yaml (tylko produkty „do szafki”: suche, przyprawy, mrożonki)
    grams       REAL NOT NULL,           -- część jadalna; brak wiersza = stan nieznany (≠ 0 g)
    updated_at  REAL NOT NULL,
    PRIMARY KEY (email, food_id)
);
CREATE TABLE IF NOT EXISTS price_obs (
    food_id     TEXT NOT NULL,           -- ceny sklepowe są wspólne dla wszystkich użytkowników
    store       TEXT NOT NULL,
    name        TEXT NOT NULL,           -- nazwa oferty (z paragonu, po poprawkach)
    promo       INTEGER NOT NULL,        -- 0 = cena półkowa, 1 = po rabacie
    data        TEXT NOT NULL,           -- JSON oferty jak w prices.yaml (source: paragon)
    day         TEXT NOT NULL,
    PRIMARY KEY (food_id, store, name, promo)
);
CREATE TABLE IF NOT EXISTS training_plans (
    email   TEXT NOT NULL,
    monday  TEXT NOT NULL,               -- poniedziałek tygodnia (YYYY-MM-DD)
    data    TEXT NOT NULL,               -- JSON z training.engine.plan_week (z wersją)
    PRIMARY KEY (email, monday)
);
CREATE TABLE IF NOT EXISTS training_weeks (
    email   TEXT NOT NULL,
    monday  TEXT NOT NULL,
    data    TEXT NOT NULL,               -- JSON: grafik zmian na 7 dni, miejsce
    PRIMARY KEY (email, monday)
);
CREATE TABLE IF NOT EXISTS training_days (
    email   TEXT NOT NULL,
    date    TEXT NOT NULL,
    data    TEXT NOT NULL,               -- JSON: feeling, minutes
    PRIMARY KEY (email, date)
);
CREATE TABLE IF NOT EXISTS garmin_workouts (
    email   TEXT NOT NULL,
    date    TEXT NOT NULL,
    data    TEXT NOT NULL,               -- JSON: treningi utworzone przez nas w Garmin Connect (id, stan)
    PRIMARY KEY (email, date)
);
CREATE TABLE IF NOT EXISTS meta (
    scope  TEXT NOT NULL,                -- e-mail albo '*' dla całej aplikacji
    key    TEXT NOT NULL,
    value  TEXT,
    PRIMARY KEY (scope, key)
);
"""


# Grupy danych dziennych: każda ma własny znacznik `<grupa>_fetched_at`,
# bo każdą pobieramy osobnym zapytaniem zakresowym.
DAILY_GROUPS = {
    "hrv": ("hrv",),
    "rhr": ("rhr",),
    "weight": ("weight", "body_fat", "muscle_mass"),
    "pred": ("pred_5k", "pred_10k", "pred_hm"),
    "energy": ("kcal_active", "kcal_bmr"),   # wydatek dzienny z Garmina (suma = całkowity)
}
DAILY_COLUMNS = tuple(c for cols in DAILY_GROUPS.values() for c in cols)


def init() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(DATA_DIR, 0o700)
    except OSError:
        pass
    with connect() as db:
        db.executescript(_SCHEMA)
        # Migracja: dokładamy kolumny grup dziennych, których jeszcze nie ma.
        have = {r["name"] for r in db.execute("PRAGMA table_info(daily)")}
        for group, cols in DAILY_GROUPS.items():
            for col in (*cols, f"{group}_fetched_at"):
                if col not in have:
                    db.execute(f"ALTER TABLE daily ADD COLUMN {col} REAL")


@contextmanager
def connect():
    db = sqlite3.connect(DB_PATH, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    try:
        with db:  # transakcja: commit albo rollback
            yield db
    finally:
        db.close()


# --- meta ---------------------------------------------------------------

def get_meta(scope: str, key: str, default=None):
    with connect() as db:
        row = db.execute("SELECT value FROM meta WHERE scope=? AND key=?", (scope, key)).fetchone()
    return json.loads(row["value"]) if row else default


def set_meta(scope: str, key: str, value) -> None:
    with connect() as db:
        db.execute(
            "INSERT INTO meta(scope, key, value) VALUES (?, ?, ?) "
            "ON CONFLICT(scope, key) DO UPDATE SET value=excluded.value",
            (scope, key, json.dumps(value)),
        )


# --- users --------------------------------------------------------------

def get_user(email: str):
    with connect() as db:
        return db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()


def upsert_user(email: str, salt: bytes, pw_digest: bytes) -> None:
    with connect() as db:
        db.execute(
            "INSERT INTO users(email, salt, pw_digest, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(email) DO UPDATE SET salt=excluded.salt, pw_digest=excluded.pw_digest",
            (email, salt, pw_digest, time.time()),
        )


# --- activities ---------------------------------------------------------

def save_activities(email: str, activities: list[dict]) -> int:
    rows = []
    for a in activities:
        act_id, start = a.get("activityId"), str(a.get("startTimeLocal") or "")
        if act_id is None or len(start) < 10:
            continue
        rows.append((email, int(act_id), start[:10], json.dumps(a)))
    with connect() as db:
        db.executemany(
            "INSERT INTO activities(email, activity_id, start_date, raw) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(email, activity_id) DO UPDATE SET start_date=excluded.start_date, raw=excluded.raw",
            rows,
        )
    return len(rows)


def load_activities(email: str, start: str, end: str) -> list[dict]:
    with connect() as db:
        rows = db.execute(
            "SELECT raw FROM activities WHERE email=? AND start_date BETWEEN ? AND ? ORDER BY start_date",
            (email, start, end),
        ).fetchall()
    return [json.loads(r["raw"]) for r in rows]


# --- activity details ---------------------------------------------------

def missing_details(email: str, activity_ids: list[int]) -> list[int]:
    if not activity_ids:
        return []
    with connect() as db:
        have = {
            r["activity_id"]
            for r in db.execute(
                f"SELECT activity_id FROM activity_details WHERE email=? AND activity_id IN ({','.join('?' * len(activity_ids))})",
                (email, *activity_ids),
            )
        }
    return [i for i in activity_ids if i not in have]


def save_details(email: str, activity_id: int, details: dict) -> None:
    blob = zlib.compress(json.dumps(details).encode(), 6)
    with connect() as db:
        db.execute(
            "INSERT OR REPLACE INTO activity_details(email, activity_id, raw, fetched_at) VALUES (?, ?, ?, ?)",
            (email, int(activity_id), blob, time.time()),
        )


def load_details(email: str, activity_id: int) -> dict | None:
    with connect() as db:
        row = db.execute(
            "SELECT raw FROM activity_details WHERE email=? AND activity_id=?", (email, int(activity_id))
        ).fetchone()
    return json.loads(zlib.decompress(row["raw"])) if row else None


def load_derived(email: str, activity_ids: list[int]) -> dict[int, dict]:
    if not activity_ids:
        return {}
    with connect() as db:
        rows = db.execute(
            f"SELECT activity_id, data FROM activity_derived WHERE email=? AND activity_id IN ({','.join('?' * len(activity_ids))})",
            (email, *activity_ids),
        ).fetchall()
    return {r["activity_id"]: json.loads(r["data"]) for r in rows}


def save_derived(email: str, activity_id: int, data: dict) -> None:
    with connect() as db:
        db.execute(
            "INSERT OR REPLACE INTO activity_derived(email, activity_id, data) VALUES (?, ?, ?)",
            (email, int(activity_id), json.dumps(data)),
        )


# --- daily (HRV, tętno spoczynkowe) -------------------------------------

def daily_fetch_times(email: str, start: str, end: str, group: str) -> dict[str, float | None]:
    """{data: kiedy pobrano grupę `group`} dla dni, które są w bazie."""
    assert group in DAILY_GROUPS
    with connect() as db:
        rows = db.execute(
            f"SELECT date, {group}_fetched_at AS t FROM daily WHERE email=? AND date BETWEEN ? AND ?",
            (email, start, end),
        ).fetchall()
    return {r["date"]: r["t"] for r in rows}


def save_daily(email: str, group: str, values: dict) -> None:
    """Zapisuje grupę dla podanych dni (także None = „Garmin nie ma danych”).

    `values`: {data: wartość} dla grup jednokolumnowych albo {data: {kolumna: wartość}}.
    """
    cols = DAILY_GROUPS[group]
    now = time.time()
    rows = []
    for d, v in values.items():
        v = v if isinstance(v, dict) else {cols[0]: v}
        rows.append((email, d, *(v.get(c) for c in cols), now))
    names = ", ".join(cols)
    updates = ", ".join(f"{c}=excluded.{c}" for c in (*cols, f"{group}_fetched_at"))
    with connect() as db:
        db.executemany(
            f"INSERT INTO daily(email, date, {names}, {group}_fetched_at) "
            f"VALUES (?, ?, {', '.join('?' * len(cols))}, ?) "
            f"ON CONFLICT(email, date) DO UPDATE SET {updates}",
            rows,
        )


def load_daily(email: str, start: str, end: str) -> list[dict]:
    with connect() as db:
        rows = db.execute(
            f"SELECT date, {', '.join(DAILY_COLUMNS)} FROM daily WHERE email=? AND date BETWEEN ? AND ? ORDER BY date",
            (email, start, end),
        ).fetchall()
    return [dict(r) for r in rows]


# --- sesje przeglądarki (żeby nie trzymać hasła po analizie) ------------

def save_web_session(token_hash: str, email: str, expires_at: float) -> None:
    with connect() as db:
        db.execute("DELETE FROM web_sessions WHERE expires_at < ?", (time.time(),))
        db.execute("INSERT OR REPLACE INTO web_sessions VALUES (?, ?, ?)", (token_hash, email, expires_at))


def web_session_email(token_hash: str) -> str | None:
    with connect() as db:
        row = db.execute("SELECT email FROM web_sessions WHERE token_hash=? AND expires_at >= ?",
                         (token_hash, time.time())).fetchone()
    return row["email"] if row else None


def delete_web_session(token_hash: str) -> None:
    with connect() as db:
        db.execute("DELETE FROM web_sessions WHERE token_hash=?", (token_hash,))


# --- zapamiętane urządzenia ---------------------------------------------------

def save_device(token_hash: str, email: str, expires_at: float) -> None:
    with connect() as db:
        db.execute("DELETE FROM devices WHERE expires_at < ?", (time.time(),))
        db.execute("INSERT INTO devices VALUES (?, ?, ?)", (token_hash, email, expires_at))


def device_email(token_hash: str) -> str | None:
    with connect() as db:
        row = db.execute("SELECT email FROM devices WHERE token_hash=? AND expires_at >= ?",
                         (token_hash, time.time())).fetchone()
    return row["email"] if row else None


def delete_device(token_hash: str) -> None:
    with connect() as db:
        db.execute("DELETE FROM devices WHERE token_hash=?", (token_hash,))


def delete_devices(email: str) -> None:
    with connect() as db:
        db.execute("DELETE FROM devices WHERE email=?", (email,))


# --- trening: plany, grafik, dni --------------------------------------------

_TRAINING = {"training_plans": "monday", "training_weeks": "monday", "training_days": "date",
             "garmin_workouts": "date"}


def save_training(table: str, email: str, day: str, data: dict) -> None:
    key = _TRAINING[table]
    with connect() as db:
        db.execute(f"INSERT OR REPLACE INTO {table}(email, {key}, data) VALUES (?, ?, ?)", (email, day, json.dumps(data)))


def load_training(table: str, email: str, start: str, end: str) -> dict[str, dict]:
    """{data: JSON} z zakresu (włącznie)."""
    key = _TRAINING[table]
    with connect() as db:
        rows = db.execute(f"SELECT {key} AS day, data FROM {table} WHERE email=? AND {key} BETWEEN ? AND ? ORDER BY {key}",
                          (email, start, end)).fetchall()
    return {r["day"]: json.loads(r["data"]) for r in rows}


def delete_training(table: str, email: str, day: str) -> None:
    with connect() as db:
        db.execute(f"DELETE FROM {table} WHERE email=? AND {_TRAINING[table]}=?", (email, day))


# --- żywienie: plany i dziennik ------------------------------------------

def save_plan(email: str, start: str, data: dict) -> None:
    with connect() as db:
        db.execute("INSERT OR REPLACE INTO nutrition_plans(email, start, created_at, data) VALUES (?, ?, ?, ?)",
                   (email, start, time.time(), json.dumps(data)))


def load_plan(email: str, start: str) -> dict | None:
    with connect() as db:
        row = db.execute("SELECT data FROM nutrition_plans WHERE email=? AND start=?", (email, start)).fetchone()
    return json.loads(row["data"]) if row else None


def load_plans(email: str, limit: int = 30) -> list[dict]:
    """Ostatnie plany, od najnowszego dnia gotowania."""
    with connect() as db:
        rows = db.execute("SELECT data FROM nutrition_plans WHERE email=? ORDER BY start DESC LIMIT ?",
                          (email, limit)).fetchall()
    return [json.loads(r["data"]) for r in rows]


def delete_plan(email: str, start: str) -> None:
    with connect() as db:
        db.execute("DELETE FROM nutrition_plans WHERE email=? AND start=?", (email, start))


def add_log(email: str, day: str, meal: str, source: str, data: dict) -> int:
    with connect() as db:
        cur = db.execute("INSERT INTO nutrition_log(email, date, meal, source, data, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                         (email, day, meal, source, json.dumps(data), time.time()))
        return int(cur.lastrowid)


def delete_log(email: str, *, entry_id: int | None = None, day: str | None = None,
               meal: str | None = None, source: str | None = None) -> int:
    """Usuwa wpis po id albo wszystkie wpisy slotu (dzień + posiłek [+ źródło])."""
    if entry_id is not None:
        sql, args = "id=?", [entry_id]
    else:
        sql, args = "date=? AND meal=?", [day, meal]
        if source:
            sql += " AND source=?"
            args.append(source)
    with connect() as db:
        return db.execute(f"DELETE FROM nutrition_log WHERE email=? AND {sql}", (email, *args)).rowcount


def update_log_data(email: str, entry_id: int, data: dict) -> None:
    with connect() as db:
        db.execute("UPDATE nutrition_log SET data=? WHERE email=? AND id=?", (json.dumps(data), email, entry_id))


def load_log(email: str, start: str, end: str) -> list[dict]:
    with connect() as db:
        rows = db.execute("SELECT id, date, meal, source, data FROM nutrition_log "
                          "WHERE email=? AND date BETWEEN ? AND ? ORDER BY date, id", (email, start, end)).fetchall()
    return [{**dict(r), "data": json.loads(r["data"])} for r in rows]


# --- zamrażarka ------------------------------------------------------------

def _freezer_row(r) -> dict:
    return {**json.loads(r["data"]), "id": r["id"], "recipe_id": r["recipe_id"], "frozen_on": r["frozen_on"],
            "eat_by": r["eat_by"], "source_plan": r["source_plan"], "status": r["status"],
            "reserved_plan": r["reserved_plan"], "reserved_day": r["reserved_day"]}


def load_freezer(email: str, statuses: tuple[str, ...] = ("in", "reserved")) -> list[dict]:
    with connect() as db:
        rows = db.execute(f"SELECT * FROM freezer WHERE email=? AND status IN ({','.join('?' * len(statuses))}) "
                          "ORDER BY eat_by, id", (email, *statuses)).fetchall()
    return [_freezer_row(r) for r in rows]


def add_freezer(email: str, portions: list[dict], frozen_on: str, source_plan: str) -> None:
    with connect() as db:
        db.executemany(
            "INSERT INTO freezer(email, recipe_id, frozen_on, eat_by, source_plan, status, data) VALUES (?, ?, ?, ?, ?, 'in', ?)",
            [(email, x["recipe_id"], frozen_on, x["eat_by"], source_plan,
              json.dumps({k: x[k] for k in ("name", "meal", "kcal", "per_kcal", "cost", "cost_est", "ready", "heat") if k in x}))
             for x in portions])


def reset_plan_freezer(email: str, plan: str) -> None:
    """Przed ponownym ułożeniem planu: oddaj jego rezerwacje i usuń porcje, które miał dopiero zamrozić."""
    with connect() as db:
        db.execute("UPDATE freezer SET status='in', reserved_plan=NULL, reserved_day=NULL "
                   "WHERE email=? AND status='reserved' AND reserved_plan=?", (email, plan))
        db.execute("DELETE FROM freezer WHERE email=? AND source_plan=? AND status='in'", (email, plan))


def reserve_freezer(email: str, portion_id: int, plan: str, day: str) -> None:
    with connect() as db:
        db.execute("UPDATE freezer SET status='reserved', reserved_plan=?, reserved_day=? WHERE email=? AND id=?",
                   (plan, day, email, portion_id))


def release_freezer(email: str, portion_id: int) -> None:
    with connect() as db:
        db.execute("UPDATE freezer SET status='in', reserved_plan=NULL, reserved_day=NULL WHERE email=? AND id=?",
                   (email, portion_id))


def remove_freezer(email: str, portion_id: int, reason: str) -> bool:
    with connect() as db:
        row = db.execute("SELECT data FROM freezer WHERE email=? AND id=? AND status!='gone'", (email, portion_id)).fetchone()
        if not row:
            return False
        data = {**json.loads(row["data"]), "gone_reason": reason}
        db.execute("UPDATE freezer SET status='gone', data=? WHERE email=? AND id=?", (json.dumps(data), email, portion_id))
    return True


# --- przepisy od generatora i szukacz „na mieście” ------------------------------

def _user_recipe_row(r) -> dict:
    return {**json.loads(r["data"]), "id": r["id"], "status": r["status"], "note": r["note"],
            "created_at": r["created_at"]}


def load_user_recipes(email: str, statuses: tuple[str, ...] = ("accepted",)) -> list[dict]:
    with connect() as db:
        rows = db.execute(f"SELECT * FROM user_recipes WHERE email=? AND status IN ({','.join('?' * len(statuses))}) "
                          "ORDER BY id", (email, *statuses)).fetchall()
    return [_user_recipe_row(r) for r in rows]


def replace_proposals(email: str, items: list[dict]) -> list[int]:
    """Nowa paczka propozycji zastępuje poprzednią (nieprzejrzane propozycje po prostu znikają)."""
    now = time.time()
    with connect() as db:
        db.execute("DELETE FROM user_recipes WHERE email=? AND status='proposed'", (email,))
        return [int(db.execute("INSERT INTO user_recipes(email, status, data, created_at) VALUES (?, 'proposed', ?, ?)",
                               (email, json.dumps(x), now)).lastrowid) for x in items]


def set_user_recipe_status(email: str, recipe_id: int, status: str, note: str = "",
                           only_from: tuple[str, ...] = ("proposed",)) -> bool:
    with connect() as db:
        cur = db.execute(f"UPDATE user_recipes SET status=?, note=? WHERE email=? AND id=? "
                         f"AND status IN ({','.join('?' * len(only_from))})", (status, note, email, recipe_id, *only_from))
        return cur.rowcount > 0


def get_lookup(email: str, qkey: str) -> dict | None:
    with connect() as db:
        row = db.execute("SELECT data FROM out_lookup WHERE email=? AND qkey=?", (email, qkey)).fetchone()
    return json.loads(row["data"]) if row else None


def save_lookup(email: str, qkey: str, data: dict) -> None:
    with connect() as db:
        db.execute("INSERT INTO out_lookup(email, qkey, data, created_at) VALUES (?, ?, ?, ?) "
                   "ON CONFLICT(email, qkey) DO UPDATE SET data=excluded.data, created_at=excluded.created_at",
                   (email, qkey, json.dumps(data), time.time()))


# --- szafka (inwentarz) ------------------------------------------------------

def load_pantry(email: str) -> dict[str, float]:
    with connect() as db:
        rows = db.execute("SELECT food_id, grams FROM pantry WHERE email=?", (email,)).fetchall()
    return {r["food_id"]: r["grams"] for r in rows}


def set_pantry(email: str, food_id: str, grams: float | None) -> None:
    """grams=None usuwa produkt (stan nieznany); 0 = „skończyło się”."""
    with connect() as db:
        if grams is None:
            db.execute("DELETE FROM pantry WHERE email=? AND food_id=?", (email, food_id))
        else:
            db.execute("INSERT OR REPLACE INTO pantry(email, food_id, grams, updated_at) VALUES (?, ?, ?, ?)",
                       (email, food_id, max(0.0, grams), time.time()))


def change_pantry(email: str, deltas: dict[str, float], only_known: bool = False) -> dict[str, float]:
    """Dodaje/odejmuje gramy (nie schodzi poniżej 0). only_known: pomija produkty bez stanu.
    Zwraca faktyczne zmiany (do cofnięcia)."""
    done = {}
    with connect() as db:
        for fid, d in deltas.items():
            row = db.execute("SELECT grams FROM pantry WHERE email=? AND food_id=?", (email, fid)).fetchone()
            if row is None and only_known:
                continue
            old = row["grams"] if row else 0.0
            new = max(0.0, old + d)
            db.execute("INSERT OR REPLACE INTO pantry(email, food_id, grams, updated_at) VALUES (?, ?, ?, ?)",
                       (email, fid, new, time.time()))
            done[fid] = new - old
    return done


def save_price_obs(food_id: str, offer: dict) -> None:
    with connect() as db:
        db.execute("INSERT OR REPLACE INTO price_obs(food_id, store, name, promo, data, day) VALUES (?, ?, ?, ?, ?, ?)",
                   (food_id, offer["store"], offer["name"], int(offer.get("promo", False)), json.dumps(offer), offer["date"]))


def load_price_obs() -> dict[str, list[dict]]:
    """{food_id: [oferty]}: ceny półkowe od najnowszej, potem ceny po rabacie."""
    with connect() as db:
        rows = db.execute("SELECT food_id, data FROM price_obs ORDER BY promo, day DESC, rowid DESC").fetchall()
    out: dict[str, list[dict]] = {}
    for r in rows:
        out.setdefault(r["food_id"], []).append(json.loads(r["data"]))
    return out


def recent_lookups(email: str, limit: int = 10) -> list[dict]:
    with connect() as db:
        rows = db.execute("SELECT data FROM out_lookup WHERE email=? ORDER BY created_at DESC LIMIT ?",
                          (email, limit)).fetchall()
    return [json.loads(r["data"]) for r in rows]
