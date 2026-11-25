// Command api is the public backend: pages, sign-in, templates, uploads and the job queue.
// OCR and Excel work is done by the Python workers (apps/ocr-service), which take jobs from
// the same Postgres queue; this process never blocks on a conversion.
package main

import (
	"context"
	"errors"
	"log"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"
)

func main() {
	cfg := loadConfig()
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	store, err := newPGStore(ctx, cfg)
	if err != nil {
		log.Fatalf("database: %v", err)
	}
	app := newApp(cfg, store, newOCR(cfg))
	go app.maintenance(ctx)

	srv := &http.Server{
		Addr:              cfg.Addr,
		Handler:           app.handler(),
		ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout:       120 * time.Second,
		MaxHeaderBytes:    64 << 10,
		// no read/write timeout: uploads and downloads of large files on slow links are legitimate
	}
	go func() {
		<-ctx.Done()
		shut, cancel := context.WithTimeout(context.Background(), 15*time.Second)
		defer cancel()
		_ = srv.Shutdown(shut)
	}()
	log.Printf("api listening on %s (google sign-in: %v, admin password: %v, ocr: %s)",
		cfg.Addr, app.googleEnabled(), app.adminPasswordSet(), cfg.OCRURL)
	if !app.authRequired() {
		log.Printf("WARNING: no sign-in configured (APP_PASSWORD / GOOGLE_CLIENT_ID): do not expose this publicly")
	}
	if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Print(err)
		os.Exit(1)
	}
}
