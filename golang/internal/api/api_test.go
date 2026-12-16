package api

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync"
	"testing"

	"github.com/Tsai-TsungLin/kuankuaneh-showcase/golang/internal/store"
)

// env 是一個測試用的完整伺服器：每個測試各自一份 SQLite 檔，可以並行。
type env struct {
	t  *testing.T
	ts *httptest.Server
}

func newEnv(t *testing.T) *env {
	t.Helper()
	st, err := store.Open(filepath.Join(t.TempDir(), "test.db"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = st.Close() })
	if err := st.Seed(t.Context()); err != nil {
		t.Fatal(err)
	}
	log := slog.New(slog.NewTextHandler(io.Discard, nil))
	ts := httptest.NewServer(New(st, log, Config{DevLogin: true}).Handler())
	t.Cleanup(ts.Close)
	return &env{t: t, ts: ts}
}

type resp struct {
	code int
	body map[string]any
	raw  string
}

func (e *env) do(method, path, token string, body any, hdr ...string) resp {
	e.t.Helper()
	var rd io.Reader
	switch b := body.(type) {
	case nil:
	case string:
		rd = strings.NewReader(b)
	default:
		buf, _ := json.Marshal(b)
		rd = bytes.NewReader(buf)
	}
	req, _ := http.NewRequest(method, e.ts.URL+path, rd)
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	for i := 0; i+1 < len(hdr); i += 2 {
		req.Header.Set(hdr[i], hdr[i+1])
	}
	res, err := http.DefaultClient.Do(req)
	if err != nil {
		e.t.Fatal(err)
	}
	defer func() { _ = res.Body.Close() }()
	raw, _ := io.ReadAll(res.Body)
	out := resp{code: res.StatusCode, raw: string(raw)}
	_ = json.Unmarshal(raw, &out.body)
	return out
}

func (e *env) login(handle string) string {
	e.t.Helper()
	r := e.do("POST", "/api/auth/dev-login", "", map[string]string{"handle": handle})
	if r.code != http.StatusOK {
		e.t.Fatalf("login %s: %d %s", handle, r.code, r.raw)
	}
	return r.body["token"].(string)
}

func newList(id string, packs []int64) map[string]any {
	return map[string]any{
		"id": id, "name": "  東京五天  ", "type": "international", "startDate": "2027-01-20",
		"packs": packs, "checks": map[string]bool{"i:11": true, "i:12": true, "i:99": false},
		"custom":    []map[string]any{{"id": "cust-0001", "name": "相機", "bag": "carryon", "categoryId": 6}},
		"createdAt": 1767000000000, "updatedAt": 1767000000000,
	}
}

func expect(t *testing.T, r resp, code int, errMsg string) {
	t.Helper()
	if r.code != code {
		t.Fatalf("status = %d, want %d; body %s", r.code, code, r.raw)
	}
	if errMsg != "" && r.body["error"] != errMsg {
		t.Fatalf("error = %v, want %q", r.body["error"], errMsg)
	}
}

// 正常流程：登入 → 看公版清單 → 建立清單 → 查詢 → 算進度 → 帶版本更新 → 刪除 → 刪除後不能復活。
func TestHappyFlow(t *testing.T) {
	t.Parallel()
	e := newEnv(t)
	tok := e.login("alice")

	cat := e.do("GET", "/api/catalog", tok, nil)
	expect(t, cat, 200, "")
	if n := len(cat.body["items"].([]any)); n != 24 { // 15 個基本物品 + 寵物 5 + 潛水 4，滑雪未開放不給
		t.Fatalf("alice 看到 %d 個物品，want 24", n)
	}

	created := e.do("PUT", "/api/me/lists/trip-0001?base=0", tok, newList("trip-0001", []int64{1}))
	expect(t, created, 201, "")
	l := created.body["list"].(map[string]any)
	if l["name"] != "東京五天" {
		t.Fatalf("名稱沒有去頭尾空白：%q", l["name"])
	}
	if _, ok := l["checks"].(map[string]any)["i:99"]; ok {
		t.Fatal("值為 false 的勾選應該被丟掉")
	}
	v1 := int64(l["updatedAt"].(float64))

	got := e.do("GET", "/api/me/lists/trip-0001", tok, nil)
	expect(t, got, 200, "")

	pg := e.do("GET", "/api/me/lists/trip-0001/progress", tok, nil)
	expect(t, pg, 200, "")
	bags := pg.body["bags"].([]any)
	carry := bags[0].(map[string]any)
	// 隨身：證件 3 + 電子 2 + 自訂相機 1 = 6，勾了護照、機票 2 項
	if carry["bag"] != "carryon" || carry["checked"] != 2.0 || carry["total"] != 6.0 || carry["percent"] != 33.0 {
		t.Fatalf("隨身進度不對：%v", carry)
	}
	checked := bags[1].(map[string]any)
	// 托運：衣物 3 + 盥洗 2 + 寵物（alice 擁有）2 = 7
	if checked["total"] != 7.0 || pg.body["complete"] != false {
		t.Fatalf("托運進度不對：%v", pg.body)
	}

	upd := newList("trip-0001", []int64{1})
	upd["updatedAt"] = 1 // 時鐘比較慢的裝置：版本照樣要遞增
	r := e.do("PUT", fmt.Sprintf("/api/me/lists/trip-0001?base=%d", v1), tok, upd)
	expect(t, r, 200, "")
	if v2 := int64(r.body["list"].(map[string]any)["updatedAt"].(float64)); v2 != v1+1 {
		t.Fatalf("版本 = %d，want %d", v2, v1+1)
	}

	expect(t, e.do("GET", "/api/me/lists", tok, nil), 200, "")
	expect(t, e.do("DELETE", "/api/me/lists/trip-0001", tok, nil), 200, "")
	expect(t, e.do("DELETE", "/api/me/lists/trip-0001", tok, nil), 200, "") // 冪等
	gone := e.do("PUT", "/api/me/lists/trip-0001?base=0", tok, newList("trip-0001", nil))
	expect(t, gone, 410, "這份清單已經刪除")
	expect(t, e.do("GET", "/api/me/lists/trip-0001", tok, nil), 404, "找不到這份清單")

	expect(t, e.do("POST", "/api/auth/logout", tok, nil), 200, "")
	expect(t, e.do("GET", "/api/me", tok, nil), 401, "登入狀態已失效，請重新登入")
}

func TestUnauthenticated(t *testing.T) {
	t.Parallel()
	e := newEnv(t)
	expect(t, e.do("GET", "/api/me/lists", "", nil), 401, "請先登入")
	expect(t, e.do("GET", "/api/me/lists", "forged-token", nil), 401, "登入狀態已失效，請重新登入")
	expect(t, e.do("POST", "/api/auth/dev-login", "", map[string]string{"handle": "mallory"}), 401, "帳號不存在")
}

// 越權：bob 拿 alice 的清單 id 讀、寫、刪，都碰不到 alice 的資料。
func TestCrossUserAccess(t *testing.T) {
	t.Parallel()
	e := newEnv(t)
	alice, bob := e.login("alice"), e.login("bob")
	expect(t, e.do("PUT", "/api/me/lists/trip-0001?base=0", alice, newList("trip-0001", nil)), 201, "")

	expect(t, e.do("GET", "/api/me/lists/trip-0001", bob, nil), 404, "找不到這份清單")
	expect(t, e.do("GET", "/api/me/lists/trip-0001/progress", bob, nil), 404, "找不到這份清單")
	expect(t, e.do("DELETE", "/api/me/lists/trip-0001", bob, nil), 200, "") // 刪的是 bob 自己命名空間裡的 id
	expect(t, e.do("GET", "/api/me/lists/trip-0001", alice, nil), 200, "")  // alice 的那份還在
	if n := len(e.do("GET", "/api/me/lists", bob, nil).body["lists"].([]any)); n != 0 {
		t.Fatalf("bob 看到 %d 份清單", n)
	}
}

// 重複操作與併發：同一份清單重複建立、拿舊版本寫入，都回 409 並附上伺服器那一份。
func TestVersionConflict(t *testing.T) {
	t.Parallel()
	e := newEnv(t)
	tok := e.login("alice")
	first := e.do("PUT", "/api/me/lists/trip-0001?base=0", tok, newList("trip-0001", nil))
	expect(t, first, 201, "")

	dup := e.do("PUT", "/api/me/lists/trip-0001?base=0", tok, newList("trip-0001", nil))
	expect(t, dup, 409, "這份清單已在其他裝置修改，請合併後再送出")
	if dup.body["conflict"] != true || dup.body["list"] == nil {
		t.Fatalf("衝突回應要附伺服器版：%s", dup.raw)
	}

	v1 := int64(first.body["list"].(map[string]any)["updatedAt"].(float64))
	path := fmt.Sprintf("/api/me/lists/trip-0001?base=%d", v1)
	expect(t, e.do("PUT", path, tok, newList("trip-0001", nil)), 200, "")
	expect(t, e.do("PUT", path, tok, newList("trip-0001", nil)), 409, "") // 同一個 base 第二次就是舊的

	// 用戶端以為存在（base > 0），伺服器上卻沒有
	ghost := e.do("PUT", "/api/me/lists/trip-0002?base=5", tok, newList("trip-0002", nil))
	expect(t, ghost, 409, "")
	if ghost.body["list"] != nil {
		t.Fatalf("伺服器上沒有時 list 應為 null：%s", ghost.raw)
	}
}

// 付費規則：沒買的付費專區、即將推出的專區都不能加入清單，公版清單也不給完整內容。
func TestPackRules(t *testing.T) {
	t.Parallel()
	e := newEnv(t)
	bob := e.login("bob")
	expect(t, e.do("PUT", "/api/me/lists/trip-0001?base=0", bob, newList("trip-0001", []int64{1})), 403, "還沒有「寵物專區」的使用權")
	expect(t, e.do("PUT", "/api/me/lists/trip-0001?base=0", bob, newList("trip-0001", []int64{3})), 403, "「滑雪專區」尚未開放")
	expect(t, e.do("PUT", "/api/me/lists/trip-0001?base=0", bob, newList("trip-0001", []int64{99})), 400, "專區不正確")
	expect(t, e.do("PUT", "/api/me/lists/trip-0001?base=0", bob, newList("trip-0001", []int64{2})), 201, "") // 免費專區可以

	cat := e.do("GET", "/api/catalog", bob, nil)
	for _, it := range cat.body["items"].([]any) {
		if it.(map[string]any)["name"] == "外出籠" {
			t.Fatal("沒買寵物專區卻拿到完整物品")
		}
	}
	pet := cat.body["packs"].([]any)[0].(map[string]any)
	// 5 個物品裡「飼料」在國內與托運各一個，預覽去重後是 4 個名稱
	if pet["usable"] != false || pet["itemCount"] != 5.0 || len(pet["preview"].([]any)) != 4 {
		t.Fatalf("寵物專區預覽不對：%v", pet)
	}
}

func TestBadInput(t *testing.T) {
	t.Parallel()
	e := newEnv(t)
	tok := e.login("alice")
	put := func(path string, body any) resp { return e.do("PUT", path, tok, body) }

	expect(t, put("/api/me/lists/trip-0001?base=0", "{not json"), 400, "格式錯誤")
	expect(t, e.do("POST", "/api/auth/dev-login", "", `{"handle":"alice"} trailing`), 400, "格式錯誤")
	expect(t, put("/api/me/lists/trip-0001?base=10000000000000", newList("trip-0001", nil)), 400, "base 版本不正確")
	expect(t, put("/api/me/lists/trip-0001", newList("trip-0001", nil)), 400, "base 版本不正確")
	expect(t, put("/api/me/lists/trip-0001?base=-1", newList("trip-0001", nil)), 400, "base 版本不正確")
	expect(t, put("/api/me/lists/bad!id?base=0", newList("trip-0001", nil)), 400, "清單 id 不正確")
	expect(t, put("/api/me/lists/trip-0002?base=0", newList("trip-0001", nil)), 400, "清單 id 與網址不一致")

	cases := []struct {
		field string
		value any
		msg   string
	}{
		{"name", "", "名稱不能空白"},
		{"name", strings.Repeat("長", 41), "名稱最多 40 個字"},
		{"type", "space", "旅遊類型不正確"},
		{"startDate", "2027/01/20", "出發日期格式不正確"},
		{"createdAt", 0, "清單時間不正確"},
		{"updatedAt", int64(9223372036854775807), "清單時間不正確"},
		{"checks", map[string]bool{"x:1": true}, "勾選項目不正確"},
		{"custom", []map[string]any{{"id": "cust-0001", "name": "相機", "bag": "domestic", "categoryId": 1}}, "自訂物品內容不正確"},
	}
	for _, c := range cases {
		l := newList("trip-0001", nil)
		l[c.field] = c.value
		expect(t, put("/api/me/lists/trip-0001?base=0", l), 400, c.msg)
	}

	big := newList("trip-0001", nil)
	big["name"] = strings.Repeat("a", 70<<10)
	expect(t, put("/api/me/lists/trip-0001?base=0", big), 413, "內容太大")
}

// 清單名稱與自訂物品名稱含控制字元或雙向覆寫字元時回 400。
func TestNameDisallowedRunes(t *testing.T) {
	t.Parallel()
	e := newEnv(t)
	tok := e.login("alice")
	cases := []struct{ name, value string }{
		{"NUL", "東京\x00五天"},
		{"換行", "東京\n五天"},
		{"DEL", "東京\x7f五天"},
		{"C1", "東京\u0085五天"},
		{"RLO", "東京\u202e五天"},
		{"RLI", "東京\u2067五天"},
	}
	for _, c := range cases {
		t.Run(c.name+"／清單名稱", func(t *testing.T) {
			l := newList("trip-0001", nil)
			l["name"] = c.value
			expect(t, e.do("PUT", "/api/me/lists/trip-0001?base=0", tok, l), 400, "名稱含有不允許的字元")
		})
		t.Run(c.name+"／自訂物品名稱", func(t *testing.T) {
			l := newList("trip-0001", nil)
			l["custom"] = []map[string]any{{"id": "cust-0001", "name": c.value, "bag": "carryon", "categoryId": 6}}
			expect(t, e.do("PUT", "/api/me/lists/trip-0001?base=0", tok, l), 400, "名稱含有不允許的字元")
		})
	}
}

// 額度：自訂物品名稱跨清單合併計算，超過 25 種擋下；已經在用的名稱不耗額度。
func TestCustomQuota(t *testing.T) {
	t.Parallel()
	e := newEnv(t)
	tok := e.login("carol")
	withCustoms := func(id string, from, to int) map[string]any {
		l := newList(id, nil)
		var cs []map[string]any
		for i := from; i < to; i++ {
			cs = append(cs, map[string]any{"id": fmt.Sprintf("cust-%04d", i), "name": fmt.Sprintf("物品%d", i), "bag": "carryon", "categoryId": 6})
		}
		l["custom"] = cs
		return l
	}
	expect(t, e.do("PUT", "/api/me/lists/trip-0001?base=0", tok, withCustoms("trip-0001", 0, 20)), 201, "")
	// 第二份：10 個裡有 5 個是同名（不耗額度），新增 5 種 → 剛好 25
	expect(t, e.do("PUT", "/api/me/lists/trip-0002?base=0", tok, withCustoms("trip-0002", 15, 25)), 201, "")
	expect(t, e.do("PUT", "/api/me/lists/trip-0003?base=0", tok, withCustoms("trip-0003", 25, 26)), 400, "自訂物品已達上限（每人 25 種）")
	expect(t, e.do("PUT", "/api/me/lists/trip-0003?base=0", tok, withCustoms("trip-0003", 0, 3)), 201, "")
}

func TestCrossSiteBlocked(t *testing.T) {
	t.Parallel()
	e := newEnv(t)
	tok := e.login("alice")
	expect(t, e.do("DELETE", "/api/me/lists/trip-0001", tok, nil, "Origin", "https://evil.example"), 403, "不接受跨站請求")
	expect(t, e.do("DELETE", "/api/me/lists/trip-0001", tok, nil, "Sec-Fetch-Site", "cross-site"), 403, "不接受跨站請求")
}

func TestLoginRateLimit(t *testing.T) {
	t.Parallel()
	e := newEnv(t)
	var last resp
	for range 15 {
		last = e.do("POST", "/api/auth/dev-login", "", map[string]string{"handle": "alice"})
		if last.code == http.StatusTooManyRequests {
			break
		}
	}
	expect(t, last, 429, "嘗試太頻繁，請稍後再試")
}

func TestRoutingErrorsAreJSON(t *testing.T) {
	t.Parallel()
	e := newEnv(t)
	expect(t, e.do("GET", "/api/nope", "", nil), 404, "找不到")
	expect(t, e.do("POST", "/api/catalog", "", nil), 405, "不支援這個方法")
}

func TestPanicRecovered(t *testing.T) {
	t.Parallel()
	s := &Server{log: slog.New(slog.NewTextHandler(io.Discard, nil))}
	h := s.recoverPanic(http.HandlerFunc(func(http.ResponseWriter, *http.Request) { panic("boom") }))
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest("GET", "/", nil))
	if rec.Code != 500 || !strings.Contains(rec.Body.String(), "系統忙碌") || strings.Contains(rec.Body.String(), "boom") {
		t.Fatalf("panic 沒有被轉成泛用 500：%d %s", rec.Code, rec.Body.String())
	}
}

func TestDevLoginDisabled(t *testing.T) {
	t.Parallel()
	st, err := store.Open(filepath.Join(t.TempDir(), "t.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = st.Close() }()
	ts := httptest.NewServer(New(st, slog.New(slog.NewTextHandler(io.Discard, nil)), Config{}).Handler())
	defer ts.Close()
	res, err := http.Post(ts.URL+"/api/auth/dev-login", "application/json", strings.NewReader(`{"handle":"alice"}`))
	if err != nil {
		t.Fatal(err)
	}
	_ = res.Body.Close()
	if res.StatusCode != 404 {
		t.Fatalf("DEV_LOGIN 關閉時應 404，got %d", res.StatusCode)
	}
}

// 併發：10 個請求同時帶同一個 base 寫入，只能有 1 個成功，其餘都是 409（不會互相蓋掉）。
func TestConcurrentWritesSameBase(t *testing.T) {
	t.Parallel()
	e := newEnv(t)
	tok := e.login("alice")
	first := e.do("PUT", "/api/me/lists/trip-0001?base=0", tok, newList("trip-0001", nil))
	expect(t, first, 201, "")
	path := fmt.Sprintf("/api/me/lists/trip-0001?base=%d", int64(first.body["list"].(map[string]any)["updatedAt"].(float64)))

	codes := make(chan int, 10)
	var wg sync.WaitGroup
	for range 10 {
		wg.Go(func() { codes <- e.do("PUT", path, tok, newList("trip-0001", nil)).code })
	}
	wg.Wait()
	close(codes)
	count := map[int]int{}
	for c := range codes {
		count[c]++
	}
	if count[200] != 1 || count[409] != 9 {
		t.Fatalf("want 1 個 200、9 個 409，got %v", count)
	}
}
