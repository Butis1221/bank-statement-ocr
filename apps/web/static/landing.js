// Landing page: sign-in state, sign-in result notice, and the statement being read into the sheet.
// Relative URLs everywhere: the app may be served under a path prefix.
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

// ------------------------------------------------------------------ who is here, what this server can do
fetch('auth/status').then((r) => r.json()).then((s) => {
  document.documentElement.classList.toggle('no-scan', s.scan === false);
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

// ------------------------------------------------------------------ the statement (made-up data)
const ROWS = [
  ['01/10/2026', 'CTY TNHH AN PHAT TT HD 0931', 48500000, 312804150],
  ['03/10/2026', 'THANH TOAN TIEN DIEN T09', -12750000, 300054150],
  ['05/10/2026', 'PHI QUAN LY TAI KHOAN', -55000, 299999150],
  ['09/10/2026', 'CTY CP MINH LONG TT HD 0932', 126400000, 426399150],
  ['10/10/2026', 'CHI LUONG T09/2026', -87300000, 339099150],
  ['14/10/2026', 'NOP THUE GTGT QUY 3', -4620000, 334479150],
  ['17/10/2026', 'HOAN TIEN DON HANG 2291', 9180000, 343659150],
];
const REVIEW_ROW = 4;      // the stamp sits on this balance
const money = (v) => Math.abs(v).toLocaleString('en-US');
const $ = (id) => document.getElementById(id);
const paperRows = $('paperRows'), sheetRows = $('sheetRows'), beam = $('beam'), state = $('demoState'), fx = $('demoFx');
const checks = [...document.querySelectorAll('#demoChecks i')];

paperRows.innerHTML = ROWS.map((r) => `<div><span>${r[0].slice(0, 5)}</span><span>${r[1]}</span>` +
  `<span>${r[2] < 0 ? '−' : '+'}${money(r[2])}</span><span>${money(r[3])}</span></div>`).join('');
const paperEls = [...paperRows.children];
// put the stamp where it hides the balance of the row the sheet will flag
const stamp = document.querySelector('.stamp');
const flagged = paperEls[REVIEW_ROW];
// (offsetTop of a row is already measured from the page: the page is the positioned ancestor)
stamp.style.top = `${flagged.offsetTop + flagged.offsetHeight / 2 - 42}px`;

function sheetRow(i) {
  const [d, desc, amt, bal] = ROWS[i];
  const tr = document.createElement('tr');
  tr.innerHTML = `<td>${i + 2}</td><td>${d}</td><td>${desc}</td>` +
    `<td class="r ${amt < 0 ? 'neg' : ''}">${amt < 0 ? '−' : ''}${money(amt)}</td>` +
    `<td class="r ${i === REVIEW_ROW ? 'rev' : ''}">${money(bal)}</td>`;
  return tr;
}
const wait = (ms) => new Promise((ok) => setTimeout(ok, ms));
const done = () => { state.textContent = `Xong · ${ROWS.length} giao dịch`; state.classList.add('done'); };

async function play() {
  for (;;) {
    sheetRows.replaceChildren();
    checks.forEach((c) => c.classList.remove('show'));
    state.classList.remove('done'); state.textContent = 'Đang đọc';
    beam.style.opacity = 1;
    for (let i = 0; i < ROWS.length; i++) {
      paperEls.forEach((el, j) => el.classList.toggle('on', j === i));
      beam.style.top = `${paperEls[i].offsetTop + paperEls[i].offsetHeight}px`;
      await wait(520);
      sheetRows.appendChild(sheetRow(i));
      fx.textContent = `=D${i + 1}+C${i + 2}`;
      await wait(220);
    }
    paperEls.forEach((el) => el.classList.remove('on'));
    beam.style.opacity = 0;
    state.textContent = 'Đang kiểm tra số dư';
    for (const c of checks) { await wait(280); c.classList.add('show'); }
    done();
    await wait(5200);
  }
}
if (reduced) {
  sheetRows.replaceChildren(...ROWS.map((_, i) => sheetRow(i)));
  checks.forEach((c) => c.classList.add('show'));
  done();
} else {
  play();
}

// ------------------------------------------------------------------ the page is an object: it turns a little with the pointer and the scroll
const world = $('world'), stage = $('stage');
if (!reduced && world) {
  const base = { rx: 55, rz: -31 };
  const target = { rx: base.rx, rz: base.rz }, now = { rx: base.rx, rz: base.rz };
  let px = 0, py = 0, raf = 0;
  const aim = () => {
    const s = Math.min(1, Math.max(0, scrollY / 700));
    target.rx = base.rx - py * 5 - s * 9;            // scrolling stands the page up a little
    target.rz = base.rz + px * 7 + s * 8;
    if (!raf) raf = requestAnimationFrame(step);
  };
  function step() {
    now.rx += (target.rx - now.rx) * 0.09;
    now.rz += (target.rz - now.rz) * 0.09;
    world.style.setProperty('--rx', now.rx.toFixed(2));
    world.style.setProperty('--rz', now.rz.toFixed(2));
    raf = Math.abs(target.rx - now.rx) + Math.abs(target.rz - now.rz) > 0.02 ? requestAnimationFrame(step) : 0;
  }
  if (matchMedia('(hover: hover)').matches) {
    stage.addEventListener('pointermove', (e) => {
      const r = stage.getBoundingClientRect();
      px = (e.clientX - r.left) / r.width - 0.5; py = (e.clientY - r.top) / r.height - 0.5;
      aim();
    });
    stage.addEventListener('pointerleave', () => { px = 0; py = 0; aim(); });
  }
  addEventListener('scroll', aim, { passive: true });
}
