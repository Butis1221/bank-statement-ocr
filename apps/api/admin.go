package main

import (
	"bytes"
	"compress/gzip"
	"encoding/json"
	"io"
	"net/http"
	"sort"
	"time"
	"unicode/utf8"
)

// The Quản trị tab: who uses the app and how much. Only ADMIN_EMAILS (or the admin password) see it.
// Figures come from the sign-ins table and the jobs still in the history (HISTORY_DAYS); no file names
// and nothing from the statements themselves.

var vnTime = time.FixedZone("ICT", 7*3600)

type userUsage struct {
	Email        string   `json:"email"`
	Name         string   `json:"name"`
	Picture      string   `json:"picture"`
	FirstSeen    float64  `json:"first_seen"`
	LastSeen     float64  `json:"last_seen"`
	Logins       int      `json:"logins"`
	Jobs         int      `json:"jobs"`
	Done         int      `json:"done"`
	Failed       int      `json:"failed"`
	Pages        int      `json:"pages"`
	Transactions int      `json:"transactions"`
	Scans        int      `json:"scans"`
	Banks        []string `json:"banks"`
	LastJob      float64  `json:"last_job"`
}

type dayUsage struct {
	Day   string `json:"day"`
	Jobs  int    `json:"jobs"`
	Users int    `json:"users"`
}

func (a *App) adminUsage(w http.ResponseWriter, r *http.Request) {
	if !a.isAdmin(userOf(r)) {
		fail(w, http.StatusForbidden, "Chỉ quản trị viên xem được mục này.")
		return
	}
	users, err := a.store.Users(r.Context())
	if err != nil {
		failErr(w, err)
		return
	}
	jobs, err := a.store.JobsBrief(r.Context())
	if err != nil {
		failErr(w, err)
		return
	}
	now := time.Now().In(vnTime)
	nowS := float64(now.UnixNano()) / 1e9
	byEmail := map[string]*userUsage{}
	get := func(email string) *userUsage {
		if u, ok := byEmail[email]; ok {
			return u
		}
		u := &userUsage{Email: email, Banks: []string{}}
		byEmail[email] = u
		return u
	}
	for _, u := range users {
		x := get(u.Email)
		x.Name, x.Picture, x.FirstSeen, x.LastSeen, x.Logins = u.Name, u.Picture, u.FirstSeen, u.LastSeen, u.Logins
	}
	// the last 30 days, oldest first
	const nDays = 30
	days := make([]dayUsage, nDays)
	dayUsers := make([]map[string]bool, nDays)
	start := time.Date(now.Year(), now.Month(), now.Day(), 0, 0, 0, 0, vnTime).AddDate(0, 0, -(nDays - 1))
	for i := range days {
		days[i].Day = start.AddDate(0, 0, i).Format("2006-01-02")
		dayUsers[i] = map[string]bool{}
	}
	totals := map[string]int{}
	for _, j := range jobs {
		u := get(j.Owner)
		u.Jobs++
		switch j.State {
		case "done":
			u.Done++
		case "error":
			u.Failed++
		}
		var sum struct {
			Pages        int    `json:"pages"`
			Transactions int    `json:"transactions"`
			SourceType   string `json:"source_type"`
			Bank         string `json:"bank"`
		}
		if len(j.Summary) > 0 && json.Unmarshal(j.Summary, &sum) == nil {
			u.Pages += sum.Pages
			u.Transactions += sum.Transactions
			if sum.SourceType == "scan" || sum.SourceType == "mixed" {
				u.Scans++
			}
			if sum.Bank != "" && !contains(u.Banks, sum.Bank) {
				u.Banks = append(u.Banks, sum.Bank)
			}
		}
		if j.CreatedAt > u.LastJob {
			u.LastJob = j.CreatedAt
		}
		if u.LastSeen < j.CreatedAt {
			u.LastSeen = j.CreatedAt
		}
		if u.FirstSeen == 0 || j.CreatedAt < u.FirstSeen {
			u.FirstSeen = j.CreatedAt
		}
		age := nowS - j.CreatedAt
		if age < 30*86400 {
			totals["jobs_30d"]++
			totals["pages_30d"] += sum.Pages
			if j.State == "error" {
				totals["failed_30d"]++
			}
		}
		if age < 7*86400 {
			totals["jobs_7d"]++
		}
		t := time.Unix(0, int64(j.CreatedAt*1e9)).In(vnTime)
		if i := int(t.Sub(start).Hours() / 24); t.After(start) && i >= 0 && i < nDays {
			days[i].Jobs++
			dayUsers[i][j.Owner] = true
		}
	}
	for i := range days {
		days[i].Users = len(dayUsers[i])
	}
	if len(days) > 0 {
		totals["jobs_today"] = days[nDays-1].Jobs
	}
	out := make([]*userUsage, 0, len(byEmail))
	for _, u := range byEmail {
		out = append(out, u)
		totals["users"]++
		if nowS-u.LastSeen < 7*86400 {
			totals["active_7d"]++
		}
		if u.FirstSeen > 0 && nowS-u.FirstSeen < 7*86400 {
			totals["new_7d"]++
		}
	}
	sort.Slice(out, func(i, j int) bool { return out[i].LastSeen > out[j].LastSeen })
	w.Header().Set("Cache-Control", "no-store")
	writeJSON(w, http.StatusOK, map[string]any{"users": out, "days": days, "totals": totals,
		"history_days": a.cfg.HistoryDays, "now": nowS})
}

// ---------------------------------------------------------------- what went wrong lately
// Failed jobs, statements the reader itself judged badly read (it kept a masked layout: every word x's,
// every digit 9) and results a customer reported. Nothing of a statement is shown; the file name only
// when its owner reported the result.

type problem struct {
	ID           string   `json:"id"`
	Owner        string   `json:"owner"`
	Kind         string   `json:"kind"` // error | reported | badly_read
	State        string   `json:"state"`
	Error        string   `json:"error,omitempty"`
	Report       string   `json:"report,omitempty"`
	ReportedAt   float64  `json:"reported_at,omitempty"`
	Filename     string   `json:"filename,omitempty"`
	CreatedAt    float64  `json:"created_at"`
	Bank         string   `json:"bank,omitempty"`
	SourceType   string   `json:"source_type,omitempty"`
	Pages        int      `json:"pages"`
	Transactions int      `json:"transactions"`
	ReviewCells  int      `json:"review_cells"`
	FailedChecks []string `json:"failed_checks"`
	HasLayout    bool     `json:"has_layout"`
}

func (a *App) adminProblems(w http.ResponseWriter, r *http.Request) {
	if !a.isAdmin(userOf(r)) {
		fail(w, http.StatusForbidden, "Chỉ quản trị viên xem được mục này.")
		return
	}
	rows, err := a.store.Problems(r.Context(), nowSec()-30*86400)
	if err != nil {
		failErr(w, err)
		return
	}
	out := make([]problem, 0, len(rows))
	for _, p := range rows {
		x := problem{ID: p.ID, Owner: p.Owner, State: p.State, Error: p.Error, Report: p.Report, ReportedAt: p.ReportedAt,
			CreatedAt: p.CreatedAt, HasLayout: p.HasLayout, FailedChecks: []string{}}
		switch {
		case p.Report != "":
			x.Kind, x.Filename = "reported", p.Filename // the owner pointed at this file themselves
		case p.State == "error":
			x.Kind = "error"
		default:
			x.Kind = "badly_read"
		}
		var sum struct {
			Pages        int    `json:"pages"`
			Transactions int    `json:"transactions"`
			ReviewCells  int    `json:"review_cells"`
			SourceType   string `json:"source_type"`
			Bank         string `json:"bank"`
			Checks       []struct {
				Name string `json:"name"`
				OK   bool   `json:"ok"`
			} `json:"checks"`
		}
		if len(p.Summary) > 0 && json.Unmarshal(p.Summary, &sum) == nil {
			x.Pages, x.Transactions, x.ReviewCells, x.SourceType, x.Bank = sum.Pages, sum.Transactions, sum.ReviewCells, sum.SourceType, sum.Bank
			for _, c := range sum.Checks {
				if !c.OK {
					x.FailedChecks = append(x.FailedChecks, c.Name)
				}
			}
		}
		out = append(out, x)
	}
	w.Header().Set("Cache-Control", "no-store")
	writeJSON(w, http.StatusOK, map[string]any{"problems": out, "days": 30})
}

// adminLayout sends the masked layout of a badly read statement as a JSON file (to hand to whoever fixes
// the reader): positions of the text on the page, every word masked.
func (a *App) adminLayout(w http.ResponseWriter, r *http.Request) {
	if !a.isAdmin(userOf(r)) {
		fail(w, http.StatusForbidden, "Chỉ quản trị viên xem được mục này.")
		return
	}
	id := r.PathValue("id")
	if !jobIDRe.MatchString(id) {
		fail(w, http.StatusNotFound, "Không có bố cục cho tệp này")
		return
	}
	gz, err := a.store.JobLayout(r.Context(), id)
	if err != nil {
		failErr(w, err)
		return
	}
	if gz == nil {
		fail(w, http.StatusNotFound, "Không có bố cục cho tệp này")
		return
	}
	zr, err := gzip.NewReader(bytes.NewReader(gz))
	if err != nil {
		failErr(w, err)
		return
	}
	raw, err := io.ReadAll(io.LimitReader(zr, 64<<20))
	if err != nil {
		failErr(w, err)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Content-Disposition", `attachment; filename="bo-cuc-che-`+id[:8]+`.json"`)
	w.Header().Set("Cache-Control", "no-store")
	_, _ = w.Write(raw)
}

// reportJob: the owner of a result says it is wrong (with a note). The administrator sees it in Quản trị.
func (a *App) reportJob(w http.ResponseWriter, r *http.Request) {
	j, _, ok := a.ownedJob(w, r)
	if !ok {
		return
	}
	var body struct {
		Note string `json:"note"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 16<<10)).Decode(&body); err != nil {
		fail(w, http.StatusBadRequest, "Yêu cầu không hợp lệ")
		return
	}
	note := bytes.TrimSpace([]byte(body.Note))
	if len(note) == 0 {
		fail(w, http.StatusUnprocessableEntity, "Hãy ghi ngắn gọn kết quả sai ở đâu (ví dụ: thiếu dòng 5, sai diễn giải).")
		return
	}
	for len(note) > 1000 || !utf8.Valid(note) { // at most 1000 bytes, never half a character
		note = note[:len(note)-1]
	}
	if err := a.store.ReportJob(r.Context(), j.ID, string(note)); err != nil {
		failErr(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"reported": true})
}
