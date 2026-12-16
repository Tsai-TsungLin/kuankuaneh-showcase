// Package api 是 HTTP 層：路由、中介層（panic 回收、request id、同源檢查、限流）、驗證與錯誤回應。
// 錯誤一律回 {"error":"中文訊息"}；內部錯誤細節只寫 log，不回給用戶端。
package api

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"runtime/debug"
	"sync"
	"time"

	"golang.org/x/time/rate"

	"github.com/Tsai-TsungLin/kuankuaneh-showcase/golang/internal/lists"
	"github.com/Tsai-TsungLin/kuankuaneh-showcase/golang/internal/store"
)

const (
	maxBody    = lists.MaxBytes
	sessionTTL = 24 * time.Hour
	// maxLimiters 是限流表的大小上限：滿了先清閒置超過 10 分鐘的，還是滿就隨機淘汰一成，不拒絕新來源
	// （拒絕的話，攻擊者灌滿這張表就能讓所有人都被限流）。
	maxLimiters = 10000
)

// Config 是伺服器設定。
type Config struct {
	DevLogin bool // 開放 /api/auth/dev-login（展示用的假登入）
}

type Server struct {
	store *store.Store
	log   *slog.Logger
	cfg   Config
	now   func() time.Time

	limMu    sync.Mutex
	limiters map[string]*keyedLimiter
}

type keyedLimiter struct {
	lim  *rate.Limiter
	last time.Time
}

func New(st *store.Store, log *slog.Logger, cfg Config) *Server {
	return &Server{store: st, log: log, cfg: cfg, now: time.Now, limiters: map[string]*keyedLimiter{}}
}

// Handler 組出整個 HTTP handler。中介層由外到內：panic 回收 → request id 與存取 log → 安全標頭 → 同源檢查 → 路由。
func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", s.healthz)
	mux.HandleFunc("GET /api/catalog", s.catalog)
	mux.HandleFunc("POST /api/auth/dev-login", s.devLogin)
	mux.HandleFunc("POST /api/auth/logout", s.auth(s.logout))
	mux.HandleFunc("GET /api/me", s.auth(s.me))
	mux.HandleFunc("GET /api/me/lists", s.auth(s.getLists))
	mux.HandleFunc("GET /api/me/lists/{id}", s.auth(s.getList))
	mux.HandleFunc("PUT /api/me/lists/{id}", s.auth(s.putList))
	mux.HandleFunc("DELETE /api/me/lists/{id}", s.auth(s.deleteList))
	mux.HandleFunc("GET /api/me/lists/{id}/progress", s.auth(s.progress))

	h := jsonFallback(mux)
	h = s.sameOrigin(h)
	h = securityHeaders(h)
	h = s.accessLog(h)
	h = s.recoverPanic(h)
	return h
}

// jsonFallback 讓找不到路由（404）與方法不對（405）也回 JSON 錯誤格式，而不是 net/http 預設的純文字。
func jsonFallback(mux *http.ServeMux) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		h, pattern := mux.Handler(r)
		if pattern != "" {
			mux.ServeHTTP(w, r)
			return
		}
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, r)
		if rec.Code == http.StatusMethodNotAllowed {
			w.Header().Set("Allow", rec.Header().Get("Allow"))
			writeErr(w, http.StatusMethodNotAllowed, "不支援這個方法")
			return
		}
		writeErr(w, http.StatusNotFound, "找不到")
	})
}

type ctxKey int

const (
	ctxUser ctxKey = iota
	ctxToken
	ctxReqID
)

func userOf(r *http.Request) store.User {
	u, _ := r.Context().Value(ctxUser).(store.User)
	return u
}

func reqIDOf(r *http.Request) string {
	id, _ := r.Context().Value(ctxReqID).(string)
	return id
}

// statusWriter 記下回應碼給存取 log 用。
type statusWriter struct {
	http.ResponseWriter
	status int
}

func (w *statusWriter) WriteHeader(code int) {
	if w.status == 0 {
		w.status = code
	}
	w.ResponseWriter.WriteHeader(code)
}

func (w *statusWriter) Write(b []byte) (int, error) {
	if w.status == 0 {
		w.status = http.StatusOK
	}
	return w.ResponseWriter.Write(b)
}

// accessLog 每個請求配一個 request id（也放進回應標頭，使用者回報問題時可以對 log），
// 並記一行存取 log。只記方法、路由樣板、狀態與耗時：不記 body、不記 token。
func (s *Server) accessLog(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		start := s.now()
		id := newID()
		w.Header().Set("X-Request-Id", id)
		sw := &statusWriter{ResponseWriter: w}
		r = r.WithContext(context.WithValue(r.Context(), ctxReqID, id))
		next.ServeHTTP(sw, r)
		s.log.Info("request", "request_id", id, "method", r.Method, "path", r.URL.Path,
			"status", sw.status, "dur_ms", s.now().Sub(start).Milliseconds())
	})
}

// recoverPanic 接住 handler 的 panic：寫 log（含 stack），回 500 泛用訊息，行程不中斷。
func (s *Server) recoverPanic(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		defer func() {
			if v := recover(); v != nil {
				if err, ok := v.(error); ok && errors.Is(err, http.ErrAbortHandler) {
					panic(v)
				}
				s.log.Error("panic", "path", r.URL.Path, "panic", fmt.Sprint(v), "stack", string(debug.Stack()))
				writeErr(w, http.StatusInternalServerError, "系統忙碌，請稍後再試")
			}
		}()
		next.ServeHTTP(w, r)
	})
}

func securityHeaders(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		h := w.Header()
		h.Set("X-Content-Type-Options", "nosniff")
		h.Set("X-Frame-Options", "DENY")
		h.Set("Referrer-Policy", "no-referrer")
		next.ServeHTTP(w, r)
	})
}

// sameOrigin 擋跨站的寫入請求（CSRF 的第二道防線；第一道是 token 放在 Authorization 標頭，瀏覽器不會自動帶）。
// 瀏覽器送的跨站請求會帶 Sec-Fetch-Site: cross-site 或不同網域的 Origin；Postman、curl 不帶 Origin，照常放行。
func (s *Server) sameOrigin(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodGet || r.Method == http.MethodHead || r.Method == http.MethodOptions {
			next.ServeHTTP(w, r)
			return
		}
		if r.Header.Get("Sec-Fetch-Site") == "cross-site" {
			writeErr(w, http.StatusForbidden, "不接受跨站請求")
			return
		}
		if o := r.Header.Get("Origin"); o != "" {
			u, err := url.Parse(o)
			if err != nil || u.Host != r.Host {
				writeErr(w, http.StatusForbidden, "不接受跨站請求")
				return
			}
		}
		next.ServeHTTP(w, r)
	})
}

// allow 以 key 為單位限流。
func (s *Server) allow(key string, every rate.Limit, burst int) bool {
	now := s.now()
	s.limMu.Lock()
	defer s.limMu.Unlock()
	l := s.limiters[key]
	if l == nil {
		if len(s.limiters) >= maxLimiters {
			s.evict(now)
		}
		l = &keyedLimiter{lim: rate.NewLimiter(every, burst)}
		s.limiters[key] = l
	}
	l.last = now
	return l.lim.AllowN(now, 1)
}

// evict 先清閒置超過 10 分鐘的；還是滿就隨機淘汰一成（map 的走訪順序本來就是隨機的）。
func (s *Server) evict(now time.Time) {
	for k, l := range s.limiters {
		if now.Sub(l.last) > 10*time.Minute {
			delete(s.limiters, k)
		}
	}
	drop := len(s.limiters) - maxLimiters*9/10
	for k := range s.limiters {
		if drop <= 0 {
			break
		}
		delete(s.limiters, k)
		drop--
	}
}

// clientIP 只看連線來源。這個服務前面沒有可信任的反向代理，所以刻意不讀 X-Forwarded-For（用戶端可以偽造）。
func clientIP(r *http.Request) string {
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		return r.RemoteAddr
	}
	return host
}

func newID() string {
	b := make([]byte, 8)
	_, _ = rand.Read(b)
	return hex.EncodeToString(b)
}

func writeJSON(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(v)
}

func writeErr(w http.ResponseWriter, code int, msg string) {
	writeJSON(w, code, map[string]string{"error": msg})
}

// readJSON 解析 body；超過上限回 413，格式錯誤（含 JSON 後面還接著其他內容）回 400。
// 回 false 時已經回應過，呼叫端直接 return。
func readJSON(w http.ResponseWriter, r *http.Request, v any) bool {
	dec := json.NewDecoder(http.MaxBytesReader(w, r.Body, maxBody))
	err := dec.Decode(v)
	if err == nil {
		if _, extra := dec.Token(); errors.Is(extra, io.EOF) {
			return true
		} else if extra == nil {
			err = errors.New("trailing data")
		} else {
			err = extra
		}
	}
	var tooBig *http.MaxBytesError
	if errors.As(err, &tooBig) {
		writeErr(w, http.StatusRequestEntityTooLarge, "內容太大")
		return false
	}
	writeErr(w, http.StatusBadRequest, "格式錯誤")
	return false
}

// fail 依錯誤類型回應：可預期的錯誤回對應狀態碼與中文訊息；其他一律 500 泛用訊息，細節只寫 log。
func (s *Server) fail(w http.ResponseWriter, r *http.Request, err error) {
	var ue lists.UserError
	var conflict *store.ConflictError
	switch {
	case errors.As(err, &ue):
		writeErr(w, http.StatusBadRequest, ue.Error())
	case errors.As(err, &conflict):
		writeJSON(w, http.StatusConflict, map[string]any{
			"error": "這份清單已在其他裝置修改，請合併後再送出", "conflict": true, "list": conflict.Current,
		})
	case errors.Is(err, store.ErrDeleted):
		writeJSON(w, http.StatusGone, map[string]any{"error": "這份清單已經刪除", "deleted": true})
	case errors.Is(err, store.ErrNotFound):
		writeErr(w, http.StatusNotFound, "找不到這份清單")
	case errors.Is(err, store.ErrTooMany):
		writeErr(w, http.StatusBadRequest, "清單最多 200 份")
	case errors.Is(err, context.Canceled) && r.Context().Err() != nil:
		// 用戶端已斷線：不必回應，也不算錯誤
	default:
		s.log.Error("internal error", "request_id", reqIDOf(r), "path", r.URL.Path, "err", err)
		writeErr(w, http.StatusInternalServerError, "系統忙碌，請稍後再試")
	}
}

func (s *Server) healthz(w http.ResponseWriter, r *http.Request) {
	ctx, cancel := context.WithTimeout(r.Context(), 2*time.Second)
	defer cancel()
	if err := s.store.Ping(ctx); err != nil {
		s.log.Error("healthz", "err", err)
		writeErr(w, http.StatusServiceUnavailable, "資料庫無法連線")
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
}
