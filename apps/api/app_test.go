package main

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"mime/multipart"
	"net/http"
	"net/http/cookiejar"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
	"unicode/utf8"
)

// ------------------------------------------------------------------ in-memory Store

type memStore struct {
	mu          sync.Mutex
	templates   map[string]*Template
	owners      map[string]string
	jobs        map[string]*Job
	wakeTargets []WakeTarget
	wokeOK      []string
	users       map[string]*UserRow
	layouts     map[string][]byte
	reportedAt  map[string]float64
}

func newMemStore() *memStore {
	return &memStore{templates: map[string]*Template{}, owners: map[string]string{}, jobs: map[string]*Job{}, users: map[string]*UserRow{},
		layouts: map[string][]byte{}, reportedAt: map[string]float64{}}
}

func (s *memStore) Ping(context.Context) error { return nil }

func (s *memStore) ListTemplates(_ context.Context, owner string) ([]Template, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := []Template{}
	for id, t := range s.templates {
		if s.owners[id] == owner {
			out = append(out, *t)
		}
	}
	sort.Slice(out, func(i, j int) bool { return out[i].UpdatedAt > out[j].UpdatedAt })
	return out, nil
}

func (s *memStore) GetTemplate(_ context.Context, id, owner string, _ bool) (*Template, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	t, ok := s.templates[id]
	if !ok || s.owners[id] != owner {
		return nil, nil
	}
	c := *t
	c.Data = map[string]any{}
	for k, v := range t.Data {
		c.Data[k] = v
	}
	return &c, nil
}

func (s *memStore) CreateTemplate(_ context.Context, owner string, t *Template) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	t.CreatedAt, t.UpdatedAt = nowSec(), nowSec()
	s.templates[t.ID], s.owners[t.ID] = t, owner
	return nil
}

func (s *memStore) UpdateTemplate(_ context.Context, id, owner, name string, data map[string]any) (bool, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	t, ok := s.templates[id]
	if !ok || s.owners[id] != owner {
		return false, nil
	}
	for k, v := range data {
		t.Data[k] = v
	}
	if name != "" {
		t.Name = name
	}
	return true, nil
}

func (s *memStore) DeleteTemplate(_ context.Context, id, owner string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.owners[id] == owner {
		delete(s.templates, id)
	}
	return nil
}

func (s *memStore) CreateJob(_ context.Context, j *Job, _, _ string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	c := *j
	c.State, c.UpdatedAt = "queued", j.CreatedAt
	s.jobs[j.ID] = &c
	return nil
}

func (s *memStore) GetJob(_ context.Context, id string) (*Job, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if j, ok := s.jobs[id]; ok {
		c := *j
		return &c, nil
	}
	return nil, nil
}

func (s *memStore) ListJobs(_ context.Context, owner string, limit int, before float64, query string) ([]Job, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := []Job{}
	for _, j := range s.jobs {
		if j.Owner == owner && (before == 0 || j.CreatedAt < before) &&
			strings.Contains(strings.ToLower(j.Filename), strings.ToLower(query)) {
			out = append(out, *j)
		}
	}
	sort.Slice(out, func(i, k int) bool { return out[i].CreatedAt > out[k].CreatedAt })
	if len(out) > limit {
		out = out[:limit]
	}
	return out, nil
}

func (s *memStore) CountActive(_ context.Context, owner string) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	n := 0
	for _, j := range s.jobs {
		if j.Owner == owner && (j.State == "queued" || j.State == "running") {
			n++
		}
	}
	return n, nil
}

func (s *memStore) QueueStats(context.Context) (int, int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	q, r := 0, 0
	for _, j := range s.jobs {
		switch j.State {
		case "queued":
			q++
		case "running":
			r++
		}
	}
	return q, r, nil
}

func (s *memStore) QueueAhead(_ context.Context, createdAt float64) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	n := 0
	for _, j := range s.jobs {
		if j.State == "queued" && j.CreatedAt < createdAt {
			n++
		}
	}
	return n, nil
}

func (s *memStore) SetSummary(_ context.Context, id string, summary json.RawMessage) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if j, ok := s.jobs[id]; ok {
		j.Summary = summary
	}
	return nil
}

func (s *memStore) DeleteJob(_ context.Context, id string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	delete(s.jobs, id)
	return nil
}

func (s *memStore) DeleteExpiredJobs(_ context.Context, historyCutoff, ttlCutoff float64) ([]string, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	var ids []string
	for id, j := range s.jobs {
		if j.State != "running" && (j.CreatedAt < historyCutoff || (j.State != "done" && j.CreatedAt < ttlCutoff)) {
			ids = append(ids, id)
			delete(s.jobs, id)
		}
	}
	return ids, nil
}

func (s *memStore) RequeueStale(context.Context, float64, int) (int64, int64, error) {
	return 0, 0, nil
}

func (s *memStore) WakeTargets(context.Context) ([]WakeTarget, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return append([]WakeTarget(nil), s.wakeTargets...), nil
}

func (s *memStore) MarkWakeOK(_ context.Context, id string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.wokeOK = append(s.wokeOK, id)
	return nil
}

func (s *memStore) RemoteWorkers(context.Context) (int, int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return len(s.wakeTargets), len(s.wokeOK), nil
}

func (s *memStore) OldestQueued(context.Context) (float64, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	t := 0.0
	for _, j := range s.jobs {
		if j.State == "queued" && (t == 0 || j.CreatedAt < t) {
			t = j.CreatedAt
		}
	}
	return t, nil
}

func (s *memStore) SeenUser(_ context.Context, email, name, picture string, signIn bool) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	u, ok := s.users[email]
	if !ok {
		u = &UserRow{Email: email, FirstSeen: nowSec()}
		s.users[email] = u
	}
	u.Name, u.Picture, u.LastSeen = name, picture, nowSec()
	if signIn {
		u.Logins++
	}
	return nil
}

func (s *memStore) Users(context.Context) ([]UserRow, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := []UserRow{}
	for _, u := range s.users {
		out = append(out, *u)
	}
	return out, nil
}

func (s *memStore) JobsBrief(context.Context) ([]JobBrief, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := []JobBrief{}
	for _, j := range s.jobs {
		out = append(out, JobBrief{Owner: j.Owner, State: j.State, Summary: j.Summary, CreatedAt: j.CreatedAt})
	}
	return out, nil
}

func (s *memStore) Problems(_ context.Context, since float64) ([]ProblemRow, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := []ProblemRow{}
	for _, j := range s.jobs {
		_, lay := s.layouts[j.ID]
		if j.CreatedAt > since && (j.State == "error" || lay || j.Report != "") {
			out = append(out, ProblemRow{ID: j.ID, Owner: j.Owner, Filename: j.Filename, State: j.State, Error: j.Error, Report: j.Report,
				Summary: j.Summary, CreatedAt: j.CreatedAt, ReportedAt: s.reportedAt[j.ID], HasLayout: lay})
		}
	}
	sort.Slice(out, func(a, b int) bool { return out[a].CreatedAt > out[b].CreatedAt })
	return out, nil
}

func (s *memStore) JobLayout(_ context.Context, id string) ([]byte, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.layouts[id], nil
}

func (s *memStore) ReportJob(_ context.Context, id, note string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if j := s.jobs[id]; j != nil {
		j.Report = note
		s.reportedAt[id] = nowSec()
	}
	return nil
}

func (s *memStore) JobInfo(_ context.Context, id string) (string, string, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if j, ok := s.jobs[id]; ok {
		return j.State, j.Needs, nil
	}
	return "", "", nil
}

func (s *memStore) finish(id string) { // what a worker does
	s.mu.Lock()
	defer s.mu.Unlock()
	s.jobs[id].State = "done"
}

// ------------------------------------------------------------------ test rig

const clientID = "test-client.apps.googleusercontent.com"

type rig struct {
	t     *testing.T
	app   *App
	store *memStore
	srv   *httptest.Server
	saved map[string]bool // job ids whose result is in the (fake) history
}

// fakeOCR stands in for the Python service. Its restore writes a job's files back, like the real one.
func fakeOCR(t *testing.T, wantToken string, jobsDir *string, saved map[string]bool) *httptest.Server {
	mux := http.NewServeMux()
	guard := func(h http.HandlerFunc) http.HandlerFunc {
		return func(w http.ResponseWriter, r *http.Request) {
			if r.Header.Get("X-Internal-Token") != wantToken {
				http.Error(w, `{"detail":"Forbidden"}`, http.StatusForbidden)
				return
			}
			h(w, r)
		}
	}
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, r *http.Request) { fmt.Fprint(w, `{"ok":true}`) })
	mux.HandleFunc("GET /internal/meta", guard(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, `{"sources":{"date":"Ngày","amount":"Số tiền","description":"Diễn giải","value_date":"Ngày hiệu lực"},
			"allow_scan":false,"default_template":{"id":"default","name":"Mặc định","format":"xlsx","mapping":{"A":"date"}},
			"builtin_templates":[{"id":"statement","name":"Như sao kê","format":"xlsx","kind":"statement","mapping":{},"description":"cột như sao kê"},
				{"id":"default","name":"Mặc định","format":"xlsx","mapping":{"A":"date"}}]}`)
	}))
	mux.HandleFunc("POST /internal/templates/prepare", guard(func(w http.ResponseWriter, r *http.Request) {
		if err := r.ParseMultipartForm(1 << 20); err != nil {
			http.Error(w, `{"detail":"bad form"}`, http.StatusBadRequest)
			return
		}
		var mapping map[string]string
		_ = json.Unmarshal([]byte(r.FormValue("mapping")), &mapping)
		if len(mapping) == 0 {
			w.WriteHeader(http.StatusBadRequest)
			fmt.Fprint(w, `{"detail":"Chưa chọn cột nào để điền."}`)
			return
		}
		out, _ := json.Marshal(map[string]any{"name": r.FormValue("name"), "filename": "mau.xlsx",
			"template": map[string]any{"format": "xlsx", "sheet": "S", "mapping": mapping},
			"file_b64": base64.StdEncoding.EncodeToString([]byte("workbook-bytes"))})
		_, _ = w.Write(out)
	}))
	mux.HandleFunc("POST /internal/jobs/{id}/restore", guard(func(w http.ResponseWriter, r *http.Request) {
		id := r.PathValue("id")
		if !saved[id] {
			http.Error(w, `{"detail":"Kết quả của tệp này không còn được lưu."}`, http.StatusNotFound)
			return
		}
		dir := filepath.Join(*jobsDir, id)
		_ = os.MkdirAll(dir, 0o755)
		for name, content := range map[string]string{"result.json": `{"transactions":["restored"]}`, "preview.json": `{"rows":[]}`,
			"template.json": `{"name":"Mặc định","format":"xlsx"}`, "output.xlsx": "XLSX"} {
			_ = os.WriteFile(filepath.Join(dir, name), []byte(content), 0o644)
		}
		fmt.Fprint(w, `{"restored":true}`)
	}))
	mux.HandleFunc("POST /internal/jobs/{id}/corrections", guard(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, `{"transactions":3,"review_cells":0,"checks":[]}`)
	}))
	srv := httptest.NewServer(mux)
	t.Cleanup(srv.Close)
	return srv
}

func newRig(t *testing.T, mod func(*Config)) *rig {
	t.Helper()
	dir := t.TempDir()
	web := filepath.Join(dir, "web")
	_ = os.MkdirAll(filepath.Join(web, "static"), 0o755)
	_ = os.WriteFile(filepath.Join(web, "landing.html"), []byte("<title>Sao kê PDF</title>Đăng nhập với Google · __TTL_HOURS__ giờ"), 0o644)
	_ = os.WriteFile(filepath.Join(web, "app.html"), []byte("<title>Sao kê PDF → Excel</title>"), 0o644)
	_ = os.WriteFile(filepath.Join(web, "privacy.html"), []byte("giữ __TTL_HOURS__ giờ, phiên __SESSION_DAYS__ ngày, liên hệ __CONTACT__"), 0o644)
	_ = os.WriteFile(filepath.Join(web, "terms.html"), []byte("điều khoản"), 0o644)
	_ = os.WriteFile(filepath.Join(web, "static", "app.js"), []byte("loadTemplates()"), 0o644)
	jobsDir, saved := filepath.Join(dir, "data", "jobs"), map[string]bool{}
	ocr := fakeOCR(t, "tok", &jobsDir, saved)
	cfg := Config{DataDir: filepath.Join(dir, "data"), WebDir: web, OCRURL: ocr.URL, InternalToken: "tok", SessionSecret: "test-key",
		SessionDays: 30, JobTTLHours: 24, HistoryDays: 90, MaxUploadMB: 1, MaxActiveJobs: 2, MaxQueue: 100}
	if mod != nil {
		mod(&cfg)
	}
	store := newMemStore()
	app := newApp(cfg, store, newOCR(cfg))
	srv := httptest.NewServer(app.handler())
	t.Cleanup(srv.Close)
	return &rig{t: t, app: app, store: store, srv: srv, saved: saved}
}

func withGoogle(c *Config) { c.GoogleClientID, c.GoogleClientSecret = clientID, "shh" }

// client is a browser: keeps cookies, does not follow redirects.
func (g *rig) client() *http.Client {
	jar, _ := cookiejar.New(nil)
	return &http.Client{Jar: jar, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
}

func (g *rig) do(c *http.Client, method, path string, body io.Reader, hdr ...string) (*http.Response, string) {
	g.t.Helper()
	req, _ := http.NewRequest(method, g.srv.URL+path, body)
	for i := 0; i+1 < len(hdr); i += 2 {
		req.Header.Set(hdr[i], hdr[i+1])
	}
	resp, err := c.Do(req)
	if err != nil {
		g.t.Fatal(err)
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(resp.Body)
	return resp, string(raw)
}

func idToken(nonce, email string, over map[string]any) string {
	claims := map[string]any{"iss": "https://accounts.google.com", "aud": clientID, "exp": time.Now().Add(10 * time.Minute).Unix(),
		"nonce": nonce, "email": email, "email_verified": true, "name": "An Nguyễn", "picture": "https://lh3.googleusercontent.com/a/x"}
	for k, v := range over {
		claims[k] = v
	}
	raw, _ := json.Marshal(claims)
	return "h." + base64.RawURLEncoding.EncodeToString(raw) + ".s"
}

// signIn walks the whole flow with a fake Google token endpoint; returns the callback's Location.
func (g *rig) signIn(c *http.Client, email string, over map[string]any) string {
	g.t.Helper()
	resp, _ := g.do(c, "GET", "/auth/google/login", nil)
	if resp.StatusCode != http.StatusSeeOther {
		g.t.Fatalf("login: HTTP %d", resp.StatusCode)
	}
	u, _ := url.Parse(resp.Header.Get("Location"))
	q := u.Query()
	g.app.exchange = func(_ context.Context, code, redirectURI string) (map[string]any, error) {
		return map[string]any{"id_token": idToken(q.Get("nonce"), email, over)}, nil
	}
	resp, _ = g.do(c, "GET", "/auth/google/callback?code=abc&state="+url.QueryEscape(q.Get("state")), nil)
	return resp.Header.Get("Location")
}

func upload(fields map[string]string, filename string, content []byte) (io.Reader, string) {
	var buf bytes.Buffer
	mw := multipart.NewWriter(&buf)
	for k, v := range fields {
		_ = mw.WriteField(k, v)
	}
	if filename != "" {
		fw, _ := mw.CreateFormFile("file", filename)
		_, _ = fw.Write(content)
	}
	_ = mw.Close()
	return &buf, mw.FormDataContentType()
}

func decode(t *testing.T, body string) map[string]any {
	t.Helper()
	var m map[string]any
	if err := json.Unmarshal([]byte(body), &m); err != nil {
		t.Fatalf("not JSON: %q", body)
	}
	return m
}

func want(t *testing.T, cond bool, format string, args ...any) {
	t.Helper()
	if !cond {
		t.Errorf(format, args...)
	}
}

// ------------------------------------------------------------------ tests

func TestLocalInstallWithoutSignIn(t *testing.T) {
	g := newRig(t, nil)
	c := g.client()
	resp, body := g.do(c, "GET", "/", nil)
	want(t, resp.StatusCode == 200 && strings.Contains(body, "24 giờ") && !strings.Contains(body, "__TTL_HOURS__"), "landing: %d %q", resp.StatusCode, body)
	resp, _ = g.do(c, "GET", "/app", nil)
	want(t, resp.StatusCode == 200, "app open without sign-in configured: %d", resp.StatusCode)
	resp, body = g.do(c, "GET", "/api/templates", nil)
	want(t, resp.StatusCode == 200 && strings.Contains(body, `"builtin":true`), "templates: %d %s", resp.StatusCode, body)
	resp, _ = g.do(c, "GET", "/static/", nil)
	want(t, resp.StatusCode == 404, "directory listing must be off: %d", resp.StatusCode)
	_, body = g.do(c, "GET", "/privacy", nil)
	want(t, strings.Contains(body, "giữ 24 giờ, phiên 30 ngày, liên hệ quản trị viên"), "privacy page settings: %q", body)
	_, body = g.do(c, "GET", "/auth/status", nil)
	want(t, strings.Contains(body, `"scan":false`), "status tells the landing page that scans are off: %s", body)
}

func TestAdminPassword(t *testing.T) {
	g := newRig(t, func(c *Config) { c.AppPassword = "s3cret" })
	c := g.client()
	basic := func(pw string) string { return "Basic " + base64.StdEncoding.EncodeToString([]byte("admin:"+pw)) }
	for _, p := range []string{"/", "/health", "/privacy", "/terms", "/static/app.js", "/auth/status"} {
		resp, _ := g.do(c, "GET", p, nil)
		want(t, resp.StatusCode == 200, "%s should be public: %d", p, resp.StatusCode)
	}
	resp, _ := g.do(c, "GET", "/app", nil)
	want(t, resp.StatusCode == 401 && strings.Contains(resp.Header.Get("WWW-Authenticate"), "Basic"), "/app: %d", resp.StatusCode)
	resp, _ = g.do(c, "GET", "/api/templates", nil)
	want(t, resp.StatusCode == 401, "api without password: %d", resp.StatusCode)
	resp, _ = g.do(c, "GET", "/api/templates", nil, "Authorization", basic("wrong"))
	want(t, resp.StatusCode == 401, "api with a wrong password: %d", resp.StatusCode)
	resp, _ = g.do(c, "GET", "/api/templates", nil, "Authorization", basic("s3cret"))
	want(t, resp.StatusCode == 200, "api with the password: %d", resp.StatusCode)
	resp, _ = g.do(c, "GET", "/app", nil, "Authorization", basic("s3cret"))
	want(t, resp.StatusCode == 200, "/app with the password: %d", resp.StatusCode)
}

func TestAdminPasswordHashOnly(t *testing.T) {
	sum := sha256.Sum256([]byte("long-random-pass"))
	g := newRig(t, func(c *Config) { c.AppPasswordSHA256 = hex.EncodeToString(sum[:]) })
	basic := func(pw string) string { return "Basic " + base64.StdEncoding.EncodeToString([]byte("admin:"+pw)) }
	resp, _ := g.do(g.client(), "GET", "/api/templates", nil)
	want(t, resp.StatusCode == 401, "no password: %d", resp.StatusCode)
	for _, pw := range []string{"wrong", "", hex.EncodeToString(sum[:])} {
		resp, _ = g.do(g.client(), "GET", "/api/templates", nil, "Authorization", basic(pw))
		want(t, resp.StatusCode == 401, "password %q must be refused: %d", pw, resp.StatusCode)
	}
	resp, _ = g.do(g.client(), "GET", "/api/templates", nil, "Authorization", basic("long-random-pass"))
	want(t, resp.StatusCode == 200, "right password: %d", resp.StatusCode)
	_, body := g.do(g.client(), "GET", "/auth/status", nil)
	want(t, strings.Contains(body, `"password":true`) && strings.Contains(body, `"required":true`), "status: %s", body)
}

func TestGoogleSignInSessionAndLogout(t *testing.T) {
	g := newRig(t, withGoogle)
	c := g.client()
	resp, _ := g.do(c, "GET", "/app", nil)
	want(t, resp.StatusCode == 303 && resp.Header.Get("Location") == "./?auth=signin", "/app: %d %s", resp.StatusCode, resp.Header.Get("Location"))
	resp, _ = g.do(c, "GET", "/api/templates", nil)
	want(t, resp.StatusCode == 401 && resp.Header.Get("WWW-Authenticate") == "", "no Basic prompt over the Google button")

	resp, _ = g.do(c, "GET", "/auth/google/login", nil)
	u, _ := url.Parse(resp.Header.Get("Location"))
	q := u.Query()
	want(t, u.Host == "accounts.google.com" && q.Get("client_id") == clientID && q.Get("scope") == "openid email profile", "authorize URL: %s", u)
	want(t, q.Get("redirect_uri") == g.srv.URL+"/auth/google/callback", "redirect_uri: %s", q.Get("redirect_uri"))
	ck := strings.ToLower(resp.Header.Get("Set-Cookie"))
	want(t, strings.Contains(ck, "httponly") && strings.Contains(ck, "samesite=lax"), "state cookie flags: %s", ck)

	want(t, g.signIn(c, "An@Example.com", nil) == "../../app", "callback should land on the app")
	resp, _ = g.do(c, "GET", "/app", nil)
	want(t, resp.StatusCode == 200, "/app after sign-in: %d", resp.StatusCode)
	_, body := g.do(c, "GET", "/auth/status", nil)
	user, _ := decode(t, body)["user"].(map[string]any)
	want(t, user["email"] == "an@example.com" && user["name"] == "An Nguyễn" && user["via"] == "google", "status: %s", body)

	resp, _ = g.do(c, "POST", "/auth/logout", nil)
	want(t, resp.StatusCode == 303, "logout: %d", resp.StatusCode)
	resp, _ = g.do(c, "GET", "/api/templates", nil)
	want(t, resp.StatusCode == 401, "after logout: %d", resp.StatusCode)
}

func TestForwardedHeadersAndPublicURL(t *testing.T) {
	g := newRig(t, withGoogle)
	resp, _ := g.do(g.client(), "GET", "/auth/google/login", nil, "X-Forwarded-Proto", "https", "X-Forwarded-Host", "saoke.example.com")
	u, _ := url.Parse(resp.Header.Get("Location"))
	want(t, u.Query().Get("redirect_uri") == "https://saoke.example.com/auth/google/callback", "behind a proxy: %s", u.Query().Get("redirect_uri"))
	want(t, strings.Contains(strings.ToLower(resp.Header.Get("Set-Cookie")), "secure"), "cookie must be Secure over https")

	g = newRig(t, func(c *Config) { withGoogle(c); c.PublicURL = "https://fixed.example.com" })
	resp, _ = g.do(g.client(), "GET", "/auth/google/login", nil)
	u, _ = url.Parse(resp.Header.Get("Location"))
	want(t, u.Query().Get("redirect_uri") == "https://fixed.example.com/auth/google/callback", "PUBLIC_URL: %s", u.Query().Get("redirect_uri"))
}

func TestCallbackRejectsBadStateAndBadTokens(t *testing.T) {
	g := newRig(t, withGoogle)
	c := g.client()
	g.do(c, "GET", "/auth/google/login", nil)
	resp, _ := g.do(c, "GET", "/auth/google/callback?code=abc&state=forged", nil)
	want(t, resp.Header.Get("Location") == "../../?auth=expired", "forged state: %s", resp.Header.Get("Location"))
	resp, _ = g.do(g.client(), "GET", "/auth/google/callback?code=abc&state=x", nil)
	want(t, resp.Header.Get("Location") == "../../?auth=expired", "no state cookie: %s", resp.Header.Get("Location"))
	resp, _ = g.do(g.client(), "GET", "/auth/google/callback?error=access_denied", nil)
	want(t, resp.Header.Get("Location") == "../../?auth=cancelled", "cancelled: %s", resp.Header.Get("Location"))

	for name, over := range map[string]map[string]any{
		"audience": {"aud": "someone-else"}, "issuer": {"iss": "https://evil.example"}, "expired": {"exp": time.Now().Add(-time.Minute).Unix()},
		"nonce": {"nonce": "other"}, "unverified": {"email_verified": false}} {
		c := g.client()
		want(t, g.signIn(c, "an@example.com", over) == "../../?auth=failed", "%s: token must be refused", name)
		resp, _ := g.do(c, "GET", "/api/templates", nil)
		want(t, resp.StatusCode == 401, "%s: no session expected", name)
	}
}

func TestForgedExpiredOrWrongKindOfSessionCookie(t *testing.T) {
	g := newRig(t, withGoogle)
	good := g.app.sign("session", map[string]any{"e": "an@example.com"}, time.Minute)
	for name, token := range map[string]string{
		"tampered":   good[:len(good)-2] + "xx",
		"expired":    g.app.sign("session", map[string]any{"e": "an@example.com"}, -time.Second),
		"wrong kind": g.app.sign("state", map[string]any{"e": "an@example.com"}, time.Minute),
		"garbage":    "abc"} {
		resp, _ := g.do(g.client(), "GET", "/api/templates", nil, "Cookie", sessionCookie+"="+token)
		want(t, resp.StatusCode == 401, "%s cookie accepted", name)
	}
	resp, _ := g.do(g.client(), "GET", "/api/templates", nil, "Cookie", sessionCookie+"="+good)
	want(t, resp.StatusCode == 200, "a valid cookie must work: %d", resp.StatusCode)
}

func TestSessionTokenFormatMatchesThePreviousPythonService(t *testing.T) {
	// people signed in before the Go backend replaced the Python one stay signed in
	g := newRig(t, withGoogle)
	body := base64.RawURLEncoding.EncodeToString([]byte(fmt.Sprintf(`{"e":"old@example.com","n":"Old","p":null,"k":"session","exp":%d}`, time.Now().Add(time.Hour).Unix())))
	resp, _ := g.do(g.client(), "GET", "/api/templates", nil, "Cookie", sessionCookie+"="+body+"."+g.app.mac(body))
	want(t, resp.StatusCode == 200, "old session refused: %d", resp.StatusCode)
}

func TestAllowedEmails(t *testing.T) {
	g := newRig(t, func(c *Config) { withGoogle(c); c.AllowedEmails = "boss@example.com, @congty.vn" })
	c := g.client()
	want(t, g.signIn(c, "stranger@example.com", nil) == "../../?auth=not_allowed", "stranger let in")
	for _, ok := range []string{"boss@example.com", "ketoan@congty.vn"} {
		c = g.client()
		g.signIn(c, ok, nil)
		resp, _ := g.do(c, "GET", "/api/templates", nil)
		want(t, resp.StatusCode == 200, "%s should be allowed: %d", ok, resp.StatusCode)
	}
	g.app.cfg.AllowedEmails = "boss@example.com" // removed from the list later: the session stops working
	resp, _ := g.do(c, "GET", "/api/templates", nil)
	want(t, resp.StatusCode == 401, "removed account still signed in")
	want(t, emailAllowed("", "anyone@gmail.com") && !emailAllowed("@a.vn", "x@b.vn") && emailAllowed(" A@B.vn ", "a@b.vn"), "emailAllowed rules")
}

func TestEachAccountOnlySeesItsOwnData(t *testing.T) {
	g := newRig(t, withGoogle)
	a, b := g.client(), g.client()
	g.signIn(a, "a@example.com", nil)
	g.signIn(b, "b@example.com", nil)

	body, ctype := upload(map[string]string{"name": "của A", "mapping": `{"D":"date","F":"amount"}`}, "mau.xlsx", []byte("x"))
	resp, out := g.do(a, "POST", "/api/templates", body, "Content-Type", ctype)
	if resp.StatusCode != 200 {
		t.Fatalf("create template: %d %s", resp.StatusCode, out)
	}
	tid := decode(t, out)["id"].(string)
	ids := func(c *http.Client) (ids []string) {
		_, out := g.do(c, "GET", "/api/templates", nil)
		for _, t := range decode(t, out)["templates"].([]any) {
			ids = append(ids, t.(map[string]any)["id"].(string))
		}
		return
	}
	want(t, strings.Join(ids(a), ",") == "statement,default,"+tid && strings.Join(ids(b), ",") == "statement,default", "lists: a=%v b=%v", ids(a), ids(b))
	resp, _ = g.do(b, "GET", "/api/templates/"+tid, nil)
	want(t, resp.StatusCode == 404, "B reads A's template: %d", resp.StatusCode)
	resp, _ = g.do(b, "PUT", "/api/templates/"+tid, strings.NewReader(`{"name":"x"}`))
	want(t, resp.StatusCode == 404, "B edits A's template: %d", resp.StatusCode)
	g.do(b, "DELETE", "/api/templates/"+tid, nil)
	resp, _ = g.do(a, "GET", "/api/templates/"+tid, nil)
	want(t, resp.StatusCode == 200, "B's delete removed A's template")

	pdf := []byte("%PDF-1.4 fake")
	body, ctype = upload(map[string]string{"template_id": tid}, "s.pdf", pdf)
	resp, _ = g.do(b, "POST", "/api/jobs", body, "Content-Type", ctype)
	want(t, resp.StatusCode == 404, "B uses A's template: %d", resp.StatusCode)
	body, ctype = upload(map[string]string{"template_id": tid, "password": "pdfpw"}, "sao kê T10.pdf", pdf)
	resp, out = g.do(a, "POST", "/api/jobs", body, "Content-Type", ctype)
	if resp.StatusCode != 200 {
		t.Fatalf("create job: %d %s", resp.StatusCode, out)
	}
	jid := decode(t, out)["id"].(string)
	dir := filepath.Join(g.app.jobsDir(), jid)
	saved, _ := os.ReadFile(filepath.Join(dir, "input.pdf"))
	tplBin, _ := os.ReadFile(filepath.Join(dir, "template.bin"))
	want(t, bytes.Equal(saved, pdf) && string(tplBin) == "workbook-bytes", "upload and template snapshot on disk")

	_, out = g.do(a, "GET", "/api/jobs/"+jid, nil)
	st := decode(t, out)
	want(t, st["state"] == "queued" && st["queue_ahead"] == float64(0) && st["filename"] == "sao kê T10.pdf" && st["owner"] == nil, "status: %s", out)
	resp, _ = g.do(a, "GET", "/api/jobs/"+jid+"/result", nil)
	want(t, resp.StatusCode == 409, "result before the worker is done: %d", resp.StatusCode)

	// the worker finishes: files appear in the job directory
	_ = os.MkdirAll(filepath.Join(dir, "crops"), 0o755)
	_ = os.MkdirAll(filepath.Join(dir, "pages"), 0o755)
	for name, content := range map[string]string{"result.json": `{"transactions":[]}`, "preview.json": `{"rows":[]}`, "output.xlsx": "XLSX",
		"crops/3_balance.png": "PNG", "pages/p01.jpg": "JPG"} {
		_ = os.WriteFile(filepath.Join(dir, name), []byte(content), 0o644)
	}
	g.store.finish(jid)

	for _, p := range []string{"", "/result", "/preview", "/output", "/crops/3_balance.png", "/pages/1"} {
		resp, _ = g.do(b, "GET", "/api/jobs/"+jid+p, nil)
		want(t, resp.StatusCode == 404, "B reads A's job%s: %d", p, resp.StatusCode)
		resp, _ = g.do(a, "GET", "/api/jobs/"+jid+p, nil)
		want(t, resp.StatusCode == 200, "A reads own job%s: %d", p, resp.StatusCode)
	}
	resp, _ = g.do(b, "POST", "/api/jobs/"+jid+"/corrections", strings.NewReader(`{"corrections":[]}`))
	want(t, resp.StatusCode == 404, "B corrects A's job: %d", resp.StatusCode)
	resp, _ = g.do(b, "DELETE", "/api/jobs/"+jid, nil)
	want(t, resp.StatusCode == 404, "B deletes A's job: %d", resp.StatusCode)
	_, out = g.do(b, "GET", "/api/jobs", nil)
	want(t, len(decode(t, out)["jobs"].([]any)) == 0, "B's job list: %s", out)
	_, out = g.do(a, "GET", "/api/jobs", nil)
	want(t, len(decode(t, out)["jobs"].([]any)) == 1, "A's job list: %s", out)

	resp, _ = g.do(a, "GET", "/api/jobs/"+jid+"/output", nil)
	cd := resp.Header.Get("Content-Disposition")
	want(t, strings.Contains(cd, "attachment") && strings.Contains(cd, "c%E1%BB%A7a_A.xlsx"), "download name: %s", cd)
	resp, out = g.do(a, "POST", "/api/jobs/"+jid+"/corrections", strings.NewReader(`{"corrections":[{"stt":1,"cell":"balance","value":"5"}]}`))
	want(t, resp.StatusCode == 200 && strings.Contains(out, `"transactions":3`), "corrections: %d %s", resp.StatusCode, out)
	_, out = g.do(a, "GET", "/api/jobs/"+jid, nil)
	want(t, strings.Contains(out, `"review_cells":0`), "summary stored after a correction: %s", out)

	for _, p := range []string{"/api/jobs/..%2F..%2Fetc", "/api/jobs/" + jid + "/crops/..%2Fresult.json", "/api/jobs/" + jid + "/pages/x"} {
		resp, _ = g.do(a, "GET", p, nil)
		want(t, resp.StatusCode == 404, "path traversal %s: %d", p, resp.StatusCode)
	}
	resp, _ = g.do(a, "DELETE", "/api/jobs/"+jid, nil)
	_, err := os.Stat(dir)
	want(t, resp.StatusCode == 200 && os.IsNotExist(err), "delete removes the files")
}

func TestUploadValidationAndLimits(t *testing.T) {
	g := newRig(t, nil) // MaxUploadMB 1, MaxActiveJobs 2
	c := g.client()
	post := func(name string, content []byte) (*http.Response, string) {
		body, ctype := upload(nil, name, content)
		return g.do(c, "POST", "/api/jobs", body, "Content-Type", ctype)
	}
	resp, out := post("x.txt", []byte("hello"))
	want(t, resp.StatusCode == 400 && strings.Contains(out, "không phải PDF"), "not a PDF: %d %s", resp.StatusCode, out)
	resp, _ = post("", nil)
	want(t, resp.StatusCode == 422, "no file: %d", resp.StatusCode)
	resp, out = post("big.pdf", append([]byte("%PDF"), make([]byte, 1<<20)...))
	want(t, resp.StatusCode == 413 && strings.Contains(out, "1 MB"), "too large: %d %s", resp.StatusCode, out)
	entries, _ := os.ReadDir(g.app.jobsDir())
	want(t, len(entries) == 0, "rejected uploads leave nothing on disk: %d entries", len(entries))

	for i := 0; i < 2; i++ {
		resp, out = post("ok.pdf", []byte("%PDF-1.7"))
		want(t, resp.StatusCode == 200, "upload %d: %d %s", i, resp.StatusCode, out)
	}
	resp, out = post("third.pdf", []byte("%PDF-1.7"))
	want(t, resp.StatusCode == 429 && strings.Contains(out, "2 tệp"), "per-account limit: %d %s", resp.StatusCode, out)

	g.app.cfg.MaxActiveJobs, g.app.cfg.MaxQueue = 0, 2
	resp, _ = post("fourth.pdf", []byte("%PDF-1.7"))
	want(t, resp.StatusCode == 503, "system queue limit: %d", resp.StatusCode)
}

func TestTemplateEditAndOCRErrors(t *testing.T) {
	g := newRig(t, nil)
	c := g.client()
	body, ctype := upload(map[string]string{"name": "A", "mapping": `{}`}, "mau.xlsx", []byte("x"))
	resp, out := g.do(c, "POST", "/api/templates", body, "Content-Type", ctype)
	want(t, resp.StatusCode == 400 && strings.Contains(out, "Chưa chọn cột"), "the worker's message reaches the user: %d %s", resp.StatusCode, out)

	body, ctype = upload(map[string]string{"name": "A", "mapping": `{"D":"date"}`}, "mau.xlsx", []byte("x"))
	_, out = g.do(c, "POST", "/api/templates", body, "Content-Type", ctype)
	tid := decode(t, out)["id"].(string)
	resp, out = g.do(c, "PUT", "/api/templates/"+tid, strings.NewReader(`{"name":"B","mapping":{"d":"value_date","G":"description"}}`))
	m, _ := decode(t, out)["mapping"].(map[string]any)
	want(t, resp.StatusCode == 200 && decode(t, out)["name"] == "B" && m["D"] == "value_date" && m["G"] == "description", "edit: %d %s", resp.StatusCode, out)
	resp, _ = g.do(c, "PUT", "/api/templates/"+tid, strings.NewReader(`{"mapping":{"D":"nonsense"}}`))
	want(t, resp.StatusCode == 400, "unknown source: %d", resp.StatusCode)
	resp, _ = g.do(c, "PUT", "/api/templates/default", strings.NewReader(`{"name":"x"}`))
	want(t, resp.StatusCode == 400, "default template is read-only: %d", resp.StatusCode)
	resp, _ = g.do(c, "DELETE", "/api/templates/"+tid, nil)
	want(t, resp.StatusCode == 200, "delete: %d", resp.StatusCode)
	resp, _ = g.do(c, "GET", "/api/templates/"+tid, nil)
	want(t, resp.StatusCode == 404, "gone: %d", resp.StatusCode)

	// the OCR service is down: a clear message, not a hang or a 500
	down := newRig(t, func(c *Config) { c.OCRURL = "http://127.0.0.1:1" })
	resp, out = down.do(down.client(), "GET", "/api/templates", nil)
	want(t, resp.StatusCode == 503 && strings.Contains(out, "detail"), "OCR down: %d %s", resp.StatusCode, out)
	_, out = down.do(down.client(), "GET", "/health", nil)
	want(t, strings.Contains(out, `"ok":true`) && strings.Contains(out, `"ocr":"error`), "health reports the OCR service: %s", out)
}

func TestHistorySurvivesLostFilesAndExpires(t *testing.T) {
	g := newRig(t, nil)
	c := g.client()
	ctx := context.Background()
	exists := func(parts ...string) bool {
		_, err := os.Stat(filepath.Join(append([]string{g.app.jobsDir()}, parts...)...))
		return err == nil
	}
	post := func(name string) string {
		body, ctype := upload(nil, name, []byte("%PDF-1.7"))
		_, out := g.do(c, "POST", "/api/jobs", body, "Content-Type", ctype)
		return decode(t, out)["id"].(string)
	}
	jid := post("sao ke thang 10.pdf")
	g.app.cleanup(ctx)
	want(t, exists(jid, "input.pdf"), "a fresh job must survive cleanup")

	// the worker finishes: result saved to the history, page images on disk
	g.store.finish(jid)
	g.store.jobs[jid].Summary = json.RawMessage(`{"transactions":40,"review_cells":2,"bank":"Sacombank","account_no":"0603","period_from":"2026-07-01","period_to":"2026-09-30","pages":2}`)
	g.saved[jid] = true
	_ = os.MkdirAll(filepath.Join(g.app.jobsDir(), jid, "pages"), 0o755)
	_ = os.WriteFile(filepath.Join(g.app.jobsDir(), jid, "result.json"), []byte(`{"transactions":["original"]}`), 0o644)
	_, out := g.do(c, "GET", "/api/jobs/"+jid, nil)
	want(t, decode(t, out)["images"] == true, "images flag while the pages are there: %s", out)

	// the list shows what the statement was
	_, out = g.do(c, "GET", "/api/jobs?q=THANG", nil)
	list := decode(t, out)
	item := list["jobs"].([]any)[0].(map[string]any)
	want(t, item["bank"] == "Sacombank" && item["account_no"] == "0603" && item["period_to"] == "2026-09-30" && item["transactions"] == float64(40),
		"history item: %s", out)
	want(t, list["history_days"] == float64(90) && list["has_more"] == false, "list info: %s", out)
	_, out = g.do(c, "GET", "/api/jobs?q=khong-co", nil)
	want(t, len(decode(t, out)["jobs"].([]any)) == 0, "search must filter: %s", out)

	// the server restarts on a host without a persistent disk: everything on disk is gone
	_ = os.RemoveAll(filepath.Join(g.app.jobsDir(), jid))
	_, out = g.do(c, "GET", "/api/jobs/"+jid, nil)
	want(t, decode(t, out)["state"] == "done" && decode(t, out)["images"] == false, "status after the files are gone: %s", out)
	resp, out := g.do(c, "GET", "/api/jobs/"+jid+"/result", nil)
	want(t, resp.StatusCode == 200 && strings.Contains(out, "restored"), "result rebuilt from the history: %d %s", resp.StatusCode, out)
	_ = os.RemoveAll(filepath.Join(g.app.jobsDir(), jid))
	resp, out = g.do(c, "GET", "/api/jobs/"+jid+"/output", nil)
	want(t, resp.StatusCode == 200 && out == "XLSX" && strings.Contains(resp.Header.Get("Content-Disposition"), "sao%20ke%20thang%2010__M"),
		"output rebuilt: %d %q %s", resp.StatusCode, out, resp.Header.Get("Content-Disposition"))

	// after JOB_TTL_HOURS the images go, the history entry stays
	_ = os.MkdirAll(filepath.Join(g.app.jobsDir(), jid, "pages"), 0o755)
	_ = os.WriteFile(filepath.Join(g.app.jobsDir(), jid, "input.pdf"), []byte("x"), 0o644)
	g.store.jobs[jid].CreatedAt = nowSec() - 25*3600
	g.app.cleanup(ctx)
	j, _ := g.store.GetJob(ctx, jid)
	want(t, j != nil && !exists(jid, "pages") && !exists(jid, "input.pdf") && exists(jid, "result.json"),
		"after 25 h: images and PDF removed, history kept")
	resp, _ = g.do(c, "GET", "/api/jobs/"+jid+"/preview", nil)
	want(t, resp.StatusCode == 200, "an old statement still opens: %d", resp.StatusCode)

	// a failed job has nothing worth keeping after the TTL; a finished one leaves after HISTORY_DAYS
	failed := post("hong.pdf")
	g.store.jobs[failed].State, g.store.jobs[failed].CreatedAt = "error", nowSec()-25*3600
	g.store.jobs[jid].CreatedAt = nowSec() - 91*86400
	g.app.cleanup(ctx)
	j, _ = g.store.GetJob(ctx, jid)
	f, _ := g.store.GetJob(ctx, failed)
	want(t, j == nil && f == nil && !exists(jid) && !exists(failed), "expired history and failed jobs are deleted with their files")

	// HISTORY_DAYS=0: kept until the user deletes it
	keep := post("giu.pdf")
	g.store.finish(keep)
	g.store.jobs[keep].CreatedAt = nowSec() - 400*86400
	g.app.cfg.HistoryDays = 0
	g.app.cleanup(ctx)
	j, _ = g.store.GetJob(ctx, keep)
	want(t, j != nil, "with HISTORY_DAYS=0 nothing expires")

	// a result that was never saved cannot be rebuilt: a clear answer, not a hang
	lost := post("mat.pdf")
	g.store.finish(lost)
	_ = os.RemoveAll(filepath.Join(g.app.jobsDir(), lost))
	resp, out = g.do(c, "GET", "/api/jobs/"+lost+"/result", nil)
	want(t, resp.StatusCode == 410 && strings.Contains(out, "không còn được lưu"), "unsaved result: %d %s", resp.StatusCode, out)
	resp, _ = g.do(c, "GET", "/api/jobs/"+lost+"/output", nil)
	want(t, resp.StatusCode == 410, "unsaved output: %d", resp.StatusCode)
}

func TestHistoryPaging(t *testing.T) {
	g := newRig(t, func(c *Config) { c.MaxActiveJobs = 0 })
	c := g.client()
	for i := 0; i < 5; i++ {
		body, ctype := upload(nil, fmt.Sprintf("f%d.pdf", i), []byte("%PDF-1.7"))
		g.do(c, "POST", "/api/jobs", body, "Content-Type", ctype)
		time.Sleep(2 * time.Millisecond)
	}
	_, out := g.do(c, "GET", "/api/jobs?limit=2", nil)
	page := decode(t, out)
	jobs := page["jobs"].([]any)
	want(t, len(jobs) == 2 && page["has_more"] == true && jobs[0].(map[string]any)["filename"] == "f4.pdf", "first page: %s", out)
	last := jobs[1].(map[string]any)["created_at"].(float64)
	// the cursor goes back exactly as received (like the page does): %f would round it up past the next job
	_, out = g.do(c, "GET", "/api/jobs?limit=10&before="+strconv.FormatFloat(last, 'f', -1, 64), nil)
	page = decode(t, out)
	jobs = page["jobs"].([]any)
	want(t, len(jobs) == 3 && page["has_more"] == false && jobs[0].(map[string]any)["filename"] == "f2.pdf", "second page: %s", out)
}

// ------------------------------------------------------------------ remote OCR workers

func TestRemoteWorkerFlow(t *testing.T) {
	sum := sha256.Sum256([]byte("worker-secret"))
	g := newRig(t, func(c *Config) { c.WorkerTokenSHA256 = hex.EncodeToString(sum[:]) })
	c := g.client()
	bearer := func(tok string) []string { return []string{"Authorization", "Bearer " + tok} }

	// a worker registered a wake-up URL: a new upload calls it
	woke := make(chan string, 4)
	wakeSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { woke <- r.URL.Path }))
	defer wakeSrv.Close()
	g.store.mu.Lock()
	g.store.wakeTargets = []WakeTarget{{ID: "mac", URL: wakeSrv.URL + "/wake/abc"}}
	g.store.mu.Unlock()
	body, ctype := upload(nil, "scan.pdf", []byte("%PDF-1.7 scanned"))
	_, out := g.do(c, "POST", "/api/jobs", body, "Content-Type", ctype)
	jid := decode(t, out)["id"].(string)
	select {
	case p := <-woke:
		want(t, p == "/wake/abc", "wake path: %s", p)
	case <-time.After(3 * time.Second):
		t.Fatal("the remote worker was not woken up")
	}
	_, out = g.do(c, "GET", "/auth/status", nil)
	want(t, strings.Contains(out, `"scan":true`), "a registered scan worker makes scans available: %s", out)

	// handed off: the status says it waits for the scan machine
	g.store.mu.Lock()
	g.store.jobs[jid].Needs = "scan"
	g.store.mu.Unlock()
	_, out = g.do(c, "GET", "/api/jobs/"+jid, nil)
	want(t, strings.Contains(out, `"needs":"scan"`) && strings.Contains(out, `"scan_worker_on"`), "status: %s", out)

	// worker endpoints need the token and a claimed job
	resp, _ := g.do(c, "GET", "/worker/jobs/"+jid+"/input", nil)
	want(t, resp.StatusCode == 401, "no token: %d", resp.StatusCode)
	resp, _ = g.do(c, "GET", "/worker/jobs/"+jid+"/input", nil, bearer("wrong")...)
	want(t, resp.StatusCode == 401, "wrong token: %d", resp.StatusCode)
	resp, _ = g.do(c, "GET", "/worker/jobs/"+jid+"/input", nil, bearer("worker-secret")...)
	want(t, resp.StatusCode == 404, "not claimed yet: %d", resp.StatusCode)

	g.store.mu.Lock()
	g.store.jobs[jid].State = "running"
	g.store.mu.Unlock()
	resp, out = g.do(c, "GET", "/worker/jobs/"+jid+"/input", nil, bearer("worker-secret")...)
	want(t, resp.StatusCode == 200, "input: %d", resp.StatusCode)
	files := map[string]string{}
	tr := tar.NewReader(strings.NewReader(out))
	for {
		h, err := tr.Next()
		if err != nil {
			break
		}
		b, _ := io.ReadAll(tr)
		files[h.Name] = string(b)
	}
	want(t, files["input.pdf"] == "%PDF-1.7 scanned" && files["template.json"] != "", "input bundle: %d files", len(files))

	// the server restarted while the worker was busy: the result recreates the directory
	_ = os.RemoveAll(filepath.Join(g.app.jobsDir(), jid))
	put := func(entries map[string]string) (*http.Response, string) {
		var buf bytes.Buffer
		zw := gzip.NewWriter(&buf)
		tw := tar.NewWriter(zw)
		for name, content := range entries {
			_ = tw.WriteHeader(&tar.Header{Name: name, Mode: 0o644, Size: int64(len(content)), Typeflag: tar.TypeReg})
			_, _ = tw.Write([]byte(content))
		}
		_ = tw.Close()
		_ = zw.Close()
		return g.do(c, "PUT", "/worker/jobs/"+jid+"/result", &buf, append(bearer("worker-secret"), "Content-Type", "application/gzip")...)
	}
	resp, out = put(map[string]string{"../../etc/passwd": "x", "result.json": "{}"})
	want(t, resp.StatusCode == 400 && strings.Contains(out, "unexpected file"), "path traversal refused: %d %s", resp.StatusCode, out)
	resp, _ = put(map[string]string{"result.json": "{}"})
	want(t, resp.StatusCode == 400, "incomplete result refused: %d", resp.StatusCode)
	resp, out = put(map[string]string{"result.json": `{"transactions":[1]}`, "preview.json": `{"rows":[]}`, "template.json": `{"name":"T","format":"xlsx"}`,
		"output.xlsx": "XLSX", "pages/p01.jpg": "JPG", "crops/3_balance.png": "PNG"})
	want(t, resp.StatusCode == 200 && strings.Contains(out, `"files":6`), "result accepted: %d %s", resp.StatusCode, out)
	g.store.finish(jid)
	for path, wantBody := range map[string]string{"/result": `{"transactions":[1]}`, "/output": "XLSX", "/pages/1": "JPG", "/crops/3_balance.png": "PNG"} {
		resp, out = g.do(c, "GET", "/api/jobs/"+jid+path, nil)
		want(t, resp.StatusCode == 200 && out == wantBody, "%s after remote processing: %d %q", path, resp.StatusCode, out)
	}
	resp, _ = g.do(c, "GET", "/worker/jobs/"+jid+"/input", nil)
	want(t, resp.StatusCode == 401, "user without token: %d", resp.StatusCode)
}

// ------------------------------------------------------------------ Quản trị: who uses the app

func TestAdminUsage(t *testing.T) {
	g := newRig(t, func(c *Config) { withGoogle(c); c.AdminEmails = "boss@example.com" })
	user, boss := g.client(), g.client()
	g.signIn(user, "an@example.com", nil)
	g.signIn(user, "an@example.com", nil) // signs in twice
	g.signIn(boss, "Boss@Example.com", nil)

	// a normal account: no admin flag, no figures
	_, body := g.do(user, "GET", "/auth/status", nil)
	want(t, decode(t, body)["admin"] == false, "user is not admin: %s", body)
	resp, _ := g.do(user, "GET", "/api/admin/usage", nil)
	want(t, resp.StatusCode == 403, "user gets 403: %d", resp.StatusCode)

	// the account converts a statement
	b, ct := upload(nil, "a.pdf", []byte("%PDF-1.7"))
	_, out := g.do(user, "POST", "/api/jobs", b, "Content-Type", ct)
	id := decode(t, out)["id"].(string)
	g.store.mu.Lock()
	g.store.jobs[id].State = "done"
	g.store.jobs[id].Summary = json.RawMessage(`{"pages":27,"transactions":844,"source_type":"scan","bank":"Sacombank"}`)
	g.store.mu.Unlock()

	_, body = g.do(boss, "GET", "/auth/status", nil)
	want(t, decode(t, body)["admin"] == true, "ADMIN_EMAILS account is admin: %s", body)
	resp, body = g.do(boss, "GET", "/api/admin/usage", nil)
	want(t, resp.StatusCode == 200, "admin usage: %d %s", resp.StatusCode, body)
	var u struct {
		Users  []userUsage    `json:"users"`
		Days   []dayUsage     `json:"days"`
		Totals map[string]int `json:"totals"`
	}
	_ = json.Unmarshal([]byte(body), &u)
	var an *userUsage
	for i := range u.Users {
		if u.Users[i].Email == "an@example.com" {
			an = &u.Users[i]
		}
	}
	want(t, an != nil && an.Logins == 2 && an.Jobs == 1 && an.Done == 1 && an.Pages == 27 && an.Transactions == 844 &&
		an.Scans == 1 && len(an.Banks) == 1 && an.Name == "An Nguyễn", "an: %+v", an)
	want(t, u.Totals["users"] == 2 && u.Totals["jobs_today"] == 1 && u.Totals["pages_30d"] == 27 && len(u.Days) == 30 &&
		u.Days[29].Jobs == 1 && u.Days[29].Users == 1, "totals: %+v", u.Totals)
	want(t, !strings.Contains(body, "a.pdf"), "no file names in the usage figures")

	// the admin password sees it too
	pw := newRig(t, func(c *Config) { c.AppPassword = "pw" })
	req, _ := http.NewRequest("GET", pw.srv.URL+"/api/admin/usage", nil)
	req.SetBasicAuth("admin", "pw")
	r2, err := http.DefaultClient.Do(req)
	want(t, err == nil && r2.StatusCode == 200, "admin password: %v %v", err, r2)
}

func TestPingIsOpenAndLight(t *testing.T) {
	g := newRig(t, withGoogle)
	resp, body := g.do(g.client(), "GET", "/ping", nil)
	want(t, resp.StatusCode == 200 && body == "ok", "ping without sign-in: %d %q", resp.StatusCode, body)
	g.app.lastActive.Store(time.Now().Add(-time.Hour).UnixNano())
	g.do(g.client(), "GET", "/ping", nil)
	want(t, g.app.quiet(), "pings do not count as activity")
	g.do(g.client(), "GET", "/api/templates", nil)
	want(t, !g.app.quiet(), "a request from a person does")
}

func TestBuiltinTemplates(t *testing.T) {
	g := newRig(t, func(c *Config) { c.MaxActiveJobs = 0 })
	c := g.client()
	_, out := g.do(c, "GET", "/api/templates", nil)
	list := decode(t, out)["templates"].([]any)
	first := list[0].(map[string]any)
	want(t, first["id"] == "statement" && first["builtin"] == true && first["description"] == "cột như sao kê", "first built-in: %v", first)
	resp, out := g.do(c, "GET", "/api/templates/statement", nil)
	want(t, resp.StatusCode == 200 && decode(t, out)["kind"] == "statement", "get statement: %d %s", resp.StatusCode, out)
	resp, _ = g.do(c, "DELETE", "/api/templates/statement", nil)
	want(t, resp.StatusCode == 400, "built-in cannot be deleted: %d", resp.StatusCode)

	// no template chosen: the job gets the first built-in; a chosen built-in is honoured
	for tplID, name := range map[string]string{"": "Như sao kê", "default": "Mặc định", "statement": "Như sao kê"} {
		fields := map[string]string{}
		if tplID != "" {
			fields["template_id"] = tplID
		}
		body, ctype := upload(fields, "s.pdf", []byte("%PDF-1.7"))
		_, out = g.do(c, "POST", "/api/jobs", body, "Content-Type", ctype)
		id := decode(t, out)["id"].(string)
		_, out = g.do(c, "GET", "/api/jobs/"+id, nil)
		want(t, decode(t, out)["template"] == name, "template %q -> %s", tplID, out)
	}
}

func uploadMany(files map[string][]byte, order []string) (io.Reader, string) {
	var buf bytes.Buffer
	mw := multipart.NewWriter(&buf)
	for _, name := range order {
		fw, _ := mw.CreateFormFile("file", name)
		_, _ = fw.Write(files[name])
	}
	_ = mw.Close()
	return &buf, mw.FormDataContentType()
}

func TestPhotoUploads(t *testing.T) {
	g := newRig(t, func(c *Config) { c.MaxActiveJobs = 0 })
	c := g.client()
	jpg := append([]byte{0xFF, 0xD8, 0xFF, 0xE0}, bytes.Repeat([]byte{1}, 100)...)
	png := append([]byte{0x89, 'P', 'N', 'G', 0x0D, 0x0A, 0x1A, 0x0A}, bytes.Repeat([]byte{2}, 100)...)
	heic := append([]byte{0, 0, 0, 0x18, 'f', 't', 'y', 'p', 'h', 'e', 'i', 'c'}, bytes.Repeat([]byte{3}, 100)...)
	files := map[string][]byte{"trang1.jpg": jpg, "trang2.png": png, "trang3.HEIC": heic, "s.pdf": []byte("%PDF-1.7 x"), "x.txt": []byte("hello world!")}

	body, ctype := uploadMany(files, []string{"trang1.jpg", "trang2.png", "trang3.HEIC"})
	resp, out := g.do(c, "POST", "/api/jobs", body, "Content-Type", ctype)
	want(t, resp.StatusCode == 200, "photos: %d %s", resp.StatusCode, out)
	id := decode(t, out)["id"].(string)
	dir := filepath.Join(g.app.jobsDir(), id)
	for name, first := range map[string]byte{"photo_001.jpg": 0xFF, "photo_002.png": 0x89, "photo_003.heic": 0} {
		b, err := os.ReadFile(filepath.Join(dir, name))
		want(t, err == nil && len(b) > 100 && b[0] == first, "%s saved whole: %v %d", name, err, len(b))
	}
	_, err := os.Stat(filepath.Join(dir, "input.pdf"))
	want(t, os.IsNotExist(err), "no input.pdf for photos (the worker builds it)")
	_, out = g.do(c, "GET", "/api/jobs/"+id, nil)
	want(t, decode(t, out)["filename"] == "trang1.jpg (+2 ảnh)", "name: %s", out)

	for _, bad := range [][]string{{"s.pdf", "trang1.jpg"}, {"trang1.jpg", "s.pdf"}, {"x.txt"}} {
		body, ctype = uploadMany(files, bad)
		resp, out = g.do(c, "POST", "/api/jobs", body, "Content-Type", ctype)
		want(t, resp.StatusCode == 400, "%v refused: %d %s", bad, resp.StatusCode, out)
	}
}

func TestPhotosGoToTheRemoteWorker(t *testing.T) {
	sum := sha256.Sum256([]byte("worker-secret"))
	g := newRig(t, func(c *Config) { c.WorkerTokenSHA256 = hex.EncodeToString(sum[:]); c.MaxActiveJobs = 0 })
	c := g.client()
	jpg := append([]byte{0xFF, 0xD8, 0xFF, 0xE0}, []byte("page one")...)
	png := append([]byte{0x89, 'P', 'N', 'G', 0x0D, 0x0A, 0x1A, 0x0A}, []byte("page two")...)
	body, ctype := uploadMany(map[string][]byte{"a.jpg": jpg, "b.png": png}, []string{"a.jpg", "b.png"})
	_, out := g.do(c, "POST", "/api/jobs", body, "Content-Type", ctype)
	jid := decode(t, out)["id"].(string)
	g.store.mu.Lock()
	g.store.jobs[jid].State = "running" // the Mac claimed it before anything turned the photos into a PDF
	g.store.mu.Unlock()
	resp, out := g.do(c, "GET", "/worker/jobs/"+jid+"/input", nil, "Authorization", "Bearer worker-secret")
	want(t, resp.StatusCode == 200, "input: %d %s", resp.StatusCode, out)
	files := map[string]string{}
	tr := tar.NewReader(strings.NewReader(out))
	for {
		h, err := tr.Next()
		if err != nil {
			break
		}
		b, _ := io.ReadAll(tr)
		files[h.Name] = string(b)
	}
	want(t, files["photo_001.jpg"] == string(jpg) && files["photo_002.png"] == string(png) && files["template.json"] != "",
		"photos sent: %v", len(files))
	_, hasPDF := files["input.pdf"]
	want(t, !hasPDF, "no input.pdf yet")
}

func TestAdminProblemsAndReports(t *testing.T) {
	g := newRig(t, func(c *Config) { withGoogle(c); c.AdminEmails = "boss@example.com"; c.MaxActiveJobs = 0 })
	user, other, boss := g.client(), g.client(), g.client()
	g.signIn(user, "an@example.com", nil)
	g.signIn(other, "binh@example.com", nil)
	g.signIn(boss, "boss@example.com", nil)
	mk := func(name string) string {
		b, ct := upload(nil, name, []byte("%PDF-1.7"))
		_, out := g.do(user, "POST", "/api/jobs", b, "Content-Type", ct)
		return decode(t, out)["id"].(string)
	}
	failed, bad, fine, told := mk("loi.pdf"), mk("doc-kem.pdf"), mk("tot.pdf"), mk("khach-bao.pdf")
	var gz bytes.Buffer
	zw := gzip.NewWriter(&gz)
	_, _ = zw.Write([]byte(`{"pages":[{"boxes":[{"text":"xxx 99/99/9999"}]}]}`))
	_ = zw.Close()
	g.store.mu.Lock()
	g.store.jobs[failed].State, g.store.jobs[failed].Error = "error", "Không tìm thấy bảng giao dịch"
	g.store.jobs[bad].State = "done"
	g.store.jobs[bad].Summary = json.RawMessage(`{"bank":"Agribank","pages":1,"transactions":25,"review_cells":30,"source_type":"scan",
		"checks":[{"name":"Số dư từng giao dịch (Rule 1)","ok":false},{"name":"Giao dịch trùng","ok":true}]}`)
	g.store.layouts[bad] = gz.Bytes()
	g.store.jobs[fine].State, g.store.jobs[told].State = "done", "done"
	g.store.mu.Unlock()

	// a customer reports a wrong result: only the owner, and with a note
	post := func(c *http.Client, id, note string) *http.Response {
		raw, _ := json.Marshal(map[string]string{"note": note})
		resp, _ := g.do(c, "POST", "/api/jobs/"+id+"/report", bytes.NewReader(raw), "Content-Type", "application/json")
		return resp
	}
	want(t, post(other, told, "sai").StatusCode == 404, "someone else's job looks missing")
	want(t, post(user, told, "   ").StatusCode == 422, "a note is required")
	want(t, post(user, told, "thiếu dòng 13, chữ lỗi "+strings.Repeat("ă", 900)).StatusCode == 200, "report accepted")
	_, out := g.do(user, "GET", "/api/jobs/"+told, nil)
	want(t, decode(t, out)["reported"] == true, "the job says it was reported: %s", out)

	resp, _ := g.do(user, "GET", "/api/admin/problems", nil)
	want(t, resp.StatusCode == 403, "not for ordinary users: %d", resp.StatusCode)
	resp, out = g.do(boss, "GET", "/api/admin/problems", nil)
	want(t, resp.StatusCode == 200, "problems: %d %s", resp.StatusCode, out)
	byID := map[string]map[string]any{}
	for _, p := range decode(t, out)["problems"].([]any) {
		byID[p.(map[string]any)["id"].(string)] = p.(map[string]any)
	}
	want(t, len(byID) == 3 && byID[fine] == nil, "three problems, the good one is not listed: %d", len(byID))
	want(t, byID[failed]["kind"] == "error" && byID[failed]["error"] == "Không tìm thấy bảng giao dịch" && byID[failed]["filename"] == nil,
		"failed: %v", byID[failed])
	b := byID[bad]
	want(t, b["kind"] == "badly_read" && b["has_layout"] == true && b["bank"] == "Agribank" && b["review_cells"] == float64(30) &&
		len(b["failed_checks"].([]any)) == 1 && b["filename"] == nil && b["owner"] == "an@example.com", "badly read: %v", b)
	r := byID[told]
	note := r["report"].(string)
	want(t, r["kind"] == "reported" && r["filename"] == "khach-bao.pdf" && strings.HasPrefix(note, "thiếu dòng 13") &&
		len(note) <= 1000 && utf8.ValidString(note), "reported: kind %v, %d bytes", r["kind"], len(note))

	// the masked layout, as a JSON file
	resp, _ = g.do(user, "GET", "/api/admin/jobs/"+bad+"/layout", nil)
	want(t, resp.StatusCode == 403, "layout not for ordinary users: %d", resp.StatusCode)
	resp, out = g.do(boss, "GET", "/api/admin/jobs/"+bad+"/layout", nil)
	want(t, resp.StatusCode == 200 && strings.Contains(out, `"xxx 99/99/9999"`) &&
		strings.Contains(resp.Header.Get("Content-Disposition"), "bo-cuc-che-"+bad[:8]), "layout: %d %s", resp.StatusCode, out)
	resp, _ = g.do(boss, "GET", "/api/admin/jobs/"+fine+"/layout", nil)
	want(t, resp.StatusCode == 404, "no layout for a well read file: %d", resp.StatusCode)
}
