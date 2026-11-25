// Landing page: sign-in state, sign-in result notice, hero demo, reveal on scroll.
// Relative URLs everywhere: the app may be served under a path prefix.
document.documentElement.classList.add('js');
const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;

// ------------------------------------------------------------------ sign-in result (?auth=…)
const AUTH_MSG = {
  signin: 'Hãy đăng nhập để vào ứng dụng.',
  cancelled: 'Bạn đã huỷ đăng nhập.',
  expired: 'Phiên đăng nhập đã hết hạn. Hãy thử lại.',
  failed: 'Đăng nhập Google không thành công. Hãy thử lại sau.',
  not_allowed: 'Tài khoản Google này chưa được cấp quyền dùng ứng dụng.',
  unconfigured: 'Máy chủ này chưa cấu hình đăng nhập Google (GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET).',
};
function notice(text) {
  const n = document.getElementById('notice');
  n.textContent = text; n.hidden = false;
  setTimeout(() => { n.hidden = true; }, 9000);
}
const code = new URLSearchParams(location.search).get('auth');
if (code && AUTH_MSG[code]) {
  notice(AUTH_MSG[code]);
  history.replaceState(null, '', location.pathname + location.hash);
}

// ------------------------------------------------------------------ who is here
fetch('auth/status').then((r) => r.json()).then((s) => {
  const links = document.querySelectorAll('.js-signin');
  if (s.user || !s.required) {                       // signed in (or a local install without sign-in): go straight in
    links.forEach((a) => {
      a.href = 'app'; a.classList.add('signed');
      const label = a.querySelector('.js-signin-label') || a;
      label.textContent = a.dataset.short ? 'Vào ứng dụng' : 'Vào ứng dụng →';
    });
    return;
  }
  if (!s.google) {
    links.forEach((a) => a.addEventListener('click', (e) => { e.preventDefault(); notice(AUTH_MSG.unconfigured); }));
    if (s.password) document.querySelectorAll('.js-admin').forEach((el) => { el.hidden = false; });
  }
}).catch(() => { /* the buttons keep their default link */ });

// ------------------------------------------------------------------ hero demo (made-up data)
const ROWS = [
  ['01/10/2026', 'CTY TNHH AN PHAT TT HD 0931', 48500000, 312804150],
  ['03/10/2026', 'THANH TOAN TIEN DIEN T09', -12750000, 300054150],
  ['05/10/2026', 'PHI QUAN LY TAI KHOAN', -55000, 299999150],
  ['09/10/2026', 'CTY CP MINH LONG TT HD 0932', 126400000, 426399150],
  ['10/10/2026', 'CHI LUONG T09/2026', -87300000, 339099150],
  ['14/10/2026', 'NOP THUE GTGT QUY 3', -4620000, 334479150],
  ['17/10/2026', 'HOAN TIEN DON HANG 2291', 9180000, 343659150],
];
const REVIEW_ROW = 4;      // the stamp covers this balance on the "scan"
const money = (v) => Math.abs(v).toLocaleString('en-US');
const paperRows = document.getElementById('paperRows');
const sheetRows = document.getElementById('sheetRows');
const beam = document.getElementById('beam');
const state = document.getElementById('demoState');
const chips = [...document.querySelectorAll('#demoChecks .chip')];

paperRows.innerHTML = ROWS.map((r) => `<div><span>${r[0].slice(0, 5)}</span><span>${r[1]}</span><span>${money(r[2])}</span></div>`).join('');
const paperEls = [...paperRows.children];

function sheetRow(i) {
  const [d, desc, amt, bal] = ROWS[i];
  const tr = document.createElement('tr');
  tr.innerHTML = `<td>${i + 2}</td><td>${d}</td><td>${desc}</td>` +
    `<td class="r ${amt < 0 ? 'neg' : ''}">${amt < 0 ? '−' : ''}${money(amt)}</td>` +
    `<td class="r ${i === REVIEW_ROW ? 'rev' : ''}">${money(bal)}</td>`;
  return tr;
}
const wait = (ms) => new Promise((ok) => setTimeout(ok, ms));

function finalFrame() {
  sheetRows.replaceChildren(...ROWS.map((_, i) => sheetRow(i)));
  chips.forEach((c) => c.classList.add('show'));
  state.textContent = `XONG · ${ROWS.length} GIAO DỊCH`; state.classList.add('done');
}

async function play() {
  for (;;) {
    sheetRows.replaceChildren();
    chips.forEach((c) => c.classList.remove('show'));
    state.classList.remove('done'); state.textContent = 'ĐANG ĐỌC';
    beam.style.opacity = 1;
    for (let i = 0; i < ROWS.length; i++) {
      paperEls.forEach((el, j) => el.classList.toggle('on', j === i));
      beam.style.top = `${paperEls[i].offsetTop + paperEls[i].offsetHeight - 26}px`;
      await wait(430);
      sheetRows.appendChild(sheetRow(i));
      await wait(170);
    }
    paperEls.forEach((el) => el.classList.remove('on'));
    beam.style.opacity = 0;
    state.textContent = 'ĐANG KIỂM TRA SỐ DƯ';
    for (const c of chips) { await wait(260); c.classList.add('show'); }
    state.textContent = `XONG · ${ROWS.length} GIAO DỊCH`; state.classList.add('done');
    await wait(4200);
  }
}
if (reduced) finalFrame(); else play();

// ------------------------------------------------------------------ reveal on scroll
const targets = document.querySelectorAll('.reveal');
if (reduced || !('IntersectionObserver' in window)) {
  targets.forEach((el) => el.classList.add('in'));
} else {
  const io = new IntersectionObserver((entries) => entries.forEach((e) => {
    if (e.isIntersecting) { e.target.classList.add('in'); io.unobserve(e.target); }
  }), { rootMargin: '0px 0px -8% 0px', threshold: 0.08 });
  targets.forEach((el) => io.observe(el));
}
