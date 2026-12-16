"""SQLite 資料層。所有 SQL 都在這裡，一律用參數化查詢，不拼接字串。

資料表與存放格式和 Go 版相同（清單以 JSON 存在 lists.data），兩版可以共用同一個資料庫檔。
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from app import gojson
from app.domain import lists
from app.domain.lists import TripList
from app.store.seed import SEED_SQL


class NotFound(Exception):
    pass


class Deleted(Exception):
    pass


class TooMany(Exception):
    pass


class Conflict(Exception):
    """版本衝突。current 是伺服器上目前那一份；用戶端以為存在但伺服器上沒有時為 None。"""

    def __init__(self, current: TripList | None) -> None:
        super().__init__("version conflict")
        self.current = current


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id     INTEGER PRIMARY KEY,
  handle TEXT NOT NULL UNIQUE,
  name   TEXT NOT NULL,
  code   TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY,
  user_id    INTEGER NOT NULL REFERENCES users(id),
  expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS packs (
  id        INTEGER PRIMARY KEY,
  slug      TEXT NOT NULL UNIQUE,
  name      TEXT NOT NULL,
  status    TEXT NOT NULL CHECK (status IN ('free','paid','coming_soon')),
  price_twd INTEGER NOT NULL DEFAULT 0,
  sort      INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS categories (
  id      INTEGER PRIMARY KEY,
  bag     TEXT NOT NULL CHECK (bag IN ('domestic','checked','carryon')),
  name    TEXT NOT NULL,
  pack_id INTEGER REFERENCES packs(id),
  sort    INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS items (
  id          INTEGER PRIMARY KEY,
  category_id INTEGER NOT NULL REFERENCES categories(id),
  name        TEXT NOT NULL,
  sort        INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS pack_owners (
  user_id INTEGER NOT NULL REFERENCES users(id),
  pack_id INTEGER NOT NULL REFERENCES packs(id),
  PRIMARY KEY (user_id, pack_id)
);
CREATE TABLE IF NOT EXISTS lists (
  user_id    INTEGER NOT NULL REFERENCES users(id),
  id         TEXT NOT NULL,
  data       TEXT NOT NULL,
  updated_at INTEGER NOT NULL,
  PRIMARY KEY (user_id, id)
);
CREATE TABLE IF NOT EXISTS list_tombstones (
  user_id    INTEGER NOT NULL REFERENCES users(id),
  id         TEXT NOT NULL,
  deleted_at INTEGER NOT NULL,
  PRIMARY KEY (user_id, id)
);
"""


def hash_token(token: str) -> str:
    """資料庫只存 session token 的 SHA-256，DB 外洩也拿不到可用的 token。"""
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass
class User:
    id: int
    handle: str
    name: str
    code: str
    owned_packs: list[int] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {"id": self.id, "handle": self.handle, "name": self.name, "code": self.code, "ownedPacks": self.owned_packs}


@dataclass(frozen=True)
class Pack:
    id: int
    slug: str
    name: str
    status: str
    price_twd: int


@dataclass(frozen=True)
class Category:
    """pack_id 為 0 表示基本分類。"""

    id: int
    bag: str
    name: str
    pack_id: int


@dataclass(frozen=True)
class Item:
    id: int
    category_id: int
    name: str


@dataclass
class Catalog:
    """整份公版資料（尚未依使用者過濾）。"""

    packs: list[Pack]
    categories: list[Category]
    items: list[Item]


@dataclass
class PutResult:
    list: TripList
    created: bool


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


class Store:
    """每條執行緒各用一條連線（sqlite3 連線不適合跨執行緒共用）；寫入交易一律 BEGIN IMMEDIATE。"""

    def __init__(self, path: str, now_ms: Callable[[], int] = _now_ms) -> None:
        self._path = path
        self._now_ms = now_ms
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._lock = threading.Lock()
        self._conn().executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            # isolation_level=None：交易由這裡明確控制，不讓 sqlite3 模組自動開交易
            c = sqlite3.connect(self._path, timeout=5.0, isolation_level=None, check_same_thread=False)
            c.execute("PRAGMA busy_timeout = 5000")
            c.execute("PRAGMA journal_mode = WAL")
            c.execute("PRAGMA foreign_keys = ON")
            self._local.conn = c
            with self._lock:
                self._all.append(c)
        return c

    def close(self) -> None:
        with self._lock:
            for c in self._all:
                c.close()
            self._all.clear()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        """IMMEDIATE 交易：一開始就拿寫入鎖，「讀版本 → 比對 → 寫入」之間不會有別的寫入插進來。"""
        c = self._conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
        except BaseException:
            c.execute("ROLLBACK")
            raise
        try:
            c.execute("COMMIT")
        except BaseException:
            # COMMIT 失敗（例如鎖等逾時）時交易還開著；不收掉的話這條執行緒的連線之後每次 BEGIN 都會失敗
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise

    def ping(self) -> None:
        self._conn().execute("SELECT 1").fetchone()

    def seed(self) -> None:
        """空資料庫才寫入假資料；已經有資料就不動。"""
        c = self._conn()
        if c.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0:
            return
        c.executescript("BEGIN IMMEDIATE;" + SEED_SQL + "COMMIT;")

    # ---------- 帳號與 session ----------

    def _with_packs(self, row: tuple[Any, ...]) -> User:
        u = User(*row)
        rows = self._conn().execute("SELECT pack_id FROM pack_owners WHERE user_id = ? ORDER BY pack_id", (u.id,))
        u.owned_packs = [r[0] for r in rows]
        return u

    def user_by_handle(self, handle: str) -> User:
        row = self._conn().execute("SELECT id, handle, name, code FROM users WHERE handle = ?", (handle,)).fetchone()
        if row is None:
            raise NotFound
        return self._with_packs(row)

    def create_session(self, user_id: int, token: str, expires_ms: int) -> None:
        self._conn().execute(
            "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (hash_token(token), user_id, expires_ms),
        )

    def user_by_session(self, token: str) -> User:
        """token 存在且未過期才回帳號。"""
        row = self._conn().execute(
            """SELECT u.id, u.handle, u.name, u.code FROM sessions s JOIN users u ON u.id = s.user_id
               WHERE s.token_hash = ? AND s.expires_at > ?""",
            (hash_token(token), self._now_ms()),
        ).fetchone()
        if row is None:
            raise NotFound
        return self._with_packs(row)

    def delete_session(self, token: str) -> None:
        """登出；本來就不存在也不算錯。"""
        self._conn().execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),))

    # ---------- 公版清單 ----------

    def load_catalog(self) -> Catalog:
        """一次撈回全部公版資料，不在迴圈裡查 DB。"""
        c = self._conn()
        packs = [Pack(*r) for r in c.execute("SELECT id, slug, name, status, price_twd FROM packs ORDER BY sort, id")]
        cats = [
            Category(*r)
            for r in c.execute("SELECT id, bag, name, COALESCE(pack_id, 0) FROM categories ORDER BY sort, id")
        ]
        items = [Item(*r) for r in c.execute("SELECT id, category_id, name FROM items ORDER BY sort, id")]
        return Catalog(packs, cats, items)

    # ---------- 清單 ----------

    @staticmethod
    def _decode(raw: str) -> TripList:
        return lists.from_json(gojson.read_first_value(raw.encode(), truncated=False))

    def lists(self, user_id: int) -> list[TripList]:
        """使用者所有清單，最近修改的在前。"""
        rows = self._conn().execute(
            "SELECT data FROM lists WHERE user_id = ? ORDER BY updated_at DESC, id", (user_id,)
        )
        return [self._decode(r[0]) for r in rows]

    def get_list(self, user_id: int, list_id: str, conn: sqlite3.Connection | None = None) -> TripList:
        """查詢條件一定帶 user_id：別人的清單 id 對這個人來說就是「不存在」。"""
        row = (conn or self._conn()).execute(
            "SELECT data FROM lists WHERE user_id = ? AND id = ?", (user_id, list_id)
        ).fetchone()
        if row is None:
            raise NotFound
        return self._decode(row[0])

    def put_list(self, user_id: int, l: TripList, base: int) -> PutResult:
        """以樂觀鎖寫入一份清單。

        base 是用戶端手上那一份的版本（伺服器上的 updatedAt；新建的清單帶 0）：
          - 曾經刪除過 → Deleted（刪除為準，遲到的舊請求不能把它建回來）
          - 伺服器上的版本不等於 base → Conflict，不寫入，附上伺服器那一份讓用戶端合併
          - 自訂物品名稱超過額度 → UserError
          - 新建時超過每人上限 → TooMany

        寫入的版本 = max(送來的 updatedAt, 目前版本 + 1)：版本嚴格遞增，
        同一毫秒連續寫入或用戶端時鐘比較慢時版本照樣會變，下一次帶 base 的比對才不會誤判成沒人改過。
        """
        with self._tx() as c:
            dead = c.execute("SELECT 1 FROM list_tombstones WHERE user_id = ? AND id = ?", (user_id, l.id)).fetchone()
            if dead is not None:
                raise Deleted
            try:
                cur: TripList | None = self.get_list(user_id, l.id, c)
            except NotFound:
                cur = None
            if cur is not None and cur.updated_at != base:
                raise Conflict(cur)
            if cur is None and base != 0:
                raise Conflict(None)

            others, before = self._custom_names(c, user_id, l.id)
            lists.check_quota(others, before, lists.custom_names(l))

            if cur is None:
                n = c.execute("SELECT COUNT(*) FROM lists WHERE user_id = ?", (user_id,)).fetchone()[0]
                if n >= lists.MAX_LISTS:
                    raise TooMany
            else:
                if l.updated_at <= cur.updated_at:
                    l.updated_at = cur.updated_at + 1
                l.created_at = cur.created_at  # 建立時間以第一次寫入為準，用戶端改不了

            c.execute(
                """INSERT INTO lists (user_id, id, data, updated_at) VALUES (?, ?, ?, ?)
                   ON CONFLICT (user_id, id) DO UPDATE SET data = excluded.data, updated_at = excluded.updated_at""",
                (user_id, l.id, gojson.marshal(l.to_json()), l.updated_at),
            )
        return PutResult(l, cur is None)

    def _custom_names(self, c: sqlite3.Connection, user_id: int, list_id: str) -> tuple[set[str], set[str]]:
        """回傳「其他清單的自訂名稱聯集」與「這份清單目前的自訂名稱」。"""
        others: set[str] = set()
        self_names: set[str] = set()
        for lid, raw in c.execute("SELECT id, data FROM lists WHERE user_id = ?", (user_id,)):
            (self_names if lid == list_id else others).update(lists.custom_names(self._decode(raw)))
        return others, self_names

    def delete_list(self, user_id: int, list_id: str) -> None:
        """刪除清單並記一筆刪除紀錄，冪等：清單本來就不存在也記、也成功。

        先記刪除紀錄的理由：新建的清單 PUT 還在路上就被刪掉時，遲到的那筆 PUT 才建不回來。
        """
        with self._tx() as c:
            c.execute("DELETE FROM lists WHERE user_id = ? AND id = ?", (user_id, list_id))
            c.execute(
                """INSERT INTO list_tombstones (user_id, id, deleted_at) VALUES (?, ?, ?)
                   ON CONFLICT (user_id, id) DO NOTHING""",
                (user_id, list_id, self._now_ms()),
            )
