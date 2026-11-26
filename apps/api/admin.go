package main

import (
	"encoding/json"
	"net/http"
	"sort"
	"time"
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
