package main

// Remote OCR workers: a stronger machine (for example the owner's computer) takes jobs from the same
// Postgres queue, downloads the uploaded statement from here, OCRs it there and sends the result back.
// It cannot be reached directly (home network), so it opens a tunnel and registers a wake-up URL: this
// server calls it when a job is queued, and the worker does not have to poll the database all day
// (which would keep a scale-to-zero database awake).

import (
	"archive/tar"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"sync"
	"time"
)

// files a worker may send back, relative to the job directory
var resultFileRe = regexp.MustCompile(`^(result\.json|preview\.json|template\.json|template\.bin|output\.xlsx|output\.xls|pages/p[0-9]{2,4}\.jpg|crops/[A-Za-z0-9_\-]{1,80}\.png)$`)

const maxResultBytes = 400 << 20

func (a *App) workerAuth(w http.ResponseWriter, r *http.Request) bool {
	tok := strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")
	ok := false
	if tok != "" && a.cfg.WorkerToken != "" {
		ok = subtle.ConstantTimeCompare([]byte(tok), []byte(a.cfg.WorkerToken)) == 1
	}
	if tok != "" && !ok && a.cfg.WorkerTokenSHA256 != "" {
		sum := sha256.Sum256([]byte(tok))
		ok = subtle.ConstantTimeCompare([]byte(hex.EncodeToString(sum[:])), []byte(a.cfg.WorkerTokenSHA256)) == 1
	}
	if !ok {
		fail(w, http.StatusUnauthorized, "worker token required")
	}
	return ok
}

func (a *App) remoteEnabled() bool { return a.cfg.WorkerToken != "" || a.cfg.WorkerTokenSHA256 != "" }

// workerInput streams the uploaded PDF and the template snapshot of a job the worker has claimed.
func (a *App) workerInput(w http.ResponseWriter, r *http.Request) {
	if !a.workerAuth(w, r) {
		return
	}
	id := r.PathValue("id")
	state, _, err := a.store.JobInfo(r.Context(), id)
	if err != nil || !jobIDRe.MatchString(id) || state != "running" {
		fail(w, http.StatusNotFound, "no running job with this id")
		return
	}
	dir := filepath.Join(a.jobsDir(), id)
	photos := jobPhotos(dir) // photos not turned into input.pdf yet: the worker does it
	if _, err := os.Stat(filepath.Join(dir, "input.pdf")); err != nil && len(photos) == 0 {
		fail(w, http.StatusGone, "Không tìm thấy tệp đã tải lên (máy chủ đã khởi động lại). Hãy tải lên lại.")
		return
	}
	w.Header().Set("Content-Type", "application/x-tar")
	tw := tar.NewWriter(w)
	for _, name := range append([]string{"input.pdf", "template.json", "template.bin", "optimized.json", "photos.json"}, photos...) {
		if err := addFile(tw, dir, name); err != nil && !errors.Is(err, os.ErrNotExist) {
			log.Printf("worker input %s/%s: %v", id, name, err)
			return
		}
	}
	_ = tw.Close()
}

func addFile(tw *tar.Writer, dir, name string) error {
	f, err := os.Open(filepath.Join(dir, name))
	if err != nil {
		return err
	}
	defer f.Close()
	st, err := f.Stat()
	if err != nil {
		return err
	}
	if err := tw.WriteHeader(&tar.Header{Name: name, Mode: 0o644, Size: st.Size(), ModTime: st.ModTime()}); err != nil {
		return err
	}
	_, err = io.Copy(tw, f)
	return err
}

// workerResult receives the finished files (tar.gz) and puts them where the app serves them from.
// The job directory may be gone (this server restarted while the worker was busy): it is recreated.
func (a *App) workerResult(w http.ResponseWriter, r *http.Request) {
	if !a.workerAuth(w, r) {
		return
	}
	id := r.PathValue("id")
	state, _, err := a.store.JobInfo(r.Context(), id)
	if err != nil || !jobIDRe.MatchString(id) || state == "" {
		fail(w, http.StatusNotFound, "job not found")
		return
	}
	zr, err := gzip.NewReader(http.MaxBytesReader(w, r.Body, maxResultBytes))
	if err != nil {
		fail(w, http.StatusBadRequest, "expected tar.gz")
		return
	}
	tmp, err := os.MkdirTemp(a.jobsDir(), "."+id+"-")
	if err != nil {
		failErr(w, err)
		return
	}
	defer os.RemoveAll(tmp)
	tr := tar.NewReader(zr)
	var names []string
	for {
		h, err := tr.Next()
		if err == io.EOF {
			break
		}
		if err != nil {
			fail(w, http.StatusBadRequest, "bad archive: "+err.Error())
			return
		}
		if h.Typeflag == tar.TypeDir {
			continue
		}
		if h.Typeflag != tar.TypeReg || !resultFileRe.MatchString(h.Name) {
			fail(w, http.StatusBadRequest, fmt.Sprintf("unexpected file %q", h.Name))
			return
		}
		dst := filepath.Join(tmp, filepath.FromSlash(h.Name))
		_ = os.MkdirAll(filepath.Dir(dst), 0o755)
		f, err := os.Create(dst)
		if err != nil {
			failErr(w, err)
			return
		}
		_, err = io.Copy(f, tr)
		_ = f.Close()
		if err != nil {
			fail(w, http.StatusBadRequest, "bad archive: "+err.Error())
			return
		}
		names = append(names, h.Name)
	}
	if !contains(names, "result.json") || !contains(names, "preview.json") || !contains(names, "template.json") {
		fail(w, http.StatusBadRequest, "result.json, preview.json and template.json are required")
		return
	}
	dir := filepath.Join(a.jobsDir(), id)
	for _, n := range names {
		dst := filepath.Join(dir, filepath.FromSlash(n))
		_ = os.MkdirAll(filepath.Dir(dst), 0o755)
		if err := os.Rename(filepath.Join(tmp, filepath.FromSlash(n)), dst); err != nil {
			failErr(w, err)
			return
		}
	}
	_ = os.Remove(filepath.Join(dir, "input.pdf")) // processed elsewhere: the original is not kept here either
	for _, name := range jobPhotos(dir) {
		_ = os.Remove(filepath.Join(dir, name))
	}
	writeJSON(w, http.StatusOK, map[string]int{"files": len(names)})
}

func contains(xs []string, x string) bool {
	for _, v := range xs {
		if v == x {
			return true
		}
	}
	return false
}

// ------------------------------------------------------------------ waking remote workers

type waker struct {
	mu   sync.Mutex
	last time.Time
}

// wakeRemote tells every registered remote worker that there is work. Cheap and idempotent: a worker
// that is already busy just keeps going. At most once every few seconds.
func (a *App) wakeRemote(reason string) {
	if !a.remoteEnabled() {
		return
	}
	a.wake.mu.Lock()
	if time.Since(a.wake.last) < 3*time.Second {
		a.wake.mu.Unlock()
		return
	}
	a.wake.last = time.Now()
	a.wake.mu.Unlock()
	go func() {
		ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
		defer cancel()
		targets, err := a.store.WakeTargets(ctx)
		if err != nil {
			log.Printf("wake: %v", err)
			return
		}
		for _, t := range targets {
			req, _ := http.NewRequestWithContext(ctx, http.MethodPost, t.URL, strings.NewReader(reason))
			resp, err := a.httpc.Do(req)
			if err != nil {
				continue
			}
			resp.Body.Close()
			if resp.StatusCode == http.StatusOK || resp.StatusCode == http.StatusAccepted {
				_ = a.store.MarkWakeOK(ctx, t.ID)
			}
		}
	}()
}

// jobPhotos lists the photos of an upload still waiting to become input.pdf (photo_001.jpg, ...), in page order.
func jobPhotos(dir string) []string {
	matches, _ := filepath.Glob(filepath.Join(dir, "photo_[0-9][0-9][0-9].*"))
	names := make([]string, 0, len(matches))
	for _, m := range matches {
		names = append(names, filepath.Base(m))
	}
	sort.Strings(names)
	return names
}
