package main

// Client for the internal Python service: everything that needs the OCR pipeline or the Excel
// libraries (reading an example workbook, re-writing the output after a correction) lives there.

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"sync"
	"time"
)

// Meta is static information owned by the Python side (one source of truth for both services).
type Meta struct {
	Sources         map[string]string `json:"sources"`           // source id -> label
	DefaultTemplate map[string]any    `json:"default_template"`  // the original built-in template (id "default")
	Builtins        []map[string]any  `json:"builtin_templates"` // every built-in template; the first is the default choice
	AllowScan       *bool             `json:"allow_scan"`        // false: this deployment refuses scanned PDFs
}

type OCR struct {
	base, token string
	hc          *http.Client

	mu       sync.Mutex
	meta     *Meta
	health   string
	healthAt time.Time
}

func newOCR(cfg Config) *OCR {
	return &OCR{base: cfg.OCRURL, token: cfg.InternalToken, hc: &http.Client{Timeout: 120 * time.Second}}
}

func (o *OCR) do(ctx context.Context, method, path, contentType string, body io.Reader) (*http.Response, error) {
	req, err := http.NewRequestWithContext(ctx, method, o.base+path, body)
	if err != nil {
		return nil, err
	}
	if contentType != "" {
		req.Header.Set("Content-Type", contentType)
	}
	if o.token != "" {
		req.Header.Set("X-Internal-Token", o.token)
	}
	return o.hc.Do(req)
}

// call returns the response body, or an *apiError carrying the status and message to show.
func (o *OCR) call(ctx context.Context, method, path, contentType string, body io.Reader) ([]byte, error) {
	resp, err := o.do(ctx, method, path, contentType, body)
	if err != nil {
		return nil, &apiError{http.StatusServiceUnavailable, "Dịch vụ xử lý đang bận hoặc chưa sẵn sàng. Hãy thử lại sau ít phút."}
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(io.LimitReader(resp.Body, 64<<20))
	if resp.StatusCode >= 400 {
		var e struct {
			Detail any `json:"detail"`
		}
		msg := fmt.Sprintf("Lỗi %d", resp.StatusCode)
		if json.Unmarshal(raw, &e) == nil && e.Detail != nil {
			if s, ok := e.Detail.(string); ok {
				msg = s
			}
		}
		status := resp.StatusCode
		if status >= 500 {
			status = http.StatusBadGateway
		}
		return nil, &apiError{status, msg}
	}
	return raw, nil
}

func (o *OCR) Meta(ctx context.Context) (*Meta, error) {
	o.mu.Lock()
	m := o.meta
	o.mu.Unlock()
	if m != nil {
		return m, nil
	}
	raw, err := o.call(ctx, http.MethodGet, "/internal/meta", "", nil)
	if err != nil {
		return nil, err
	}
	m = &Meta{}
	if err := json.Unmarshal(raw, m); err != nil || len(m.Sources) == 0 {
		return nil, &apiError{http.StatusBadGateway, "Dịch vụ xử lý trả về dữ liệu không hợp lệ."}
	}
	o.mu.Lock()
	o.meta = m
	o.mu.Unlock()
	return m, nil
}

// Health is cached for a few seconds: /health is hit by probes.
func (o *OCR) Health(ctx context.Context) string {
	o.mu.Lock()
	defer o.mu.Unlock()
	if time.Since(o.healthAt) < 5*time.Second && o.health != "" {
		return o.health
	}
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	o.health = "ok"
	resp, err := o.do(ctx, http.MethodGet, "/health", "", nil)
	if err != nil {
		o.health = "error: không kết nối được"
	} else {
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			o.health = fmt.Sprintf("error: HTTP %d", resp.StatusCode)
		}
	}
	o.healthAt = time.Now()
	return o.health
}

// Wake tells the local OCR worker that a job is waiting (it sleeps without polling when idle).
func (o *OCR) Wake() {
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	if resp, err := o.do(ctx, http.MethodPost, "/internal/wake", "", nil); err == nil {
		resp.Body.Close()
	}
}

func (o *OCR) postJSON(ctx context.Context, path string, body []byte) ([]byte, error) {
	return o.call(ctx, http.MethodPost, path, "application/json", bytes.NewReader(body))
}

// Builtin returns the built-in template with this id (nil if it is not one).
func (m *Meta) Builtin(id string) map[string]any {
	for _, t := range m.Builtins {
		if t["id"] == id {
			return t
		}
	}
	if id == "default" && m.DefaultTemplate != nil {
		return m.DefaultTemplate
	}
	return nil
}

// BuiltinList is the built-in templates, the default choice first (older OCR services only know "default").
func (m *Meta) BuiltinList() []map[string]any {
	if len(m.Builtins) > 0 {
		return m.Builtins
	}
	return []map[string]any{m.DefaultTemplate}
}

// builtinID: ids that name a built-in template (never stored, never edited or deleted).
func builtinID(id string) bool { return id == "default" || id == "statement" }
