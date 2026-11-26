package main

// Sign-in: Google (OAuth 2.0 authorization-code flow) and the optional admin password (HTTP Basic).
//
// A session is a signed cookie (HMAC-SHA256), so there is no session table and any number of API
// instances can serve the same user. Every Google account only sees its own templates and jobs
// (owner = e-mail); the admin password and a local install without sign-in use the owner "".

import (
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

const (
	sessionCookie = "sk_session"
	stateCookie   = "sk_oauth"
	googleAuthURL = "https://accounts.google.com/o/oauth2/v2/auth"
)

var googleTokenURL = "https://oauth2.googleapis.com/token"

// User is who is calling. ID is the data owner key.
type User struct {
	ID      string `json:"-"`
	Email   string `json:"email"`
	Name    string `json:"name"`
	Picture string `json:"picture"`
	Via     string `json:"via"`
}

type ctxKey int

const userKey ctxKey = 0

func userOf(r *http.Request) *User {
	u, _ := r.Context().Value(userKey).(*User)
	return u
}

// ownerOf says whose data the request may touch: the Google account's e-mail, "" for admin / local.
func ownerOf(r *http.Request) string {
	if u := userOf(r); u != nil {
		return u.ID
	}
	return ""
}

func (a *App) googleEnabled() bool {
	return a.cfg.GoogleClientID != "" && a.cfg.GoogleClientSecret != ""
}

// authRequired is false only for a local install with neither Google nor a password configured.
func (a *App) authRequired() bool { return a.googleEnabled() || a.adminPasswordSet() }

func (a *App) adminPasswordSet() bool {
	return a.cfg.AppPassword != "" || a.cfg.AppPasswordSHA256 != ""
}

// adminPassword checks the admin password against APP_PASSWORD and/or APP_PASSWORD_SHA256.
func (a *App) adminPassword(pw string) bool {
	if a.cfg.AppPassword != "" && subtle.ConstantTimeCompare([]byte(pw), []byte(a.cfg.AppPassword)) == 1 {
		return true
	}
	if a.cfg.AppPasswordSHA256 != "" {
		sum := sha256.Sum256([]byte(pw))
		return subtle.ConstantTimeCompare([]byte(hex.EncodeToString(sum[:])), []byte(a.cfg.AppPasswordSHA256)) == 1
	}
	return false
}

var ruleSplit = regexp.MustCompile(`[,\s]+`)

// emailAllowed implements ALLOWED_EMAILS: addresses or @domains; empty = any Google account.
func emailAllowed(rules, email string) bool {
	email = strings.ToLower(email)
	any := false
	for _, r := range ruleSplit.Split(strings.ToLower(rules), -1) {
		if r == "" {
			continue
		}
		any = true
		if email == r || (strings.HasPrefix(r, "@") && strings.HasSuffix(email, r)) {
			return true
		}
	}
	return !any
}

// ------------------------------------------------------------------ signed tokens

func (a *App) key() []byte {
	a.keyOnce.Do(func() {
		if a.cfg.SessionSecret != "" {
			a.keyBytes = []byte(a.cfg.SessionSecret)
			return
		}
		// keep sessions across restarts without asking for one more setting
		p := filepath.Join(a.cfg.DataDir, "session.key")
		if b, err := os.ReadFile(p); err == nil && len(strings.TrimSpace(string(b))) >= 16 {
			a.keyBytes = []byte(strings.TrimSpace(string(b)))
			return
		}
		a.keyBytes = []byte(randomToken(48))
		_ = os.MkdirAll(a.cfg.DataDir, 0o755)
		if err := os.WriteFile(p, a.keyBytes, 0o600); err != nil {
			log.Printf("session key not saved (%v): sign-ins will not survive a restart", err)
		}
	})
	return a.keyBytes
}

func randomToken(n int) string {
	b := make([]byte, n)
	if _, err := rand.Read(b); err != nil {
		panic(err)
	}
	return base64.RawURLEncoding.EncodeToString(b)
}

func (a *App) mac(body string) string {
	h := hmac.New(sha256.New, a.key())
	h.Write([]byte(body))
	return base64.RawURLEncoding.EncodeToString(h.Sum(nil))
}

func (a *App) sign(kind string, data map[string]any, ttl time.Duration) string {
	m := map[string]any{"k": kind, "exp": time.Now().Add(ttl).Unix()}
	for k, v := range data {
		m[k] = v
	}
	raw, _ := json.Marshal(m)
	body := base64.RawURLEncoding.EncodeToString(raw)
	return body + "." + a.mac(body)
}

func (a *App) unsign(kind, token string) map[string]any {
	body, sig, ok := strings.Cut(token, ".")
	if !ok || body == "" || !hmac.Equal([]byte(sig), []byte(a.mac(body))) {
		return nil
	}
	raw, err := base64.RawURLEncoding.DecodeString(body)
	if err != nil {
		return nil
	}
	var m map[string]any
	if json.Unmarshal(raw, &m) != nil {
		return nil
	}
	exp, _ := m["exp"].(float64)
	if m["k"] != kind || exp <= float64(time.Now().Unix()) {
		return nil
	}
	return m
}

func str(v any) string {
	s, _ := v.(string)
	return s
}

// ------------------------------------------------------------------ who is calling

func (a *App) identify(r *http.Request) *User {
	if a.googleEnabled() {
		if c, err := r.Cookie(sessionCookie); err == nil {
			if s := a.unsign("session", c.Value); s != nil {
				if e := str(s["e"]); e != "" && emailAllowed(a.cfg.AllowedEmails, e) {
					name := str(s["n"])
					if name == "" {
						name = e
					}
					return &User{ID: e, Email: e, Name: name, Picture: str(s["p"]), Via: "google"}
				}
			}
		}
	}
	if a.adminPasswordSet() {
		if _, pw, ok := r.BasicAuth(); ok && pw != "" && a.adminPassword(pw) {
			return &User{ID: "", Name: "admin", Via: "password"}
		}
	}
	return nil
}

// isAdmin: the admin password, or a Google account listed in ADMIN_EMAILS.
func (a *App) isAdmin(u *User) bool {
	if u == nil {
		return false
	}
	if u.Via == "password" {
		return true
	}
	for _, e := range strings.Split(a.cfg.AdminEmails, ",") {
		if e = strings.TrimSpace(e); e != "" && e == strings.ToLower(u.Email) {
			return true
		}
	}
	return false
}

// noteActivity keeps "last seen" of signed-in accounts, at most one write per account every 10 minutes.
func (a *App) noteActivity(u *User) {
	if u.Via != "google" || u.Email == "" {
		return
	}
	if t, ok := a.seen.Load(u.Email); ok && time.Since(t.(time.Time)) < 10*time.Minute {
		return
	}
	a.seen.Store(u.Email, time.Now())
	go func() {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		if err := a.store.SeenUser(ctx, u.Email, u.Name, u.Picture, false); err != nil {
			log.Printf("activity not recorded: %v", err)
		}
	}()
}

// gate: the app (/app) and the whole API need a Google session or the admin password.
func (a *App) gate(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		p := r.URL.Path
		u := a.identify(r)
		if u != nil {
			r = r.WithContext(context.WithValue(r.Context(), userKey, u))
			a.noteActivity(u)
		}
		if p != "/ping" && p != "/health" && !strings.HasPrefix(p, "/static/") {
			a.markActive() // a person or a worker: background checks run at full pace for a while
		}
		open := p == "/" || p == "/health" || p == "/ping" || p == "/privacy" || p == "/terms" || p == "/favicon.ico" ||
			strings.HasPrefix(p, "/static/") || strings.HasPrefix(p, "/auth/") ||
			strings.HasPrefix(p, "/worker/") // remote OCR workers: checked against WORKER_TOKEN in the handlers
		if u != nil || !a.authRequired() || open {
			next.ServeHTTP(w, r)
			return
		}
		if a.googleEnabled() {
			if p == "/app" && r.Header.Get("Authorization") == "" {
				redirect(w, "./?auth=signin") // browser: back to the landing page to sign in
				return
			}
			w.WriteHeader(http.StatusUnauthorized) // no Basic prompt on top of the Google button
			return
		}
		w.Header().Set("WWW-Authenticate", `Basic realm="VERA"`)
		w.WriteHeader(http.StatusUnauthorized)
	})
}

// redirect keeps the Location relative, so the app also works under a path prefix.
func redirect(w http.ResponseWriter, location string) {
	w.Header().Set("Location", location)
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(http.StatusSeeOther)
}

func isHTTPS(r *http.Request) bool {
	if p := r.Header.Get("X-Forwarded-Proto"); p != "" {
		return strings.EqualFold(strings.TrimSpace(strings.Split(p, ",")[0]), "https")
	}
	return r.TLS != nil
}

func (a *App) redirectURI(r *http.Request) string {
	if a.cfg.PublicURL != "" {
		return a.cfg.PublicURL + "/auth/google/callback"
	}
	scheme := "http"
	if isHTTPS(r) {
		scheme = "https"
	}
	host := r.Host
	if h := r.Header.Get("X-Forwarded-Host"); h != "" {
		host = strings.TrimSpace(strings.Split(h, ",")[0])
	}
	return scheme + "://" + host + "/auth/google/callback"
}

// home sends the browser back to the landing page (relative to the current path).
func home(w http.ResponseWriter, r *http.Request, auth string) {
	depth := strings.Count(strings.TrimRight(r.URL.Path, "/"), "/") - 1
	loc := strings.Repeat("../", depth)
	if loc == "" {
		loc = "./"
	}
	if auth != "" {
		loc += "?auth=" + url.QueryEscape(auth)
	}
	redirect(w, loc)
}

func (a *App) setCookie(w http.ResponseWriter, r *http.Request, name, value string, maxAge int) {
	http.SetCookie(w, &http.Cookie{Name: name, Value: value, Path: "/", MaxAge: maxAge, HttpOnly: true,
		Secure: isHTTPS(r), SameSite: http.SameSiteLaxMode})
}

func (a *App) clearCookie(w http.ResponseWriter, r *http.Request, name string) {
	a.setCookie(w, r, name, "", -1)
}

// exchangeCode trades the authorization code for tokens (server to server, over TLS).
func (a *App) exchangeCode(ctx context.Context, code, redirectURI string) (map[string]any, error) {
	form := url.Values{"code": {code}, "client_id": {a.cfg.GoogleClientID}, "client_secret": {a.cfg.GoogleClientSecret},
		"redirect_uri": {redirectURI}, "grant_type": {"authorization_code"}}
	req, _ := http.NewRequestWithContext(ctx, http.MethodPost, googleTokenURL, strings.NewReader(form.Encode()))
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	resp, err := a.httpc.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("token endpoint: HTTP %d %s", resp.StatusCode, truncate(string(body), 200))
	}
	var out map[string]any
	if err := json.Unmarshal(body, &out); err != nil {
		return nil, err
	}
	return out, nil
}

func truncate(s string, n int) string {
	if len(s) > n {
		return s[:n]
	}
	return s
}

// readIDToken checks the claims of an ID token received directly from Google's token endpoint.
// It arrived over TLS from Google itself, so (OpenID Connect Core 3.1.3.7) the claims are checked
// here and the signature does not have to be verified again.
func (a *App) readIDToken(idToken, nonce string) (map[string]any, error) {
	parts := strings.Split(idToken, ".")
	if len(parts) != 3 {
		return nil, errors.New("malformed id_token")
	}
	raw, err := base64.RawURLEncoding.DecodeString(strings.TrimRight(parts[1], "="))
	if err != nil {
		return nil, err
	}
	var c map[string]any
	if err := json.Unmarshal(raw, &c); err != nil {
		return nil, err
	}
	if iss := str(c["iss"]); iss != "accounts.google.com" && iss != "https://accounts.google.com" {
		return nil, errors.New("issuer")
	}
	if str(c["aud"]) != a.cfg.GoogleClientID {
		return nil, errors.New("audience")
	}
	if exp, _ := c["exp"].(float64); exp < float64(time.Now().Unix()) {
		return nil, errors.New("expired")
	}
	if nonce == "" || subtle.ConstantTimeCompare([]byte(str(c["nonce"])), []byte(nonce)) != 1 {
		return nil, errors.New("nonce")
	}
	verified := c["email_verified"] == true || c["email_verified"] == "true"
	if str(c["email"]) == "" || !verified {
		return nil, errors.New("email not verified")
	}
	return c, nil
}

// ------------------------------------------------------------------ routes

func (a *App) authStatus(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	scan := true // what the landing page may promise; unknown (worker not reachable) counts as yes
	ctx, cancel := context.WithTimeout(r.Context(), 2*time.Second)
	defer cancel()
	if m, err := a.ocr.Meta(ctx); err == nil && m.AllowScan != nil {
		scan = *m.AllowScan
	}
	if !scan && a.remoteEnabled() { // scans go to a remote worker when one is installed
		if reg, _, err := a.store.RemoteWorkers(ctx); err == nil && reg > 0 {
			scan = true
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"google": a.googleEnabled(), "password": a.adminPasswordSet(),
		"required": a.authRequired(), "user": a.identify(r), "scan": scan, "admin": a.isAdmin(a.identify(r))})
}

func (a *App) googleLogin(w http.ResponseWriter, r *http.Request) {
	if !a.googleEnabled() {
		home(w, r, "unconfigured")
		return
	}
	state, nonce := randomToken(24), randomToken(24)
	q := url.Values{"client_id": {a.cfg.GoogleClientID}, "redirect_uri": {a.redirectURI(r)}, "response_type": {"code"},
		"scope": {"openid email profile"}, "state": {state}, "nonce": {nonce}, "prompt": {"select_account"}}
	a.setCookie(w, r, stateCookie, a.sign("state", map[string]any{"s": state, "n": nonce}, 10*time.Minute), 600)
	redirect(w, googleAuthURL+"?"+q.Encode())
}

func (a *App) googleCallback(w http.ResponseWriter, r *http.Request) {
	if !a.googleEnabled() {
		home(w, r, "unconfigured")
		return
	}
	fail := func(reason string) {
		a.clearCookie(w, r, stateCookie)
		home(w, r, reason)
	}
	q := r.URL.Query()
	if q.Get("error") != "" || q.Get("code") == "" {
		fail("cancelled")
		return
	}
	var saved map[string]any
	if c, err := r.Cookie(stateCookie); err == nil {
		saved = a.unsign("state", c.Value)
	}
	if saved == nil || q.Get("state") == "" || subtle.ConstantTimeCompare([]byte(q.Get("state")), []byte(str(saved["s"]))) != 1 {
		fail("expired")
		return
	}
	tokens, err := a.exchange(r.Context(), q.Get("code"), a.redirectURI(r))
	var claims map[string]any
	if err == nil {
		claims, err = a.readIDToken(str(tokens["id_token"]), str(saved["n"]))
	}
	if err != nil {
		log.Printf("google sign-in failed: %v", err)
		fail("failed")
		return
	}
	email := strings.ToLower(str(claims["email"]))
	if !emailAllowed(a.cfg.AllowedEmails, email) {
		log.Printf("sign-in refused for %s (not in ALLOWED_EMAILS)", email)
		fail("not_allowed")
		return
	}
	name := str(claims["name"])
	if name == "" {
		name = email
	}
	var picture any
	if p := str(claims["picture"]); strings.HasPrefix(p, "https://") {
		picture = p
	}
	ttl := time.Duration(a.cfg.SessionDays * float64(24*time.Hour))
	a.setCookie(w, r, sessionCookie, a.sign("session", map[string]any{"e": email, "n": name, "p": picture}, ttl), int(ttl.Seconds()))
	pic, _ := picture.(string)
	if err := a.store.SeenUser(r.Context(), email, name, pic, true); err != nil {
		log.Printf("sign-in not recorded: %v", err) // never blocks the sign-in itself
	}
	a.seen.Store(email, time.Now())
	a.clearCookie(w, r, stateCookie)
	redirect(w, "../../app")
}

func (a *App) logout(w http.ResponseWriter, r *http.Request) {
	a.clearCookie(w, r, sessionCookie)
	home(w, r, "")
}
