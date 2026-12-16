package api

import (
	"context"
	"crypto/rand"
	"encoding/base64"
	"errors"
	"net/http"
	"strconv"
	"strings"

	"golang.org/x/time/rate"

	"github.com/Tsai-TsungLin/kuankuaneh-showcase/golang/internal/lists"
	"github.com/Tsai-TsungLin/kuankuaneh-showcase/golang/internal/store"
)

// bearer 取出 Authorization: Bearer <token>；沒帶回空字串。
func bearer(r *http.Request) string {
	h := r.Header.Get("Authorization")
	if t, ok := strings.CutPrefix(h, "Bearer "); ok {
		return strings.TrimSpace(t)
	}
	return ""
}

// auth 要求登入：token 必須存在且未過期，否則 401。通過後把帳號放進 context。
func (s *Server) auth(next http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		tok := bearer(r)
		if tok == "" {
			writeErr(w, http.StatusUnauthorized, "請先登入")
			return
		}
		u, err := s.store.UserBySession(r.Context(), tok)
		if errors.Is(err, store.ErrNotFound) {
			writeErr(w, http.StatusUnauthorized, "登入狀態已失效，請重新登入")
			return
		}
		if err != nil {
			s.fail(w, r, err)
			return
		}
		ctx := context.WithValue(r.Context(), ctxUser, u)
		ctx = context.WithValue(ctx, ctxToken, tok)
		next(w, r.WithContext(ctx))
	}
}

// devLogin 是展示用的假登入：用 seed 的帳號代號換一個 session token。
// 正式產品這裡是 LINE／Google OAuth；展示版換成這支，評審才能不靠第三方帳號用 Postman 測。
// DEV_LOGIN 沒開時整支回 404，跟不存在一樣。
func (s *Server) devLogin(w http.ResponseWriter, r *http.Request) {
	if !s.cfg.DevLogin {
		writeErr(w, http.StatusNotFound, "找不到")
		return
	}
	if !s.allow("login/"+clientIP(r), rate.Limit(1), 10) {
		writeErr(w, http.StatusTooManyRequests, "嘗試太頻繁，請稍後再試")
		return
	}
	var body struct {
		Handle string `json:"handle"`
	}
	if !readJSON(w, r, &body) {
		return
	}
	handle := strings.TrimSpace(body.Handle)
	if handle == "" || len(handle) > 32 {
		writeErr(w, http.StatusBadRequest, "帳號代號不正確")
		return
	}
	u, err := s.store.UserByHandle(r.Context(), handle)
	if errors.Is(err, store.ErrNotFound) {
		writeErr(w, http.StatusUnauthorized, "帳號不存在")
		return
	}
	if err != nil {
		s.fail(w, r, err)
		return
	}
	raw := make([]byte, 32)
	if _, err := rand.Read(raw); err != nil {
		s.fail(w, r, err)
		return
	}
	tok := base64.RawURLEncoding.EncodeToString(raw)
	expires := s.now().Add(sessionTTL)
	if err := s.store.CreateSession(r.Context(), u.ID, tok, expires); err != nil {
		s.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"token": tok, "expiresAt": expires.UnixMilli(), "user": u})
}

func (s *Server) logout(w http.ResponseWriter, r *http.Request) {
	tok, _ := r.Context().Value(ctxToken).(string)
	if err := s.store.DeleteSession(r.Context(), tok); err != nil {
		s.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]bool{"ok": true})
}

func (s *Server) me(w http.ResponseWriter, r *http.Request) {
	writeJSON(w, http.StatusOK, map[string]any{"user": userOf(r)})
}

type bagOut struct {
	ID   string `json:"id"`
	Name string `json:"name"`
}

type categoryOut struct {
	ID     int64  `json:"id"`
	Bag    string `json:"bag"`
	Name   string `json:"name"`
	PackID *int64 `json:"packId"`
}

type itemOut struct {
	ID         int64  `json:"id"`
	CategoryID int64  `json:"categoryId"`
	Name       string `json:"name"`
}

type packOut struct {
	ID        int64    `json:"id"`
	Slug      string   `json:"slug"`
	Name      string   `json:"name"`
	Status    string   `json:"status"`
	PriceTWD  int      `json:"priceTwd"`
	Owned     bool     `json:"owned"`
	Usable    bool     `json:"usable"`
	ItemCount int      `json:"itemCount"`
	Preview   []string `json:"preview"`
}

var bags = []bagOut{{lists.BagDomestic, "國內行李"}, {lists.BagChecked, "托運行李"}, {lists.BagCarryOn, "隨身行李"}}

// usable 是付費規則的唯一判斷點：免費專區人人可用；付費專區要買過；即將推出的誰都不能用。
func usable(p store.Pack, owned map[int64]bool) bool {
	return p.Status == "free" || (p.Status == "paid" && owned[p.ID])
}

// catalog 回傳公版清單。登入可選：帶 token 時依擁有的專區決定能看到哪些內容。
// 不能用的專區只給物品數量與最多 5 個名稱的預覽，完整的物品 id 與分類拿不到。
func (s *Server) catalog(w http.ResponseWriter, r *http.Request) {
	owned := map[int64]bool{}
	if tok := bearer(r); tok != "" {
		u, err := s.store.UserBySession(r.Context(), tok)
		if errors.Is(err, store.ErrNotFound) {
			writeErr(w, http.StatusUnauthorized, "登入狀態已失效，請重新登入")
			return
		}
		if err != nil {
			s.fail(w, r, err)
			return
		}
		for _, id := range u.OwnedPacks {
			owned[id] = true
		}
	}
	c, err := s.store.LoadCatalog(r.Context())
	if err != nil {
		s.fail(w, r, err)
		return
	}
	open := map[int64]bool{}
	for _, p := range c.Packs {
		open[p.ID] = usable(p, owned)
	}
	catPack := map[int64]int64{}
	for _, cat := range c.Categories {
		catPack[cat.ID] = cat.PackID
	}
	count := map[int64]int{}
	names := map[int64][]string{}
	seenName := map[int64]map[string]bool{}
	for _, it := range c.Items {
		if p := catPack[it.CategoryID]; p != 0 {
			count[p]++
			// 同一個專區在不同行李位置可能有同名物品（例如國內與托運都有「飼料」），預覽只列一次
			if seenName[p] == nil {
				seenName[p] = map[string]bool{}
			}
			if len(names[p]) < 5 && !seenName[p][it.Name] {
				seenName[p][it.Name] = true
				names[p] = append(names[p], it.Name)
			}
		}
	}

	out := struct {
		Bags       []bagOut      `json:"bags"`
		Categories []categoryOut `json:"categories"`
		Items      []itemOut     `json:"items"`
		Packs      []packOut     `json:"packs"`
	}{Bags: bags, Categories: []categoryOut{}, Items: []itemOut{}, Packs: []packOut{}}
	for _, cat := range c.Categories {
		if cat.PackID != 0 && !open[cat.PackID] {
			continue
		}
		co := categoryOut{ID: cat.ID, Bag: cat.Bag, Name: cat.Name}
		if cat.PackID != 0 {
			co.PackID = &cat.PackID
		}
		out.Categories = append(out.Categories, co)
	}
	for _, it := range c.Items {
		if p := catPack[it.CategoryID]; p != 0 && !open[p] {
			continue
		}
		out.Items = append(out.Items, itemOut{ID: it.ID, CategoryID: it.CategoryID, Name: it.Name})
	}
	for _, p := range c.Packs {
		po := packOut{ID: p.ID, Slug: p.Slug, Name: p.Name, Status: p.Status, PriceTWD: p.PriceTWD,
			Owned: owned[p.ID], Usable: open[p.ID], ItemCount: count[p.ID], Preview: []string{}}
		if !po.Usable {
			po.Preview = append(po.Preview, names[p.ID]...)
		}
		out.Packs = append(out.Packs, po)
	}
	// 內容因人而異（擁有的專區不同），不可以被共用快取存下來
	w.Header().Set("Vary", "Authorization")
	writeJSON(w, http.StatusOK, out)
}

func (s *Server) getLists(w http.ResponseWriter, r *http.Request) {
	ls, err := s.store.Lists(r.Context(), userOf(r).ID)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"lists": ls})
}

// pathID 取出網址上的清單 id 並檢查格式；不合法時已回 400。
func pathID(w http.ResponseWriter, r *http.Request) (string, bool) {
	id := r.PathValue("id")
	if !lists.ValidID(id) {
		writeErr(w, http.StatusBadRequest, "清單 id 不正確")
		return "", false
	}
	return id, true
}

// getList 只查自己的清單：別人的清單 id 一律 404，不透露「存在但不是你的」。
func (s *Server) getList(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	l, err := s.store.List(r.Context(), userOf(r).ID, id)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"list": l})
}

func (s *Server) writeLimited(w http.ResponseWriter, r *http.Request) bool {
	if !s.allow("write/"+strconv.FormatInt(userOf(r).ID, 10), rate.Limit(5), 30) {
		writeErr(w, http.StatusTooManyRequests, "操作太頻繁，請稍後再試")
		return true
	}
	return false
}

// putList 建立或更新一份清單（樂觀鎖，規則見 store.PutList）。
func (s *Server) putList(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok || s.writeLimited(w, r) {
		return
	}
	base, err := strconv.ParseInt(r.URL.Query().Get("base"), 10, 64)
	if err != nil || base < 0 || base > lists.MaxTime {
		writeErr(w, http.StatusBadRequest, "base 版本不正確")
		return
	}
	var l lists.List
	if !readJSON(w, r, &l) {
		return
	}
	if err := lists.Normalize(&l); err != nil {
		s.fail(w, r, err)
		return
	}
	if l.ID != id {
		writeErr(w, http.StatusBadRequest, "清單 id 與網址不一致")
		return
	}
	u := userOf(r)
	code, msg, err := s.checkPacks(r.Context(), l.Packs, u)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	if code != 0 {
		writeErr(w, code, msg)
		return
	}
	res, err := s.store.PutList(r.Context(), u.ID, l, base)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	code = http.StatusOK
	if res.Created {
		code = http.StatusCreated
	}
	writeJSON(w, code, map[string]any{"list": res.List, "conflict": false})
}

// checkPacks 是付費規則：清單只能加入「現在能用」的專區。不存在 400、即將推出或沒買 403。
func (s *Server) checkPacks(ctx context.Context, ids []int64, u store.User) (int, string, error) {
	if len(ids) == 0 {
		return 0, "", nil
	}
	c, err := s.store.LoadCatalog(ctx)
	if err != nil {
		return 0, "", err
	}
	byID := map[int64]store.Pack{}
	for _, p := range c.Packs {
		byID[p.ID] = p
	}
	owned := map[int64]bool{}
	for _, id := range u.OwnedPacks {
		owned[id] = true
	}
	for _, id := range ids {
		p, ok := byID[id]
		switch {
		case !ok:
			return http.StatusBadRequest, "專區不正確", nil
		case p.Status == "coming_soon":
			return http.StatusForbidden, "「" + p.Name + "」尚未開放", nil
		case !usable(p, owned):
			return http.StatusForbidden, "還沒有「" + p.Name + "」的使用權", nil
		}
	}
	return 0, "", nil
}

func (s *Server) deleteList(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok || s.writeLimited(w, r) {
		return
	}
	if err := s.store.DeleteList(r.Context(), userOf(r).ID, id); err != nil {
		s.fail(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]bool{"ok": true})
}

// progress 依目前的公版清單與擁有權算出打包進度。
func (s *Server) progress(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	u := userOf(r)
	l, err := s.store.List(r.Context(), u.ID, id)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	c, err := s.store.LoadCatalog(r.Context())
	if err != nil {
		s.fail(w, r, err)
		return
	}
	owned := map[int64]bool{}
	for _, pid := range u.OwnedPacks {
		owned[pid] = true
	}
	open := map[int64]bool{}
	for _, p := range c.Packs {
		open[p.ID] = usable(p, owned)
	}
	catOf := map[int64]store.Category{}
	for _, cat := range c.Categories {
		catOf[cat.ID] = cat
	}
	items := make([]lists.CatalogItem, 0, len(c.Items))
	for _, it := range c.Items {
		cat := catOf[it.CategoryID]
		items = append(items, lists.CatalogItem{ID: it.ID, Bag: cat.Bag, PackID: cat.PackID})
	}
	writeJSON(w, http.StatusOK, lists.ComputeProgress(l, items, open))
}
