package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

// Template is a saved output layout (no example data) plus the column mapping.
type Template struct {
	ID        string
	Name      string
	Filename  string
	Data      map[string]any
	File      []byte
	CreatedAt float64
	UpdatedAt float64
}

// Job is one uploaded statement. The row is the queue entry and the status the browser polls.
type Job struct {
	ID        string
	Owner     string
	Filename  string
	Template  string
	State     string // queued | running | done | error
	Stage     string
	Progress  float64
	Message   string
	Error     string
	Summary   json.RawMessage
	Needs     string // "scan": only a worker that can OCR may take it (handed off by a text-only worker)
	Report    string // what the owner wrote when reporting a wrong result ("" = not reported)
	CreatedAt float64
	UpdatedAt float64
}

// Store is everything the API keeps in the database.
type Store interface {
	Ping(ctx context.Context) error

	ListTemplates(ctx context.Context, owner string) ([]Template, error)
	GetTemplate(ctx context.Context, id, owner string, withFile bool) (*Template, error)
	CreateTemplate(ctx context.Context, owner string, t *Template) error
	UpdateTemplate(ctx context.Context, id, owner, name string, data map[string]any) (bool, error)
	DeleteTemplate(ctx context.Context, id, owner string) error

	CreateJob(ctx context.Context, j *Job, pdfPassword, bank string) error
	GetJob(ctx context.Context, id string) (*Job, error)
	// ListJobs: newest first; before > 0 pages back in time, query filters on the file name.
	ListJobs(ctx context.Context, owner string, limit int, before float64, query string) ([]Job, error)
	CountActive(ctx context.Context, owner string) (int, error)
	QueueStats(ctx context.Context) (queued, running int, err error)
	QueueAhead(ctx context.Context, createdAt float64) (int, error)
	SetSummary(ctx context.Context, id string, summary json.RawMessage) error
	DeleteJob(ctx context.Context, id string) error
	// DeleteExpiredJobs removes history older than historyCutoff (0 = keep) and unfinished or failed
	// jobs older than ttlCutoff; returns the ids so their files can be removed too.
	DeleteExpiredJobs(ctx context.Context, historyCutoff, ttlCutoff float64) ([]string, error)
	RequeueStale(ctx context.Context, staleBefore float64, maxAttempts int) (requeued, failed int64, err error)

	// remote workers (e.g. a stronger machine that OCRs scans) and waking them up
	WakeTargets(ctx context.Context) ([]WakeTarget, error)
	MarkWakeOK(ctx context.Context, id string) error
	RemoteWorkers(ctx context.Context) (registered, awake int, err error)
	OldestQueued(ctx context.Context) (float64, error)
	JobInfo(ctx context.Context, id string) (state, needs string, err error)

	// who uses the app (the Quản trị tab): sign-ins and the jobs still in the history
	SeenUser(ctx context.Context, email, name, picture string, signIn bool) error
	Users(ctx context.Context) ([]UserRow, error)
	JobsBrief(ctx context.Context) ([]JobBrief, error)

	// what went wrong lately (the Quản trị tab): failed jobs, badly read ones (the worker kept a masked
	// layout) and results their owner reported as wrong; newest first
	Problems(ctx context.Context, since float64) ([]ProblemRow, error)
	JobLayout(ctx context.Context, id string) ([]byte, error) // gzipped JSON, nil when there is none
	ReportJob(ctx context.Context, id, note string) error
}

// ProblemRow is a job the administrator should know about.
type ProblemRow struct {
	ID, Owner, Filename, State, Error, Report string
	Summary                                   json.RawMessage
	CreatedAt, ReportedAt                     float64
	HasLayout                                 bool
}

// UserRow is one Google account that signed in (kept while the app runs; deleted on request).
type UserRow struct {
	Email, Name, Picture string
	FirstSeen, LastSeen  float64
	Logins               int
}

// JobBrief is what the usage figures need from a job (no file names, no statement content).
type JobBrief struct {
	Owner, State string
	Summary      json.RawMessage
	CreatedAt    float64
}

type WakeTarget struct{ ID, URL string }

func nowSec() float64 { return float64(time.Now().UnixNano()) / 1e9 }

// ------------------------------------------------------------------ Postgres

type pgStore struct{ db *pgxpool.Pool }

const schema = `
CREATE TABLE IF NOT EXISTS output_templates (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, data TEXT NOT NULL, file BYTEA,
  filename TEXT, created_at DOUBLE PRECISION, updated_at DOUBLE PRECISION);
ALTER TABLE output_templates ADD COLUMN IF NOT EXISTS owner TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS output_templates_owner ON output_templates (owner);

CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  owner TEXT NOT NULL DEFAULT '',
  filename TEXT, template TEXT,
  state TEXT NOT NULL DEFAULT 'queued',
  stage TEXT, progress DOUBLE PRECISION NOT NULL DEFAULT 0, message TEXT, error TEXT,
  summary TEXT, bank TEXT, pdf_password TEXT,
  attempts INT NOT NULL DEFAULT 0, worker TEXT,
  created_at DOUBLE PRECISION NOT NULL, started_at DOUBLE PRECISION,
  updated_at DOUBLE PRECISION NOT NULL, finished_at DOUBLE PRECISION);
CREATE INDEX IF NOT EXISTS jobs_queue ON jobs (created_at) WHERE state = 'queued';
CREATE INDEX IF NOT EXISTS jobs_owner ON jobs (owner, created_at DESC);

-- the saved content of a finished statement (written by the OCR worker): what is needed to show it
-- again and rebuild its output after the files on disk are gone. No page images, no PDF.
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS needs TEXT;
-- the owner reported the result as wrong: their note, for the administrator
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS report TEXT;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS reported_at DOUBLE PRECISION;

-- workers outside this server (e.g. on a stronger machine) that take jobs from the queue. They cannot be
-- reached directly, so each one opens a tunnel and leaves a wake-up URL here.
CREATE TABLE IF NOT EXISTS workers (
  id TEXT PRIMARY KEY, scan BOOLEAN NOT NULL DEFAULT TRUE, wake_url TEXT, host TEXT,
  registered_at DOUBLE PRECISION, active_at DOUBLE PRECISION, wake_ok_at DOUBLE PRECISION);

-- masked layout of statements that were read badly (digits -> 9, words -> x): to fix the reader without
-- looking at anyone's statement. Written by the OCR worker.
CREATE TABLE IF NOT EXISTS job_layouts (
  job_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
  layout BYTEA NOT NULL, created_at DOUBLE PRECISION NOT NULL);

-- Google accounts that signed in: for the owner's Quản trị tab (who uses the app, since when)
CREATE TABLE IF NOT EXISTS users (
  email TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', picture TEXT NOT NULL DEFAULT '',
  first_seen DOUBLE PRECISION NOT NULL, last_seen DOUBLE PRECISION NOT NULL, logins INT NOT NULL DEFAULT 0);

CREATE TABLE IF NOT EXISTS job_results (
  job_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
  result BYTEA NOT NULL, template TEXT NOT NULL, template_file BYTEA,
  updated_at DOUBLE PRECISION NOT NULL);
`

func newPGStore(ctx context.Context, cfg Config) (*pgStore, error) {
	if cfg.DatabaseURL == "" {
		return nil, errors.New("DATABASE_URL is required (Postgres holds the templates and the job queue)")
	}
	pc, err := pgxpool.ParseConfig(cfg.DatabaseURL)
	if err != nil {
		return nil, fmt.Errorf("DATABASE_URL: %w", err)
	}
	pc.MaxConns = int32(cfg.DBMaxConns)
	pc.MaxConnIdleTime = 2 * time.Minute // idle: no open connection, so the database can scale to zero
	// no server-side prepared statements: works behind Supabase's transaction pooler too
	pc.ConnConfig.DefaultQueryExecMode = pgx.QueryExecModeExec
	db, err := pgxpool.NewWithConfig(ctx, pc)
	if err != nil {
		return nil, err
	}
	var last error
	for i := 0; i < 30; i++ { // the database may still be starting
		if _, last = db.Exec(ctx, schema); last == nil {
			return &pgStore{db}, nil
		}
		time.Sleep(2 * time.Second)
	}
	db.Close()
	return nil, fmt.Errorf("database not ready: %w", last)
}

func (s *pgStore) Ping(ctx context.Context) error { return s.db.Ping(ctx) }

func decodeData(raw string) map[string]any {
	m := map[string]any{}
	_ = json.Unmarshal([]byte(raw), &m)
	return m
}

func (s *pgStore) ListTemplates(ctx context.Context, owner string) ([]Template, error) {
	rows, err := s.db.Query(ctx, `SELECT id, name, data, COALESCE(filename,''), COALESCE(created_at,0), COALESCE(updated_at,0)
		FROM output_templates WHERE owner=$1 ORDER BY updated_at DESC`, owner)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []Template{}
	for rows.Next() {
		var t Template
		var data string
		if err := rows.Scan(&t.ID, &t.Name, &data, &t.Filename, &t.CreatedAt, &t.UpdatedAt); err != nil {
			return nil, err
		}
		t.Data = decodeData(data)
		out = append(out, t)
	}
	return out, rows.Err()
}

func (s *pgStore) GetTemplate(ctx context.Context, id, owner string, withFile bool) (*Template, error) {
	var t Template
	var data string
	fileCol := "NULL::bytea"
	if withFile {
		fileCol = "file"
	}
	err := s.db.QueryRow(ctx, `SELECT id, name, data, COALESCE(filename,''), `+fileCol+`
		FROM output_templates WHERE id=$1 AND owner=$2`, id, owner).Scan(&t.ID, &t.Name, &data, &t.Filename, &t.File)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	t.Data = decodeData(data)
	return &t, nil
}

func (s *pgStore) CreateTemplate(ctx context.Context, owner string, t *Template) error {
	data, _ := json.Marshal(t.Data)
	now := nowSec()
	_, err := s.db.Exec(ctx, `INSERT INTO output_templates (id, name, data, file, filename, created_at, updated_at, owner)
		VALUES ($1,$2,$3,$4,$5,$6,$6,$7)`, t.ID, t.Name, string(data), t.File, t.Filename, now, owner)
	return err
}

func (s *pgStore) UpdateTemplate(ctx context.Context, id, owner, name string, data map[string]any) (bool, error) {
	cur, err := s.GetTemplate(ctx, id, owner, false)
	if err != nil || cur == nil {
		return false, err
	}
	for k, v := range data {
		cur.Data[k] = v
	}
	if name == "" {
		name = cur.Name
	}
	raw, _ := json.Marshal(cur.Data)
	_, err = s.db.Exec(ctx, `UPDATE output_templates SET name=$1, data=$2, updated_at=$3 WHERE id=$4 AND owner=$5`,
		name, string(raw), nowSec(), id, owner)
	return err == nil, err
}

func (s *pgStore) DeleteTemplate(ctx context.Context, id, owner string) error {
	_, err := s.db.Exec(ctx, `DELETE FROM output_templates WHERE id=$1 AND owner=$2`, id, owner)
	return err
}

func (s *pgStore) CreateJob(ctx context.Context, j *Job, pdfPassword, bank string) error {
	var pw, bk *string
	if pdfPassword != "" {
		pw = &pdfPassword
	}
	if bank != "" {
		bk = &bank
	}
	_, err := s.db.Exec(ctx, `INSERT INTO jobs (id, owner, filename, template, state, progress, pdf_password, bank, created_at, updated_at)
		VALUES ($1,$2,$3,$4,'queued',0,$5,$6,$7,$7)`, j.ID, j.Owner, j.Filename, j.Template, pw, bk, j.CreatedAt)
	return err
}

const jobCols = `id, owner, COALESCE(filename,''), COALESCE(template,''), state, COALESCE(stage,''), progress,
	COALESCE(message,''), COALESCE(error,''), COALESCE(summary,''), COALESCE(needs,''), COALESCE(report,''), created_at, updated_at`

func scanJob(row pgx.Row) (*Job, error) {
	var j Job
	var summary string
	err := row.Scan(&j.ID, &j.Owner, &j.Filename, &j.Template, &j.State, &j.Stage, &j.Progress, &j.Message, &j.Error,
		&summary, &j.Needs, &j.Report, &j.CreatedAt, &j.UpdatedAt)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	if summary != "" {
		j.Summary = json.RawMessage(summary)
	}
	return &j, nil
}

func (s *pgStore) GetJob(ctx context.Context, id string) (*Job, error) {
	return scanJob(s.db.QueryRow(ctx, `SELECT `+jobCols+` FROM jobs WHERE id=$1`, id))
}

func (s *pgStore) ListJobs(ctx context.Context, owner string, limit int, before float64, query string) ([]Job, error) {
	like := "%" + strings.NewReplacer(`\`, `\\`, `%`, `\%`, `_`, `\_`).Replace(query) + "%"
	rows, err := s.db.Query(ctx, `SELECT `+jobCols+` FROM jobs
		WHERE owner=$1 AND ($3 = 0 OR created_at < $3) AND ($4 = '%%' OR filename ILIKE $4)
		ORDER BY created_at DESC LIMIT $2`, owner, limit, before, like)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []Job{}
	for rows.Next() {
		j, err := scanJob(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, *j)
	}
	return out, rows.Err()
}

func (s *pgStore) CountActive(ctx context.Context, owner string) (n int, err error) {
	err = s.db.QueryRow(ctx, `SELECT count(*) FROM jobs WHERE owner=$1 AND state IN ('queued','running')`, owner).Scan(&n)
	return
}

func (s *pgStore) QueueStats(ctx context.Context) (queued, running int, err error) {
	err = s.db.QueryRow(ctx, `SELECT count(*) FILTER (WHERE state='queued'), count(*) FILTER (WHERE state='running') FROM jobs
		WHERE state IN ('queued','running')`).Scan(&queued, &running)
	return
}

func (s *pgStore) QueueAhead(ctx context.Context, createdAt float64) (n int, err error) {
	err = s.db.QueryRow(ctx, `SELECT count(*) FROM jobs WHERE state='queued' AND created_at < $1`, createdAt).Scan(&n)
	return
}

func (s *pgStore) SetSummary(ctx context.Context, id string, summary json.RawMessage) error {
	_, err := s.db.Exec(ctx, `UPDATE jobs SET summary=$1, updated_at=$2 WHERE id=$3`, string(summary), nowSec(), id)
	return err
}

func (s *pgStore) DeleteJob(ctx context.Context, id string) error {
	_, err := s.db.Exec(ctx, `DELETE FROM jobs WHERE id=$1`, id)
	return err
}

func (s *pgStore) DeleteExpiredJobs(ctx context.Context, historyCutoff, ttlCutoff float64) ([]string, error) {
	rows, err := s.db.Query(ctx, `DELETE FROM jobs WHERE state <> 'running'
		AND (created_at < $1 OR (state <> 'done' AND created_at < $2)) RETURNING id`, historyCutoff, ttlCutoff)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var ids []string
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			return nil, err
		}
		ids = append(ids, id)
	}
	return ids, rows.Err()
}

// RequeueStale puts jobs whose worker stopped reporting back in the queue (the worker died or was
// restarted); after maxAttempts they fail for good.
func (s *pgStore) RequeueStale(ctx context.Context, staleBefore float64, maxAttempts int) (int64, int64, error) {
	now := nowSec()
	failed, err := s.db.Exec(ctx, `UPDATE jobs SET state='error', pdf_password=NULL, updated_at=$1, finished_at=$1,
		error='Xử lý bị gián đoạn nhiều lần. Hãy tải tệp lên lại.'
		WHERE state='running' AND updated_at < $2 AND attempts >= $3`, now, staleBefore, maxAttempts)
	if err != nil {
		return 0, 0, err
	}
	re, err := s.db.Exec(ctx, `UPDATE jobs SET state='queued', worker=NULL, stage='requeued', progress=0,
		message='Đang chờ xử lý lại', updated_at=$1
		WHERE state='running' AND updated_at < $2 AND attempts < $3`, now, staleBefore, maxAttempts)
	if err != nil {
		return 0, failed.RowsAffected(), err
	}
	return re.RowsAffected(), failed.RowsAffected(), nil
}

const remoteFresh = 7 * 86400 // a worker that registered within a week counts as installed

func (s *pgStore) WakeTargets(ctx context.Context) ([]WakeTarget, error) {
	rows, err := s.db.Query(ctx, `SELECT id, wake_url FROM workers WHERE wake_url IS NOT NULL AND registered_at > $1`, nowSec()-remoteFresh)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []WakeTarget
	for rows.Next() {
		var t WakeTarget
		if err := rows.Scan(&t.ID, &t.URL); err != nil {
			return nil, err
		}
		out = append(out, t)
	}
	return out, rows.Err()
}

func (s *pgStore) MarkWakeOK(ctx context.Context, id string) error {
	_, err := s.db.Exec(ctx, `UPDATE workers SET wake_ok_at=$1 WHERE id=$2`, nowSec(), id)
	return err
}

func (s *pgStore) RemoteWorkers(ctx context.Context) (registered, awake int, err error) {
	err = s.db.QueryRow(ctx, `SELECT count(*) FILTER (WHERE wake_url IS NOT NULL AND registered_at > $1),
		count(*) FILTER (WHERE wake_ok_at > $2) FROM workers`, nowSec()-remoteFresh, nowSec()-600).Scan(&registered, &awake)
	return
}

func (s *pgStore) OldestQueued(ctx context.Context) (t float64, err error) {
	err = s.db.QueryRow(ctx, `SELECT COALESCE(min(created_at), 0) FROM jobs WHERE state='queued'`).Scan(&t)
	return
}

func (s *pgStore) JobInfo(ctx context.Context, id string) (state, needs string, err error) {
	err = s.db.QueryRow(ctx, `SELECT state, COALESCE(needs,'') FROM jobs WHERE id=$1`, id).Scan(&state, &needs)
	if errors.Is(err, pgx.ErrNoRows) {
		return "", "", nil
	}
	return
}

func (s *pgStore) SeenUser(ctx context.Context, email, name, picture string, signIn bool) error {
	n := 0
	if signIn {
		n = 1
	}
	_, err := s.db.Exec(ctx, `INSERT INTO users (email, name, picture, first_seen, last_seen, logins) VALUES ($1,$2,$3,$4,$4,$5)
		ON CONFLICT (email) DO UPDATE SET name = EXCLUDED.name, picture = EXCLUDED.picture, last_seen = EXCLUDED.last_seen,
		logins = users.logins + EXCLUDED.logins`, email, name, picture, nowSec(), n)
	return err
}

func (s *pgStore) Users(ctx context.Context) ([]UserRow, error) {
	rows, err := s.db.Query(ctx, `SELECT email, name, picture, first_seen, last_seen, logins FROM users ORDER BY last_seen DESC`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []UserRow{}
	for rows.Next() {
		var u UserRow
		if err := rows.Scan(&u.Email, &u.Name, &u.Picture, &u.FirstSeen, &u.LastSeen, &u.Logins); err != nil {
			return nil, err
		}
		out = append(out, u)
	}
	return out, rows.Err()
}

func (s *pgStore) JobsBrief(ctx context.Context) ([]JobBrief, error) {
	rows, err := s.db.Query(ctx, `SELECT owner, state, COALESCE(summary,''), created_at FROM jobs`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []JobBrief{}
	for rows.Next() {
		var j JobBrief
		var sum string
		if err := rows.Scan(&j.Owner, &j.State, &sum, &j.CreatedAt); err != nil {
			return nil, err
		}
		if sum != "" {
			j.Summary = json.RawMessage(sum)
		}
		out = append(out, j)
	}
	return out, rows.Err()
}

func (s *pgStore) Problems(ctx context.Context, since float64) ([]ProblemRow, error) {
	rows, err := s.db.Query(ctx, `SELECT j.id, j.owner, COALESCE(j.filename,''), j.state, COALESCE(j.error,''),
			COALESCE(j.report,''), COALESCE(j.summary,''), j.created_at, COALESCE(j.reported_at,0), l.job_id IS NOT NULL
		FROM jobs j LEFT JOIN job_layouts l ON l.job_id = j.id
		WHERE j.created_at > $1 AND (j.state = 'error' OR l.job_id IS NOT NULL OR j.report IS NOT NULL)
		ORDER BY GREATEST(j.created_at, COALESCE(j.reported_at,0)) DESC LIMIT 300`, since)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []ProblemRow{}
	for rows.Next() {
		var p ProblemRow
		var sum string
		if err := rows.Scan(&p.ID, &p.Owner, &p.Filename, &p.State, &p.Error, &p.Report, &sum, &p.CreatedAt, &p.ReportedAt, &p.HasLayout); err != nil {
			return nil, err
		}
		if sum != "" {
			p.Summary = json.RawMessage(sum)
		}
		out = append(out, p)
	}
	return out, rows.Err()
}

func (s *pgStore) JobLayout(ctx context.Context, id string) ([]byte, error) {
	var b []byte
	err := s.db.QueryRow(ctx, `SELECT layout FROM job_layouts WHERE job_id=$1`, id).Scan(&b)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	return b, err
}

func (s *pgStore) ReportJob(ctx context.Context, id, note string) error {
	_, err := s.db.Exec(ctx, `UPDATE jobs SET report=$2, reported_at=$3 WHERE id=$1`, id, note, nowSec())
	return err
}
