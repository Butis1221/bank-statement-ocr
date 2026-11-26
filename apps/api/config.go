package main

import (
	"os"
	"strconv"
	"strings"
)

// Config is read from environment variables (see .env.example).
type Config struct {
	Addr          string // listen address, ":8000"
	DatabaseURL   string // Postgres: templates + job queue
	DataDir       string // shared with the OCR workers: DataDir/jobs/<id>/...
	WebDir        string // landing.html, app.html, static/
	OCRURL        string // internal address of the Python OCR service
	InternalToken string // shared secret for the calls to the OCR service

	AppPassword        string // admin password (HTTP Basic, user "admin")
	AppPasswordSHA256  string // or only its SHA-256 (hex): the password itself never sits in the config
	GoogleClientID     string
	GoogleClientSecret string
	AllowedEmails      string // comma separated e-mails / @domains; empty = any Google account
	AdminEmails        string // comma separated e-mails that see the Quản trị tab (who uses the app)
	SessionSecret      string // empty = random key kept in DataDir/session.key
	SessionDays        float64
	PublicURL          string // https://… when the app has a fixed address
	WorkerToken        string // remote OCR workers authenticate with this (Bearer) …
	WorkerTokenSHA256  string // … or only its SHA-256 is configured here
	ContactEmail       string // shown on the privacy / terms pages

	JobTTLHours   float64 // page images, crops and other files of a job are deleted after this long
	HistoryDays   float64 // the saved result (database) stays in the account's history this long; 0 = until deleted
	MaxUploadMB   int
	MaxActiveJobs int // per account: queued + running at the same time (0 = no limit)
	MaxQueue      int // whole system: refuse new uploads above this many queued jobs (0 = no limit)
	StaleSeconds  int // a running job without a heartbeat for this long goes back to the queue
	DBMaxConns    int
}

func env(name, def string) string {
	if v, ok := os.LookupEnv(name); ok && strings.TrimSpace(v) != "" {
		return strings.TrimSpace(v)
	}
	return def
}

func envInt(name string, def int) int {
	if n, err := strconv.Atoi(env(name, "")); err == nil {
		return n
	}
	return def
}

func envFloat(name string, def float64) float64 {
	if f, err := strconv.ParseFloat(env(name, ""), 64); err == nil {
		return f
	}
	return def
}

func loadConfig() Config {
	return Config{
		Addr:          env("API_ADDR", ":"+env("PORT", "8000")),
		DatabaseURL:   env("DATABASE_URL", ""),
		DataDir:       env("DATA_DIR", "./data"),
		WebDir:        env("WEB_DIR", "../web"),
		OCRURL:        strings.TrimRight(env("OCR_URL", "http://127.0.0.1:8100"), "/"),
		InternalToken: env("INTERNAL_TOKEN", ""),

		AppPassword:        env("APP_PASSWORD", ""),
		AppPasswordSHA256:  strings.ToLower(env("APP_PASSWORD_SHA256", "")),
		GoogleClientID:     env("GOOGLE_CLIENT_ID", ""),
		GoogleClientSecret: env("GOOGLE_CLIENT_SECRET", ""),
		AllowedEmails:      env("ALLOWED_EMAILS", ""),
		AdminEmails:        strings.ToLower(env("ADMIN_EMAILS", "")),
		SessionSecret:      env("SESSION_SECRET", ""),
		SessionDays:        envFloat("SESSION_DAYS", 30),
		PublicURL:          strings.TrimRight(env("PUBLIC_URL", ""), "/"),
		WorkerToken:        env("WORKER_TOKEN", ""),
		WorkerTokenSHA256:  strings.ToLower(env("WORKER_TOKEN_SHA256", "")),
		ContactEmail:       env("CONTACT_EMAIL", ""),

		JobTTLHours:   envFloat("JOB_TTL_HOURS", 24),
		HistoryDays:   envFloat("HISTORY_DAYS", 90),
		MaxUploadMB:   envInt("MAX_UPLOAD_MB", 50),
		MaxActiveJobs: envInt("MAX_ACTIVE_JOBS", 3),
		MaxQueue:      envInt("MAX_QUEUE", 200),
		StaleSeconds:  envInt("JOB_STALE_SECONDS", 120),
		DBMaxConns:    envInt("DB_MAX_CONNS", 10),
	}
}
