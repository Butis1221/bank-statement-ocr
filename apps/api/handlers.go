package main

import (
	"bytes"
	"crypto/rand"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"mime"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
)

var (
	jobIDRe    = regexp.MustCompile(`^[0-9a-f]{32}$`)
	cropNameRe = regexp.MustCompile(`^[A-Za-z0-9_\-]+\.png$`)
	unsafeName = regexp.MustCompile(`[^\p{L}\p{N}_\-]+`)
	letterRe   = regexp.MustCompile(`^[A-Z]{1,3}$`)
)

func newHex(nBytes int) string {
	b := make([]byte, nBytes)
	if _, err := rand.Read(b); err != nil {
		panic(err)
	}
	return hex.EncodeToString(b)
}

// ------------------------------------------------------------------ templates

func templateJSON(t *Template) map[string]any {
	out := map[string]any{}
	for k, v := range t.Data {
		out[k] = v
	}
	out["id"], out["name"], out["filename"] = t.ID, t.Name, t.Filename
	return out
}

func (a *App) listTemplates(w http.ResponseWriter, r *http.Request) {
	meta, err := a.ocr.Meta(r.Context())
	if err != nil {
		failErr(w, err)
		return
	}
	out := []map[string]any{}
	for _, d := range meta.BuiltinList() {
		out = append(out, map[string]any{"id": d["id"], "name": d["name"], "format": d["format"], "mapping": d["mapping"],
			"description": d["description"], "builtin": true})
	}
	list, err := a.store.ListTemplates(r.Context(), ownerOf(r))
	if err != nil {
		writeJSON(w, http.StatusOK, map[string]any{"templates": out, "error": "Không kết nối được database template."})
		return
	}
	for _, t := range list {
		mapping := t.Data["mapping"]
		if mapping == nil {
			mapping = map[string]any{}
		}
		out = append(out, map[string]any{"id": t.ID, "name": t.Name, "filename": t.Filename, "created_at": t.CreatedAt,
			"updated_at": t.UpdatedAt, "format": t.Data["format"], "sheet": t.Data["sheet"], "mapping": mapping})
	}
	writeJSON(w, http.StatusOK, map[string]any{"templates": out, "storage": "postgres"})
}

func (a *App) templateSources(w http.ResponseWriter, r *http.Request) {
	meta, err := a.ocr.Meta(r.Context())
	if err != nil {
		failErr(w, err)
		return
	}
	writeJSON(w, http.StatusOK, meta.Sources)
}

const maxTemplateBytes = 25 << 20

// inspectTemplate: the example workbook is read by the Python side (xlrd / openpyxl).
func (a *App) inspectTemplate(w http.ResponseWriter, r *http.Request) {
	body := http.MaxBytesReader(w, r.Body, maxTemplateBytes)
	raw, err := a.ocr.call(r.Context(), http.MethodPost, "/internal/templates/inspect", r.Header.Get("Content-Type"), body)
	if err != nil {
		failErr(w, tooLarge(err, "File mẫu lớn hơn 25 MB"))
		return
	}
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	_, _ = w.Write(raw)
}

func tooLarge(err error, msg string) error {
	var mbe *http.MaxBytesError
	if errors.As(err, &mbe) {
		return &apiError{http.StatusRequestEntityTooLarge, msg}
	}
	return err
}

func (a *App) createTemplate(w http.ResponseWriter, r *http.Request) {
	body := http.MaxBytesReader(w, r.Body, maxTemplateBytes)
	raw, err := a.ocr.call(r.Context(), http.MethodPost, "/internal/templates/prepare", r.Header.Get("Content-Type"), body)
	if err != nil {
		failErr(w, tooLarge(err, "File mẫu lớn hơn 25 MB"))
		return
	}
	var p struct {
		Name     string         `json:"name"`
		Filename string         `json:"filename"`
		Template map[string]any `json:"template"`
		FileB64  *string        `json:"file_b64"`
	}
	if err := json.Unmarshal(raw, &p); err != nil || p.Template == nil {
		fail(w, http.StatusBadGateway, "Dịch vụ xử lý trả về dữ liệu không hợp lệ.")
		return
	}
	t := &Template{ID: newHex(6), Name: p.Name, Filename: p.Filename, Data: p.Template}
	if p.FileB64 != nil {
		if t.File, err = base64.StdEncoding.DecodeString(*p.FileB64); err != nil {
			fail(w, http.StatusBadGateway, "Dịch vụ xử lý trả về dữ liệu không hợp lệ.")
			return
		}
	}
	if err := a.store.CreateTemplate(r.Context(), ownerOf(r), t); err != nil {
		failErr(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"id": t.ID})
}

func (a *App) getTemplate(w http.ResponseWriter, r *http.Request) {
	id := r.PathValue("id")
	if builtinID(id) {
		meta, err := a.ocr.Meta(r.Context())
		if err != nil {
			failErr(w, err)
			return
		}
		b := meta.Builtin(id)
		if b == nil {
			fail(w, http.StatusNotFound, "Template không tồn tại")
			return
		}
		out := map[string]any{"builtin": true}
		for k, v := range b {
			out[k] = v
		}
		writeJSON(w, http.StatusOK, out)
		return
	}
	t, err := a.store.GetTemplate(r.Context(), id, ownerOf(r), false)
	if err != nil {
		failErr(w, err)
		return
	}
	if t == nil {
		fail(w, http.StatusNotFound, "Template không tồn tại")
		return
	}
	writeJSON(w, http.StatusOK, templateJSON(t))
}

func (a *App) updateTemplate(w http.ResponseWriter, r *http.Request) {
	id := r.PathValue("id")
	if builtinID(id) {
		fail(w, http.StatusBadRequest, "Không sửa được template có sẵn")
		return
	}
	var body struct {
		Name      *string            `json:"name"`
		Mapping   map[string]string  `json:"mapping"`
		Constants *map[string]string `json:"constants"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&body); err != nil {
		fail(w, http.StatusUnprocessableEntity, "Dữ liệu gửi lên không hợp lệ")
		return
	}
	data := map[string]any{}
	if body.Mapping != nil {
		meta, err := a.ocr.Meta(r.Context())
		if err != nil {
			failErr(w, err)
			return
		}
		mapping := map[string]any{}
		for k, v := range body.Mapping {
			k = strings.ToUpper(k)
			if _, ok := meta.Sources[v]; !ok || !letterRe.MatchString(k) {
				fail(w, http.StatusBadRequest, fmt.Sprintf("Mapping không hợp lệ: %s → %s", k, v))
				return
			}
			mapping[k] = v
		}
		if len(mapping) == 0 {
			fail(w, http.StatusBadRequest, "Mapping không hợp lệ: trống")
			return
		}
		data["mapping"] = mapping
	}
	if body.Constants != nil {
		data["constants"] = *body.Constants
	}
	name := ""
	if body.Name != nil {
		name = strings.TrimSpace(*body.Name)
	}
	ok, err := a.store.UpdateTemplate(r.Context(), id, ownerOf(r), name, data)
	if err != nil {
		failErr(w, err)
		return
	}
	if !ok {
		fail(w, http.StatusNotFound, "Template không tồn tại")
		return
	}
	t, err := a.store.GetTemplate(r.Context(), id, ownerOf(r), false)
	if err != nil || t == nil {
		failErr(w, errors.Join(err, errors.New("template vanished after update")))
		return
	}
	writeJSON(w, http.StatusOK, templateJSON(t))
}

func (a *App) deleteTemplate(w http.ResponseWriter, r *http.Request) {
	id := r.PathValue("id")
	if builtinID(id) {
		fail(w, http.StatusBadRequest, "Không xoá được template có sẵn")
		return
	}
	if err := a.store.DeleteTemplate(r.Context(), id, ownerOf(r)); err != nil {
		failErr(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"deleted": id})
}

// ------------------------------------------------------------------ jobs

// createJob streams the upload straight to disk (never the whole PDF in memory), snapshots the
// template next to it and puts a row in the queue. The OCR workers take it from there.
func (a *App) createJob(w http.ResponseWriter, r *http.Request) {
	ctx, owner := r.Context(), ownerOf(r)
	if a.cfg.MaxActiveJobs > 0 {
		if n, err := a.store.CountActive(ctx, owner); err == nil && n >= a.cfg.MaxActiveJobs {
			fail(w, http.StatusTooManyRequests, fmt.Sprintf("Bạn đang có %d tệp chờ xử lý. Hãy đợi xong rồi tải thêm.", n))
			return
		}
	}
	if a.cfg.MaxQueue > 0 {
		if q, _, err := a.store.QueueStats(ctx); err == nil && q >= a.cfg.MaxQueue {
			fail(w, http.StatusServiceUnavailable, "Hệ thống đang quá tải. Hãy thử lại sau ít phút.")
			return
		}
	}
	maxBytes := int64(a.cfg.MaxUploadMB) << 20
	tooBig := fmt.Sprintf("Tệp lớn hơn %d MB", a.cfg.MaxUploadMB)
	r.Body = http.MaxBytesReader(w, r.Body, maxBytes+(1<<20))
	mr, err := r.MultipartReader()
	if err != nil {
		fail(w, http.StatusBadRequest, "Yêu cầu không hợp lệ: cần multipart/form-data")
		return
	}
	id := newHex(16)
	dir := filepath.Join(a.jobsDir(), id)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		failErr(w, err)
		return
	}
	done := false
	defer func() {
		if !done {
			_ = os.RemoveAll(dir)
		}
	}()

	var filename, password, bank, templateID string
	gotFile, gotPDF, nPhotos, total := false, false, 0, int64(0)
	for {
		part, err := mr.NextPart()
		if err == io.EOF {
			break
		}
		if err != nil {
			failErr(w, tooLarge(err, tooBig))
			return
		}
		switch part.FormName() {
		case "file":
			// one PDF, or photos of the pages (one per page, in the order they come)
			head := make([]byte, 12)
			hn, _ := io.ReadFull(part, head)
			kind := sniffUpload(head[:hn])
			switch {
			case kind == "":
				fail(w, http.StatusBadRequest, "Tệp không phải PDF hay ảnh (JPG, PNG, HEIC, WebP)")
				return
			case kind == ".pdf" && (gotPDF || nPhotos > 0), kind != ".pdf" && gotPDF:
				fail(w, http.StatusBadRequest, "Gửi một tệp PDF, hoặc các ảnh chụp từng trang — không gửi lẫn hay nhiều PDF")
				return
			case kind != ".pdf" && nPhotos >= maxPhotos:
				fail(w, http.StatusBadRequest, fmt.Sprintf("Tối đa %d ảnh một lần", maxPhotos))
				return
			}
			name := "input.pdf.part"
			if kind == ".pdf" {
				gotPDF = true
			} else {
				nPhotos++
				name = fmt.Sprintf("photo_%03d%s", nPhotos, kind)
			}
			if filename == "" {
				filename = part.FileName()
			}
			f, err := os.Create(filepath.Join(dir, name))
			if err != nil {
				failErr(w, err)
				return
			}
			_, _ = f.Write(head[:hn])
			n, err := io.Copy(f, io.LimitReader(part, maxBytes-total-int64(hn)+1))
			_ = f.Close()
			if err != nil {
				failErr(w, tooLarge(err, tooBig))
				return
			}
			total += n + int64(hn)
			if total > maxBytes {
				fail(w, http.StatusRequestEntityTooLarge, tooBig)
				return
			}
			gotFile = true
		case "password", "bank", "template_id":
			raw, _ := io.ReadAll(io.LimitReader(part, 4096))
			switch part.FormName() {
			case "password":
				password = string(raw)
			case "bank":
				bank = strings.TrimSpace(string(raw))
			default:
				templateID = strings.TrimSpace(string(raw))
			}
		}
	}
	if !gotFile {
		fail(w, http.StatusUnprocessableEntity, "Chưa chọn tệp PDF hoặc ảnh")
		return
	}
	if nPhotos > 1 {
		filename = fmt.Sprintf("%s (+%d ảnh)", filename, nPhotos-1)
	}

	// snapshot of the template: later edits or deletion do not change this job's output
	var tpl map[string]any
	var tplFile []byte
	if templateID == "" || builtinID(templateID) {
		meta, err := a.ocr.Meta(ctx)
		if err != nil {
			failErr(w, err)
			return
		}
		if templateID == "" {
			tpl = meta.BuiltinList()[0] // no choice made: the first built-in (as on the statement)
		} else if tpl = meta.Builtin(templateID); tpl == nil {
			fail(w, http.StatusNotFound, "Template không tồn tại")
			return
		}
	} else {
		t, err := a.store.GetTemplate(ctx, templateID, owner, true)
		if err != nil {
			failErr(w, err)
			return
		}
		if t == nil {
			fail(w, http.StatusNotFound, "Template không tồn tại")
			return
		}
		tpl, tplFile = templateJSON(t), t.File
	}
	raw, _ := json.Marshal(tpl)
	if err := os.WriteFile(filepath.Join(dir, "template.json"), raw, 0o644); err != nil {
		failErr(w, err)
		return
	}
	if tplFile != nil {
		if err := os.WriteFile(filepath.Join(dir, "template.bin"), tplFile, 0o644); err != nil {
			failErr(w, err)
			return
		}
	}
	if gotPDF { // photos are turned into input.pdf by the OCR worker
		if err := os.Rename(filepath.Join(dir, "input.pdf.part"), filepath.Join(dir, "input.pdf")); err != nil {
			failErr(w, err)
			return
		}
	}
	job := &Job{ID: id, Owner: owner, Filename: filename, Template: str(tpl["name"]), CreatedAt: nowSec()}
	if err := a.store.CreateJob(ctx, job, password, bank); err != nil {
		failErr(w, err)
		return
	}
	done = true
	a.wakeRemote("new job")
	go a.ocr.Wake() // the local worker stops polling the queue when idle (lets the database sleep)
	writeJSON(w, http.StatusOK, map[string]string{"id": id})
}

// ownedJob returns the job only if it belongs to the caller: someone else's job looks like a missing one.
func (a *App) ownedJob(w http.ResponseWriter, r *http.Request) (*Job, string, bool) {
	id := r.PathValue("id")
	if jobIDRe.MatchString(id) {
		j, err := a.store.GetJob(r.Context(), id)
		if err != nil {
			failErr(w, err)
			return nil, "", false
		}
		if j != nil && j.Owner == ownerOf(r) {
			return j, filepath.Join(a.jobsDir(), id), true
		}
	}
	fail(w, http.StatusNotFound, "Job không tồn tại")
	return nil, "", false
}

func (a *App) jobJSON(r *http.Request, j *Job) map[string]any {
	out := map[string]any{"id": j.ID, "filename": j.Filename, "template": j.Template, "state": j.State, "stage": j.Stage,
		"progress": j.Progress, "message": j.Message, "created_at": j.CreatedAt, "updated_at": j.UpdatedAt}
	if j.Error != "" {
		out["error"] = j.Error
	}
	if j.Summary != nil {
		out["summary"] = j.Summary
	}
	if j.Report != "" {
		out["reported"] = true
	}
	if j.State == "done" {
		// page images are deleted after JOB_TTL_HOURS; the result itself stays in the history
		_, err := os.Stat(filepath.Join(a.jobsDir(), j.ID, "pages"))
		out["images"] = err == nil
	}
	return out
}

// notReady: the job is still running, or it finished but its result can no longer be rebuilt
// (processed before results were saved to the history, or deleted from it).
func notReady(w http.ResponseWriter, j *Job) {
	if j.State == "done" {
		fail(w, http.StatusGone, "Kết quả của tệp này không còn được lưu (tệp được xử lý trước khi có mục Lịch sử). "+
			"Hãy xoá mục này và tải sao kê lên lại.")
		return
	}
	fail(w, http.StatusConflict, "Tệp chưa xử lý xong")
}

// ensureJobFile makes sure a finished job's file is on disk, rebuilding it from the saved result
// when the files are gone (server restart on a host without a persistent disk, or expiry).
func (a *App) ensureJobFile(r *http.Request, j *Job, path string) bool {
	exists := func() bool {
		st, err := os.Stat(path)
		return err == nil && !st.IsDir()
	}
	if exists() {
		return true
	}
	if j.State != "done" {
		return false
	}
	if _, err := a.ocr.postJSON(r.Context(), "/internal/jobs/"+j.ID+"/restore", []byte("{}")); err != nil {
		return false
	}
	return exists()
}

func (a *App) getJob(w http.ResponseWriter, r *http.Request) {
	j, _, ok := a.ownedJob(w, r)
	if !ok {
		return
	}
	out := a.jobJSON(r, j)
	if j.State == "queued" {
		if n, err := a.store.QueueAhead(r.Context(), j.CreatedAt); err == nil {
			out["queue_ahead"] = n // how many uploads are in front of this one
		}
		if j.Needs == "scan" {
			out["needs"] = "scan"
			if _, awake, err := a.store.RemoteWorkers(r.Context()); err == nil {
				out["scan_worker_on"] = awake > 0
			}
		}
	}
	w.Header().Set("Cache-Control", "no-store")
	writeJSON(w, http.StatusOK, out)
}

// listJobs is the account's history: newest first, ?limit=, ?before=<created_at> to page, ?q= file name.
func (a *App) listJobs(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	limit, _ := strconv.Atoi(q.Get("limit"))
	if limit <= 0 || limit > 100 {
		limit = 20
	}
	before, _ := strconv.ParseFloat(q.Get("before"), 64)
	jobs, err := a.store.ListJobs(r.Context(), ownerOf(r), limit+1, before, strings.TrimSpace(q.Get("q")))
	if err != nil {
		failErr(w, err)
		return
	}
	more := len(jobs) > limit
	if more {
		jobs = jobs[:limit]
	}
	out := make([]map[string]any, 0, len(jobs))
	for i := range jobs {
		j := &jobs[i]
		item := map[string]any{"id": j.ID, "filename": j.Filename, "template": j.Template, "state": j.State,
			"progress": j.Progress, "created_at": j.CreatedAt}
		if j.Error != "" {
			item["error"] = j.Error
		}
		var s struct {
			Transactions *int    `json:"transactions"`
			ReviewCells  *int    `json:"review_cells"`
			Bank         *string `json:"bank"`
			AccountNo    *string `json:"account_no"`
			PeriodFrom   *string `json:"period_from"`
			PeriodTo     *string `json:"period_to"`
			Pages        *int    `json:"pages"`
		}
		if j.Summary != nil && json.Unmarshal(j.Summary, &s) == nil {
			item["transactions"], item["review_cells"], item["pages"] = s.Transactions, s.ReviewCells, s.Pages
			item["bank"], item["account_no"], item["period_from"], item["period_to"] = s.Bank, s.AccountNo, s.PeriodFrom, s.PeriodTo
		}
		out = append(out, item)
	}
	w.Header().Set("Cache-Control", "no-store")
	writeJSON(w, http.StatusOK, map[string]any{"jobs": out, "has_more": more, "ttl_hours": a.cfg.JobTTLHours,
		"history_days": a.cfg.HistoryDays, "max_upload_mb": a.cfg.MaxUploadMB, "max_active": a.cfg.MaxActiveJobs})
}

func (a *App) deleteJob(w http.ResponseWriter, r *http.Request) {
	j, dir, ok := a.ownedJob(w, r)
	if !ok {
		return
	}
	_ = os.RemoveAll(dir)
	if err := a.store.DeleteJob(r.Context(), j.ID); err != nil {
		failErr(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"deleted": j.ID})
}

func serveJobFile(w http.ResponseWriter, r *http.Request, path, cache string) bool {
	if st, err := os.Stat(path); err != nil || st.IsDir() {
		return false
	}
	w.Header().Set("Cache-Control", cache)
	http.ServeFile(w, r, path)
	return true
}

// jobFile serves a JSON file the worker wrote (result.json, preview.json).
func (a *App) jobFile(name string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		j, dir, ok := a.ownedJob(w, r)
		if !ok {
			return
		}
		if !a.ensureJobFile(r, j, filepath.Join(dir, name)) || !serveJobFile(w, r, filepath.Join(dir, name), "no-store") {
			notReady(w, j)
		}
	}
}

func (a *App) jobOutput(w http.ResponseWriter, r *http.Request) {
	j, dir, ok := a.ownedJob(w, r)
	if !ok {
		return
	}
	var tpl struct {
		Name   string `json:"name"`
		Format string `json:"format"`
	}
	a.ensureJobFile(r, j, filepath.Join(dir, "result.json")) // brings template.json and the output back too
	raw, _ := os.ReadFile(filepath.Join(dir, "template.json"))
	_ = json.Unmarshal(raw, &tpl)
	if tpl.Format != "xls" {
		tpl.Format = "xlsx"
	}
	path := filepath.Join(dir, "output."+tpl.Format)
	if st, err := os.Stat(path); err != nil || st.IsDir() {
		notReady(w, j)
		return
	}
	stem := strings.TrimSuffix(filepath.Base(j.Filename), filepath.Ext(j.Filename))
	if stem == "" || stem == "." {
		stem = "saoke"
	}
	tname := []rune(unsafeName.ReplaceAllString(tpl.Name, "_"))
	if len(tname) == 0 {
		tname = []rune("output")
	}
	if len(tname) > 40 {
		tname = tname[:40]
	}
	ctype := "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
	if tpl.Format == "xls" {
		ctype = "application/vnd.ms-excel"
	}
	name := fmt.Sprintf("%s__%s.%s", stem, string(tname), tpl.Format)
	w.Header().Set("Content-Type", ctype)
	w.Header().Set("Content-Disposition", mime.FormatMediaType("attachment", map[string]string{"filename": name}))
	w.Header().Set("Cache-Control", "no-store")
	http.ServeFile(w, r, path)
}

func (a *App) jobCrop(w http.ResponseWriter, r *http.Request) {
	_, dir, ok := a.ownedJob(w, r)
	if !ok {
		return
	}
	name := r.PathValue("name")
	if !cropNameRe.MatchString(name) || !serveJobFile(w, r, filepath.Join(dir, "crops", name), "private, max-age=3600") {
		http.NotFound(w, r)
	}
}

func (a *App) jobPage(w http.ResponseWriter, r *http.Request) {
	_, dir, ok := a.ownedJob(w, r)
	if !ok {
		return
	}
	n, err := strconv.Atoi(r.PathValue("page"))
	if err != nil || n < 0 || n > 9999 || !serveJobFile(w, r, filepath.Join(dir, "pages", fmt.Sprintf("p%02d.jpg", n)), "private, max-age=3600") {
		http.NotFound(w, r)
	}
}

// jobCorrections: the worker side re-checks the balances and rewrites the output file.
func (a *App) jobCorrections(w http.ResponseWriter, r *http.Request) {
	j, _, ok := a.ownedJob(w, r)
	if !ok {
		return
	}
	body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 1<<20))
	if err != nil || !json.Valid(body) {
		fail(w, http.StatusUnprocessableEntity, "Dữ liệu gửi lên không hợp lệ")
		return
	}
	a.ensureJobFile(r, j, filepath.Join(a.jobsDir(), j.ID, "result.json"))
	summary, err := a.ocr.postJSON(r.Context(), "/internal/jobs/"+j.ID+"/corrections", body)
	if err != nil {
		failErr(w, err)
		return
	}
	summary = bytes.TrimSpace(summary)
	if err := a.store.SetSummary(r.Context(), j.ID, summary); err != nil {
		failErr(w, err)
		return
	}
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	_, _ = w.Write(summary)
}

// maxPhotos: pages that can come as photos in one upload.
const maxPhotos = 60

// sniffUpload names what an upload is from its first bytes: ".pdf", an image extension, or "" (refused).
func sniffUpload(h []byte) string {
	switch {
	case bytes.HasPrefix(h, []byte("%PDF")):
		return ".pdf"
	case bytes.HasPrefix(h, []byte{0xFF, 0xD8, 0xFF}):
		return ".jpg"
	case bytes.HasPrefix(h, []byte{0x89, 'P', 'N', 'G'}):
		return ".png"
	case len(h) >= 12 && string(h[:4]) == "RIFF" && string(h[8:12]) == "WEBP":
		return ".webp"
	case len(h) >= 12 && string(h[4:8]) == "ftyp":
		switch string(h[8:12]) {
		case "heic", "heix", "hevc", "hevx", "heim", "heis", "mif1", "msf1":
			return ".heic"
		case "avif", "avis":
			return ".avif"
		}
	case bytes.HasPrefix(h, []byte("II*\x00")), bytes.HasPrefix(h, []byte("MM\x00*")):
		return ".tif"
	case bytes.HasPrefix(h, []byte("BM")):
		return ".bmp"
	}
	return ""
}
