package main

import (
	"context"
	"encoding/json"
	"errors"
	"html"
	"log"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

type App struct {
	cfg   Config
	store Store
	ocr   *OCR
	httpc *http.Client
	// exchange is the Google token call; replaced in tests.
	exchange func(ctx context.Context, code, redirectURI string) (map[string]any, error)

	keyOnce  sync.Once
	keyBytes []byte
	wake     waker

	pages map[string][]byte // public pages with the settings filled in: landing, privacy, terms
	seen  sync.Map          // e-mail -> time of the last "last seen" write (see noteActivity)

	lastActive atomic.Int64 // unix nanos of the last request from a person or a worker (see quiet)
}

func newApp(cfg Config, store Store, ocr *OCR) *App {
	a := &App{cfg: cfg, store: store, ocr: ocr, httpc: &http.Client{Timeout: 15 * time.Second}}
	a.exchange = a.exchangeCode
	_ = os.MkdirAll(a.jobsDir(), 0o755)
	contact := "quản trị viên của dịch vụ"
	if cfg.ContactEmail != "" {
		e := html.EscapeString(cfg.ContactEmail)
		contact = `<a href="mailto:` + e + `">` + e + `</a>`
	}
	history, historyAt := "cho đến khi bạn xoá", "Khi bạn xoá"
	if cfg.HistoryDays > 0 {
		historyAt = strconv.FormatFloat(cfg.HistoryDays, 'g', -1, 64) + " ngày"
		history = "trong " + historyAt
	}
	fill := strings.NewReplacer("__TTL_HOURS__", strconv.FormatFloat(cfg.JobTTLHours, 'g', -1, 64),
		"__HISTORY_AT__", historyAt, "__HISTORY__", history,
		"__SESSION_DAYS__", strconv.FormatFloat(cfg.SessionDays, 'g', -1, 64), "__CONTACT__", contact)
	a.pages = map[string][]byte{}
	for _, name := range []string{"landing", "privacy", "terms"} {
		b, err := os.ReadFile(filepath.Join(cfg.WebDir, name+".html"))
		if err != nil {
			log.Printf("page %s.html not found in WEB_DIR=%s: %v", name, cfg.WebDir, err)
			continue
		}
		a.pages[name] = []byte(fill.Replace(string(b)))
	}
	return a
}

func (a *App) jobsDir() string { return filepath.Join(a.cfg.DataDir, "jobs") }

// apiError is an error with an HTTP status and a message meant for the user.
type apiError struct {
	status int
	detail string
}

func (e *apiError) Error() string { return e.detail }

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

// fail answers in the shape the frontend reads: {"detail": "..."}.
func fail(w http.ResponseWriter, status int, detail string) {
	writeJSON(w, status, map[string]string{"detail": detail})
}

func failErr(w http.ResponseWriter, err error) {
	var ae *apiError
	if errors.As(err, &ae) {
		fail(w, ae.status, ae.detail)
		return
	}
	log.Printf("internal error: %v", err)
	fail(w, http.StatusInternalServerError, "Lỗi máy chủ. Hãy thử lại.")
}

func (a *App) handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", a.health)
	mux.HandleFunc("GET /ping", a.ping)
	mux.HandleFunc("GET /{$}", a.page("landing"))
	mux.HandleFunc("GET /privacy", a.page("privacy"))
	mux.HandleFunc("GET /terms", a.page("terms"))
	mux.HandleFunc("GET /app", a.appPage)
	mux.Handle("GET /static/", a.static())

	mux.HandleFunc("GET /auth/status", a.authStatus)
	mux.HandleFunc("GET /auth/google/login", a.googleLogin)
	mux.HandleFunc("GET /auth/google/callback", a.googleCallback)
	mux.HandleFunc("POST /auth/logout", a.logout)

	mux.HandleFunc("GET /api/templates", a.listTemplates)
	mux.HandleFunc("GET /api/templates/sources", a.templateSources)
	mux.HandleFunc("POST /api/templates/inspect", a.inspectTemplate)
	mux.HandleFunc("POST /api/templates", a.createTemplate)
	mux.HandleFunc("GET /api/templates/{id}", a.getTemplate)
	mux.HandleFunc("PUT /api/templates/{id}", a.updateTemplate)
	mux.HandleFunc("DELETE /api/templates/{id}", a.deleteTemplate)

	mux.HandleFunc("POST /api/jobs", a.createJob)
	mux.HandleFunc("GET /api/jobs", a.listJobs)
	mux.HandleFunc("GET /api/admin/usage", a.adminUsage)
	mux.HandleFunc("GET /api/admin/problems", a.adminProblems)
	mux.HandleFunc("GET /api/admin/jobs/{id}/layout", a.adminLayout)
	mux.HandleFunc("POST /api/jobs/{id}/report", a.reportJob)
	mux.HandleFunc("GET /api/jobs/{id}", a.getJob)
	mux.HandleFunc("DELETE /api/jobs/{id}", a.deleteJob)
	mux.HandleFunc("GET /api/jobs/{id}/result", a.jobFile("result.json"))
	mux.HandleFunc("GET /api/jobs/{id}/preview", a.jobFile("preview.json"))
	mux.HandleFunc("GET /api/jobs/{id}/output", a.jobOutput)
	mux.HandleFunc("GET /api/jobs/{id}/crops/{name}", a.jobCrop)
	mux.HandleFunc("GET /api/jobs/{id}/pages/{page}", a.jobPage)
	mux.HandleFunc("POST /api/jobs/{id}/corrections", a.jobCorrections)

	mux.HandleFunc("GET /worker/jobs/{id}/input", a.workerInput)
	mux.HandleFunc("PUT /worker/jobs/{id}/result", a.workerResult)
	return a.gate(mux)
}

// ------------------------------------------------------------------ pages

func (a *App) page(name string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		body, ok := a.pages[name]
		if !ok {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Header().Set("Cache-Control", "no-cache")
		_, _ = w.Write(body)
	}
}

func (a *App) appPage(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	http.ServeFile(w, r, filepath.Join(a.cfg.WebDir, "app.html"))
}

func (a *App) static() http.Handler {
	fs := http.StripPrefix("/static/", http.FileServer(http.Dir(filepath.Join(a.cfg.WebDir, "static"))))
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/") { // no directory listings
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Cache-Control", "no-cache") // revalidate: a deploy shows up at once
		fs.ServeHTTP(w, r)
	})
}

func (a *App) health(w http.ResponseWriter, r *http.Request) {
	out := map[string]any{"ok": true, "templates": "postgres", "ocr": a.ocr.Health(r.Context())}
	ctx, cancel := context.WithTimeout(r.Context(), 3*time.Second)
	defer cancel()
	if err := a.store.Ping(ctx); err != nil {
		out["templates"] = "error: " + err.Error()
	} else if q, run, err := a.store.QueueStats(ctx); err == nil {
		out["queue"] = map[string]int{"queued": q, "running": run}
		if a.remoteEnabled() {
			if reg, awake, err := a.store.RemoteWorkers(ctx); err == nil {
				out["remote_workers"] = map[string]int{"registered": reg, "answered_last_10min": awake}
			}
		}
	}
	w.Header().Set("Cache-Control", "no-store")
	writeJSON(w, http.StatusOK, out)
}

// ------------------------------------------------------------------ background upkeep

// maintenance deletes expired jobs (uploaded statements are personal financial data) and puts
// jobs of dead workers back in the queue.
// ping keeps the instance awake (scheduled requests in working hours) and answers Render's health
// check. It touches nothing else: the database may sleep meanwhile (Neon scales to zero when idle).
func (a *App) ping(w http.ResponseWriter, _ *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("Content-Type", "text/plain; charset=utf-8")
	_, _ = w.Write([]byte("ok"))
}

// quietAfter: with no request from a person or a worker for this long, the background checks below
// slow down to one round every quietEvery, so an awake instance does not keep the database awake.
const (
	quietAfter = 10 * time.Minute
	quietEvery = 30 * time.Minute
)

func (a *App) markActive() { a.lastActive.Store(time.Now().UnixNano()) }

func (a *App) quiet() bool {
	return time.Since(time.Unix(0, a.lastActive.Load())) > quietAfter
}

func (a *App) maintenance(ctx context.Context) {
	tick := time.NewTicker(10 * time.Second)
	defer tick.Stop()
	a.markActive()
	n := 0
	var lastQuietRound time.Time
	for {
		if !a.quiet() {
			a.nudgeRemote(ctx)
			if n%3 == 0 {
				a.requeueStale(ctx)
			}
			if n%12 == 0 {
				a.cleanup(ctx)
			}
			n++
		} else if time.Since(lastQuietRound) > quietEvery {
			lastQuietRound = time.Now()
			a.nudgeRemote(ctx)
			a.requeueStale(ctx)
			a.cleanup(ctx)
		}
		select {
		case <-ctx.Done():
			return
		case <-tick.C:
		}
	}
}

// a job still queued after a while: remind the remote workers (a wake-up may have been lost, or a
// job was handed off because it needs OCR)
func (a *App) nudgeRemote(ctx context.Context) {
	if t, err := a.store.OldestQueued(ctx); err == nil && t > 0 && nowSec()-t > 8 {
		a.wakeRemote("queued")
		go a.ocr.Wake() // the in-server worker sleeps when idle: a lost wake-up must not cost a 30-minute wait
	}
}

func (a *App) requeueStale(ctx context.Context) {
	re, failed, err := a.store.RequeueStale(ctx, nowSec()-float64(a.cfg.StaleSeconds), 3)
	if err != nil {
		log.Printf("requeue: %v", err)
	} else if re+failed > 0 {
		log.Printf("stale jobs: %d back in the queue, %d failed", re, failed)
		if re > 0 {
			go a.ocr.Wake()
		}
	}
}

// cleanup keeps three promises: page images and other files of a job are gone after JOB_TTL_HOURS,
// the saved result leaves the history after HISTORY_DAYS, and nothing is left on disk without a job.
func (a *App) cleanup(ctx context.Context) {
	ttl := time.Duration(a.cfg.JobTTLHours * float64(time.Hour))
	ttlCutoff := nowSec() - ttl.Seconds()
	historyCutoff := 0.0
	if a.cfg.HistoryDays > 0 {
		historyCutoff = nowSec() - a.cfg.HistoryDays*86400
	}
	ids, err := a.store.DeleteExpiredJobs(ctx, historyCutoff, ttlCutoff)
	if err != nil {
		log.Printf("cleanup: %v", err)
		return
	}
	for _, id := range ids {
		_ = os.RemoveAll(filepath.Join(a.jobsDir(), id))
	}
	purged := 0
	entries, _ := os.ReadDir(a.jobsDir())
	for _, e := range entries {
		info, err := e.Info()
		if err != nil || !e.IsDir() {
			continue
		}
		dir := filepath.Join(a.jobsDir(), e.Name())
		j, err := a.store.GetJob(ctx, e.Name())
		if err != nil {
			continue
		}
		old := time.Since(info.ModTime()) > ttl
		switch {
		case j == nil: // left by an older version or a failed upload
			if time.Since(info.ModTime()) > ttl+time.Hour {
				_ = os.RemoveAll(dir)
			}
		case j.State == "running" || j.CreatedAt >= ttlCutoff:
		case old: // nobody opened it for a while: the result can be rebuilt from the history
			_ = os.RemoveAll(dir)
		default: // still being looked at: keep the rebuilt files, never the images or the PDF
			for _, name := range []string{"pages", "crops", "ocr", "input.pdf"} {
				if _, err := os.Stat(filepath.Join(dir, name)); err == nil {
					_ = os.RemoveAll(filepath.Join(dir, name))
					purged++
				}
			}
		}
	}
	if len(ids)+purged > 0 {
		log.Printf("cleanup: %d jobs deleted, %d image folders / PDFs removed", len(ids), purged)
	}
}
