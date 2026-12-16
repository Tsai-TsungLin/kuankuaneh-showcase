package store

import (
	"context"
	"fmt"
)

// Seed 在空資料庫寫入假資料；已經有資料就不動。全部是虛構內容，不含任何真實使用者。
//
// 帳號：
//   - alice：買過「寵物專區」（付費）
//   - bob：沒有買任何專區，用來測越權與付費規則
//   - carol：空帳號
//
// 專區：寵物（付費 149）、潛水（免費）、滑雪（即將推出）。
func (s *Store) Seed(ctx context.Context) error {
	var n int
	if err := s.db.QueryRowContext(ctx, `SELECT COUNT(*) FROM users`).Scan(&n); err != nil {
		return fmt.Errorf("check seed: %w", err)
	}
	if n > 0 {
		return nil
	}
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("begin seed: %w", err)
	}
	defer func() { _ = tx.Rollback() }()
	if _, err := tx.ExecContext(ctx, seedSQL); err != nil {
		return fmt.Errorf("seed: %w", err)
	}
	return tx.Commit()
}

const seedSQL = `
INSERT INTO users (id, handle, name, code) VALUES
  (1, 'alice', '測試用戶 Alice', 'KK-DEMO-A1'),
  (2, 'bob',   '測試用戶 Bob',   'KK-DEMO-B2'),
  (3, 'carol', '測試用戶 Carol', 'KK-DEMO-C3');

INSERT INTO packs (id, slug, name, status, price_twd, sort) VALUES
  (1, 'pet',  '寵物專區', 'paid',        149, 10),
  (2, 'dive', '潛水專區', 'free',        0,   20),
  (3, 'ski',  '滑雪專區', 'coming_soon', 0,   30);

INSERT INTO pack_owners (user_id, pack_id) VALUES (1, 1);

INSERT INTO categories (id, bag, name, pack_id, sort) VALUES
  (1,  'domestic', '衣物',     NULL, 10),
  (2,  'domestic', '盥洗',     NULL, 20),
  (3,  'checked',  '衣物',     NULL, 10),
  (4,  'checked',  '盥洗',     NULL, 20),
  (5,  'carryon',  '證件',     NULL, 10),
  (6,  'carryon',  '電子產品', NULL, 20),
  (7,  'domestic', '寵物用品', 1,    90),
  (8,  'checked',  '寵物用品', 1,    90),
  (9,  'domestic', '潛水裝備', 2,    90),
  (10, 'carryon',  '潛水裝備', 2,    90),
  (11, 'checked',  '滑雪裝備', 3,    90);

INSERT INTO items (id, category_id, name, sort) VALUES
  (1,  1,  '上衣',       10), (2,  1,  '褲子',     20), (3,  1,  '睡衣',   30),
  (4,  2,  '牙刷',       10), (5,  2,  '毛巾',     20),
  (6,  3,  '上衣',       10), (7,  3,  '褲子',     20), (8,  3,  '外套',   30),
  (9,  4,  '牙刷',       10), (10, 4,  '洗面乳',   20),
  (11, 5,  '護照',       10), (12, 5,  '機票',     20), (13, 5,  '信用卡', 30),
  (14, 6,  '手機充電器', 10), (15, 6,  '行動電源', 20),
  (16, 7,  '飼料',       10), (17, 7,  '牽繩',     20), (18, 7,  '便便袋', 30),
  (19, 8,  '飼料',       10), (20, 8,  '外出籠',   20),
  (21, 9,  '潛水證',     10), (22, 9,  '面鏡',     20),
  (23, 10, '潛水證',     10), (24, 10, '防寒衣',   20),
  (25, 11, '雪衣',       10), (26, 11, '雪鏡',     20);
`
