// Package store 是 SQLite 資料層。所有 SQL 都在這裡，一律用參數化查詢，不拼接字串。
package store

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/Tsai-TsungLin/kuankuaneh-showcase/golang/internal/lists"
	_ "modernc.org/sqlite" // 純 Go 的 SQLite driver，不需要 cgo
)

var (
	ErrNotFound = errors.New("not found")
	ErrConflict = errors.New("version conflict")
	ErrDeleted  = errors.New("list deleted")
	ErrTooMany  = errors.New("too many lists")
)

// ConflictError 帶著伺服器上目前那一份（可能是 nil：用戶端以為存在，但伺服器上沒有）。
type ConflictError struct{ Current *lists.List }

func (e *ConflictError) Error() string { return ErrConflict.Error() }
func (e *ConflictError) Unwrap() error { return ErrConflict }

type Store struct {
	db  *sql.DB
	now func() time.Time
}

// Open 開啟（必要時建立）資料庫並建表。_txlock=immediate 讓每個交易一開始就拿寫入鎖，
// 「讀版本 → 比對 → 寫入」之間不會有別的寫入插進來。
func Open(path string) (*Store, error) {
	dsn := "file:" + path + "?_pragma=busy_timeout(5000)&_pragma=journal_mode(WAL)&_pragma=foreign_keys(1)&_txlock=immediate"
	db, err := sql.Open("sqlite", dsn)
	if err != nil {
		return nil, fmt.Errorf("open db: %w", err)
	}
	if _, err := db.Exec(schema); err != nil {
		_ = db.Close()
		return nil, fmt.Errorf("create schema: %w", err)
	}
	return &Store{db: db, now: time.Now}, nil
}

func (s *Store) Close() error { return s.db.Close() }

// Ping 給 /healthz 用。
func (s *Store) Ping(ctx context.Context) error {
	var one int
	return s.db.QueryRowContext(ctx, "SELECT 1").Scan(&one)
}

const schema = `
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
`

// HashToken 把 session token 轉成雜湊：資料庫只存雜湊，DB 外洩也拿不到可用的 token。
func HashToken(token string) string {
	sum := sha256.Sum256([]byte(token))
	return hex.EncodeToString(sum[:])
}

// User 是對外的帳號資訊。
type User struct {
	ID         int64   `json:"id"`
	Handle     string  `json:"handle"`
	Name       string  `json:"name"`
	Code       string  `json:"code"`
	OwnedPacks []int64 `json:"ownedPacks"`
}

// UserByHandle 用登入代號找帳號。
func (s *Store) UserByHandle(ctx context.Context, handle string) (User, error) {
	var u User
	err := s.db.QueryRowContext(ctx, `SELECT id, handle, name, code FROM users WHERE handle = ?`, handle).
		Scan(&u.ID, &u.Handle, &u.Name, &u.Code)
	if errors.Is(err, sql.ErrNoRows) {
		return User{}, ErrNotFound
	}
	if err != nil {
		return User{}, fmt.Errorf("user by handle: %w", err)
	}
	return s.withPacks(ctx, u)
}

func (s *Store) withPacks(ctx context.Context, u User) (User, error) {
	u.OwnedPacks = []int64{}
	rows, err := s.db.QueryContext(ctx, `SELECT pack_id FROM pack_owners WHERE user_id = ? ORDER BY pack_id`, u.ID)
	if err != nil {
		return User{}, fmt.Errorf("owned packs: %w", err)
	}
	defer func() { _ = rows.Close() }()
	for rows.Next() {
		var id int64
		if err := rows.Scan(&id); err != nil {
			return User{}, fmt.Errorf("scan owned pack: %w", err)
		}
		u.OwnedPacks = append(u.OwnedPacks, id)
	}
	return u, rows.Err()
}

// CreateSession 存一筆 session（只存 token 的雜湊）。
func (s *Store) CreateSession(ctx context.Context, userID int64, token string, expires time.Time) error {
	_, err := s.db.ExecContext(ctx, `INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)`,
		HashToken(token), userID, expires.UnixMilli())
	if err != nil {
		return fmt.Errorf("create session: %w", err)
	}
	return nil
}

// UserBySession 驗證 token：存在且未過期才回帳號。
func (s *Store) UserBySession(ctx context.Context, token string) (User, error) {
	var u User
	err := s.db.QueryRowContext(ctx, `
		SELECT u.id, u.handle, u.name, u.code FROM sessions s JOIN users u ON u.id = s.user_id
		WHERE s.token_hash = ? AND s.expires_at > ?`, HashToken(token), s.now().UnixMilli()).
		Scan(&u.ID, &u.Handle, &u.Name, &u.Code)
	if errors.Is(err, sql.ErrNoRows) {
		return User{}, ErrNotFound
	}
	if err != nil {
		return User{}, fmt.Errorf("user by session: %w", err)
	}
	return s.withPacks(ctx, u)
}

// DeleteSession 登出；本來就不存在也不算錯。
func (s *Store) DeleteSession(ctx context.Context, token string) error {
	if _, err := s.db.ExecContext(ctx, `DELETE FROM sessions WHERE token_hash = ?`, HashToken(token)); err != nil {
		return fmt.Errorf("delete session: %w", err)
	}
	return nil
}

// Pack 是專區。
type Pack struct {
	ID       int64
	Slug     string
	Name     string
	Status   string
	PriceTWD int
}

// Category 與 Item 是公版清單的分類與物品；PackID 為 0 表示基本分類。
type Category struct {
	ID     int64
	Bag    string
	Name   string
	PackID int64
}

type Item struct {
	ID         int64
	CategoryID int64
	Name       string
}

// Catalog 是整份公版資料（尚未依使用者過濾）。
type Catalog struct {
	Packs      []Pack
	Categories []Category
	Items      []Item
}

// LoadCatalog 一次撈回全部公版資料，不在迴圈裡查 DB。
func (s *Store) LoadCatalog(ctx context.Context) (Catalog, error) {
	var c Catalog
	rows, err := s.db.QueryContext(ctx, `SELECT id, slug, name, status, price_twd FROM packs ORDER BY sort, id`)
	if err != nil {
		return c, fmt.Errorf("load packs: %w", err)
	}
	for rows.Next() {
		var p Pack
		if err := rows.Scan(&p.ID, &p.Slug, &p.Name, &p.Status, &p.PriceTWD); err != nil {
			_ = rows.Close()
			return c, fmt.Errorf("scan pack: %w", err)
		}
		c.Packs = append(c.Packs, p)
	}
	_ = rows.Close()
	if err := rows.Err(); err != nil {
		return c, fmt.Errorf("load packs: %w", err)
	}

	rows, err = s.db.QueryContext(ctx, `SELECT id, bag, name, COALESCE(pack_id, 0) FROM categories ORDER BY sort, id`)
	if err != nil {
		return c, fmt.Errorf("load categories: %w", err)
	}
	for rows.Next() {
		var cat Category
		if err := rows.Scan(&cat.ID, &cat.Bag, &cat.Name, &cat.PackID); err != nil {
			_ = rows.Close()
			return c, fmt.Errorf("scan category: %w", err)
		}
		c.Categories = append(c.Categories, cat)
	}
	_ = rows.Close()
	if err := rows.Err(); err != nil {
		return c, fmt.Errorf("load categories: %w", err)
	}

	rows, err = s.db.QueryContext(ctx, `SELECT id, category_id, name FROM items ORDER BY sort, id`)
	if err != nil {
		return c, fmt.Errorf("load items: %w", err)
	}
	defer func() { _ = rows.Close() }()
	for rows.Next() {
		var it Item
		if err := rows.Scan(&it.ID, &it.CategoryID, &it.Name); err != nil {
			return c, fmt.Errorf("scan item: %w", err)
		}
		c.Items = append(c.Items, it)
	}
	return c, rows.Err()
}

// Lists 回傳使用者所有清單，最近修改的在前。
func (s *Store) Lists(ctx context.Context, userID int64) ([]lists.List, error) {
	rows, err := s.db.QueryContext(ctx, `SELECT data FROM lists WHERE user_id = ? ORDER BY updated_at DESC, id`, userID)
	if err != nil {
		return nil, fmt.Errorf("lists: %w", err)
	}
	defer func() { _ = rows.Close() }()
	out := []lists.List{}
	for rows.Next() {
		var raw string
		if err := rows.Scan(&raw); err != nil {
			return nil, fmt.Errorf("scan list: %w", err)
		}
		var l lists.List
		if err := json.Unmarshal([]byte(raw), &l); err != nil {
			return nil, fmt.Errorf("decode list: %w", err)
		}
		out = append(out, l)
	}
	return out, rows.Err()
}

// List 取一份清單。查詢條件一定帶 user_id：別人的清單 id 對這個人來說就是「不存在」。
func (s *Store) List(ctx context.Context, userID int64, id string) (lists.List, error) {
	return getList(ctx, s.db, userID, id)
}

type queryer interface {
	QueryRowContext(ctx context.Context, query string, args ...any) *sql.Row
}

func getList(ctx context.Context, q queryer, userID int64, id string) (lists.List, error) {
	var raw string
	err := q.QueryRowContext(ctx, `SELECT data FROM lists WHERE user_id = ? AND id = ?`, userID, id).Scan(&raw)
	if errors.Is(err, sql.ErrNoRows) {
		return lists.List{}, ErrNotFound
	}
	if err != nil {
		return lists.List{}, fmt.Errorf("get list: %w", err)
	}
	var l lists.List
	if err := json.Unmarshal([]byte(raw), &l); err != nil {
		return lists.List{}, fmt.Errorf("decode list: %w", err)
	}
	return l, nil
}

// PutResult 是寫入結果。
type PutResult struct {
	List    lists.List
	Created bool
}

// PutList 以樂觀鎖寫入一份清單。
//
// base 是用戶端手上那一份的版本（伺服器上的 updatedAt；新建的清單帶 0）：
//   - 曾經刪除過 → ErrDeleted（刪除為準，遲到的舊請求不能把它建回來）
//   - 伺服器上的版本不等於 base → *ConflictError，不寫入，回伺服器那一份讓用戶端合併
//   - 新建時超過每人上限 → ErrTooMany
//   - 自訂物品名稱超過額度 → lists.UserError
//
// 寫入的版本 = max(送來的 updatedAt, 目前版本 + 1)：版本嚴格遞增，
// 同一毫秒連續寫入或用戶端時鐘比較慢時版本照樣會變，下一次帶 base 的比對才不會誤判成沒人改過。
// 整段在同一個 IMMEDIATE 交易裡，比對與寫入之間不會被插隊。
func (s *Store) PutList(ctx context.Context, userID int64, l lists.List, base int64) (res PutResult, err error) {
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return res, fmt.Errorf("begin: %w", err)
	}
	defer func() {
		if err != nil {
			_ = tx.Rollback()
		}
	}()

	var dead int
	err = tx.QueryRowContext(ctx, `SELECT 1 FROM list_tombstones WHERE user_id = ? AND id = ?`, userID, l.ID).Scan(&dead)
	if err == nil {
		return res, ErrDeleted
	}
	if !errors.Is(err, sql.ErrNoRows) {
		return res, fmt.Errorf("check tombstone: %w", err)
	}

	cur, err := getList(ctx, tx, userID, l.ID)
	exists := err == nil
	if err != nil && !errors.Is(err, ErrNotFound) {
		return res, err
	}
	err = nil
	switch {
	case exists && cur.UpdatedAt != base:
		return res, &ConflictError{Current: &cur}
	case !exists && base != 0:
		return res, &ConflictError{}
	}

	others, before, err := s.customNames(ctx, tx, userID, l.ID)
	if err != nil {
		return res, err
	}
	if err = lists.CheckQuota(others, before, lists.CustomNames(l)); err != nil {
		return res, err
	}

	if !exists {
		var n int
		if err = tx.QueryRowContext(ctx, `SELECT COUNT(*) FROM lists WHERE user_id = ?`, userID).Scan(&n); err != nil {
			return res, fmt.Errorf("count lists: %w", err)
		}
		if n >= lists.MaxLists {
			return res, ErrTooMany
		}
	}

	if exists && l.UpdatedAt <= cur.UpdatedAt {
		l.UpdatedAt = cur.UpdatedAt + 1
	}
	if exists {
		l.CreatedAt = cur.CreatedAt // 建立時間以第一次寫入為準，用戶端改不了
	}
	data, err := json.Marshal(l)
	if err != nil {
		return res, fmt.Errorf("encode list: %w", err)
	}
	_, err = tx.ExecContext(ctx, `
		INSERT INTO lists (user_id, id, data, updated_at) VALUES (?, ?, ?, ?)
		ON CONFLICT (user_id, id) DO UPDATE SET data = excluded.data, updated_at = excluded.updated_at`,
		userID, l.ID, string(data), l.UpdatedAt)
	if err != nil {
		return res, fmt.Errorf("write list: %w", err)
	}
	if err = tx.Commit(); err != nil {
		return res, fmt.Errorf("commit: %w", err)
	}
	return PutResult{List: l, Created: !exists}, nil
}

// customNames 回傳「其他清單的自訂名稱聯集」與「這份清單目前的自訂名稱」。
func (s *Store) customNames(ctx context.Context, tx *sql.Tx, userID int64, id string) (others, self map[string]bool, err error) {
	rows, err := tx.QueryContext(ctx, `SELECT id, data FROM lists WHERE user_id = ?`, userID)
	if err != nil {
		return nil, nil, fmt.Errorf("custom names: %w", err)
	}
	defer func() { _ = rows.Close() }()
	others, self = map[string]bool{}, map[string]bool{}
	for rows.Next() {
		var lid, raw string
		if err := rows.Scan(&lid, &raw); err != nil {
			return nil, nil, fmt.Errorf("scan custom names: %w", err)
		}
		var l lists.List
		if err := json.Unmarshal([]byte(raw), &l); err != nil {
			return nil, nil, fmt.Errorf("decode list: %w", err)
		}
		dst := others
		if lid == id {
			dst = self
		}
		for k := range lists.CustomNames(l) {
			dst[k] = true
		}
	}
	return others, self, rows.Err()
}

// DeleteList 刪除清單並記一筆刪除紀錄，冪等：清單本來就不存在也記、也成功。
// 先記刪除紀錄的理由：新建的清單 PUT 還在路上就被刪掉時，遲到的那筆 PUT 才建不回來。
func (s *Store) DeleteList(ctx context.Context, userID int64, id string) (err error) {
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("begin: %w", err)
	}
	defer func() {
		if err != nil {
			_ = tx.Rollback()
		}
	}()
	if _, err = tx.ExecContext(ctx, `DELETE FROM lists WHERE user_id = ? AND id = ?`, userID, id); err != nil {
		return fmt.Errorf("delete list: %w", err)
	}
	if _, err = tx.ExecContext(ctx, `
		INSERT INTO list_tombstones (user_id, id, deleted_at) VALUES (?, ?, ?)
		ON CONFLICT (user_id, id) DO NOTHING`, userID, id, s.now().UnixMilli()); err != nil {
		return fmt.Errorf("write tombstone: %w", err)
	}
	if err = tx.Commit(); err != nil {
		return fmt.Errorf("commit: %w", err)
	}
	return nil
}
