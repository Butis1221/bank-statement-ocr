package main

import (
	"bytes"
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
	"strings"
	"sync"
	"testing"
	"time"
)

// ------------------------------------------------------------------ in-memory Store

type memStore struct {
	mu        sync.Mutex
	templates map[string]*Template
	owners    map[string]string
	jobs      map[string]*Job
}

func newMemStore() *memStore {
	return &memStore{templates: map[string]*Template{}, owners: map[string]string{}, jobs: map[string]*Job{}}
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

func (s *memStore) ListJobs(_ context.Context, owner string, limit int) ([]Job, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := []Job{}
	for _, j := range s.jobs {
		if j.Owner == owner {
			out = append(out, *j)
		}
	}
	sort.Slice(out, func(i, k int) bool { return out[i].CreatedAt > out[k].CreatedAt })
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

func (s *memStore) ExpiredJobs(_ context.Context, cutoff float64) ([]string, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	var ids []string
	for id, j := range s.jobs {
		if j.CreatedAt < cutoff && j.State != "running" {
			ids = append(ids, id)
		}
	}
	return ids, nil
}

func (s *memStore) RequeueStale(context.Context, float64, int) (int64, int64, error) {
	return 0, 0, nil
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
}

// fakeOCR stands in for the Python service.
func fakeOCR(t *testing.T, wantToken string) *httptest.Server {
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
			"default_template":{"id":"default","name":"Mặc định","format":"xlsx","mapping":{"A":"date"}}}`)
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
	ocr := fakeOCR(t, "tok")
	cfg := Config{DataDir: filepath.Join(dir, "data"), WebDir: web, OCRURL: ocr.URL, InternalToken: "tok",
		SessionSecret: "test-key", SessionDays: 30, JobTTLHours: 24, MaxUploadMB: 1, MaxActiveJobs: 2, MaxQueue: 100}
	if mod != nil {
		mod(&cfg)
	}
	store := newMemStore()
	app := newApp(cfg, store, newOCR(cfg))
	srv := httptest.NewServer(app.handler())
	t.Cleanup(srv.Close)
	return &rig{t: t, app: app, store: store, srv: srv}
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
	want(t, strings.Join(ids(a), ",") == "default,"+tid && strings.Join(ids(b), ",") == "default", "lists: a=%v b=%v", ids(a), ids(b))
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

func TestCleanupDeletesExpiredJobs(t *testing.T) {
	g := newRig(t, nil)
	c := g.client()
	body, ctype := upload(nil, "ok.pdf", []byte("%PDF-1.7"))
	_, out := g.do(c, "POST", "/api/jobs", body, "Content-Type", ctype)
	jid := decode(t, out)["id"].(string)
	g.app.cleanup(context.Background())
	_, err := os.Stat(filepath.Join(g.app.jobsDir(), jid))
	want(t, err == nil, "a fresh job must survive cleanup")
	g.store.jobs[jid].CreatedAt = nowSec() - 25*3600
	g.app.cleanup(context.Background())
	_, err = os.Stat(filepath.Join(g.app.jobsDir(), jid))
	j, _ := g.store.GetJob(context.Background(), jid)
	want(t, os.IsNotExist(err) && j == nil, "an expired job and its files must be deleted")
}
