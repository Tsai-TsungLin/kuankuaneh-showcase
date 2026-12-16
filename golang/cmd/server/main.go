// Command server 啟動款款欸展示版 API。
//
// 環境變數（範例見 repo 根目錄 .env.example）：
//
//	ADDR       監聽位址，預設 :8080
//	DB_PATH    SQLite 檔案路徑，預設 ./data/showcase.db
//	DEV_LOGIN  "1" 才開放 /api/auth/dev-login（展示用假登入）
package main

import (
	"context"
	"errors"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"

	"github.com/Tsai-TsungLin/kuankuaneh-showcase/golang/internal/api"
	"github.com/Tsai-TsungLin/kuankuaneh-showcase/golang/internal/store"
)

func main() {
	log := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	if err := run(log); err != nil {
		log.Error("server stopped", "err", err)
		os.Exit(1)
	}
}

func env(key, def string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return def
}

func run(log *slog.Logger) error {
	dbPath := env("DB_PATH", "./data/showcase.db")
	if err := os.MkdirAll(filepath.Dir(dbPath), 0o750); err != nil {
		return err
	}
	st, err := store.Open(dbPath)
	if err != nil {
		return err
	}
	defer func() { _ = st.Close() }()

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if err := st.Seed(ctx); err != nil {
		return err
	}

	srv := &http.Server{
		Addr:              env("ADDR", ":8080"),
		Handler:           api.New(st, log, api.Config{DevLogin: os.Getenv("DEV_LOGIN") == "1"}).Handler(),
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       15 * time.Second,
		WriteTimeout:      15 * time.Second,
		IdleTimeout:       60 * time.Second,
	}
	errc := make(chan error, 1)
	go func() {
		log.Info("listening", "addr", srv.Addr)
		errc <- srv.ListenAndServe()
	}()
	select {
	case err := <-errc:
		if !errors.Is(err, http.ErrServerClosed) {
			return err
		}
	case <-ctx.Done():
	}
	// 收到關機訊號：停止收新連線，給進行中的請求 5 秒收尾
	shutdownCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	return srv.Shutdown(shutdownCtx)
}
