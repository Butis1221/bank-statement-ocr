const jobId = location.pathname.split('/').pop();
const api = (p) => `/api/jobs/${jobId}${p || ''}`;
const $ = (id) => document.getElementById(id);
const CELL_VI = { booking_date: 'Ngày GD', value_date: 'Ngày HL', time: 'Giờ GD', txn_id: 'Số GD',
  description: 'Diễn giải', debit: 'Số tiền rút', credit: 'Số tiền gửi', balance: 'Số dư' };
const STATUS_VI = { OK: 'OK', FIXED: 'Đã sửa (OCR lần 2)', REVIEW: 'Cần kiểm tra', CONFIRMED: 'Đã xác nhận' };
const MONEY = new Set(['debit', 'credit', 'balance']);
const PREVIEW_SCALE = 0.5; // page JPEGs are rendered at half resolution
let result = null;

const fmt = (v) => (v === null || v === undefined || v === '') ? '' : Number(v).toLocaleString('en-US');
const fdate = (d) => d ? d.split('-').reverse().join('/') : '';
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

function cellValue(t, cell) {
  if (cell === 'time') return t.booking_time || '';
  if (cell === 'booking_date' || cell === 'value_date') return fdate(t[cell]);
  if (MONEY.has(cell)) return fmt(t[cell]);
  return t[cell] ?? '';
}

async function poll() {
  const st = await (await fetch(api())).json();
  $('title').textContent = st.filename || 'Sao kê';
  $('pbar').style.width = `${Math.round((st.progress || 0) * 100)}%`;
  $('pmsg').textContent = st.state === 'error' ? `Lỗi: ${st.error}` : (st.message || st.state);
  if (st.state === 'done') { $('progress').hidden = true; return load(); }
  if (st.state !== 'error') setTimeout(poll, 2000);
}

async function load() {
  result = await (await fetch(api('/result'))).json();
  const r = result;
  $('meta').textContent = [r.bank, r.account_no && `TK ${r.account_no}`, r.account_holder,
    r.period_from && `${fdate(r.period_from)} – ${fdate(r.period_to)}`, `${r.pages} trang`,
    { scan: 'PDF scan', text: 'PDF văn bản', mixed: 'PDF hỗn hợp' }[r.source_type], r.engine,
    `${r.timings.total}s`].filter(Boolean).join(' · ');
  $('dl').href = api('/excel'); $('dl').hidden = false;
  renderChecks(); renderCards(); renderTable();
}

function renderChecks() {
  $('checks').hidden = false;
  $('checklist').innerHTML = result.reconciliation.checks.map((c) =>
    `<li><span class="tag ${c.ok ? 'ok' : 'no'}">${c.ok ? 'Đạt' : 'Chưa đạt'}</span><b>${esc(c.name)}</b><span class="muted">${esc(c.detail)}</span></li>`).join('');
}

function renderCards() {
  const items = [];
  for (const t of result.transactions) for (const cell of t.review_cells) items.push([t, cell]);
  $('review').hidden = items.length === 0;
  $('rcount').textContent = items.length;
  $('cards').innerHTML = items.map(([t, cell]) => {
    const raw = t.ocr_raw[`${cell}_text`] ?? t.ocr_raw[cell];
    const sug = t.suggestions[cell];
    return `<div class="rc" id="rc-${t.stt}-${cell}">
      <div><b>Dòng ${t.stt}</b> · ${CELL_VI[cell] || cell} · trang ${t.page}
        <span class="muted small">· OCR lần 1: ${raw === null || raw === undefined ? '(không đọc được)' : esc(raw)}</span></div>
      <img src="${api(`/crops/${t.stt}_${cell}.png`)}" alt="Ảnh gốc" onclick="showCell(${t.stt}, '${cell}')"
           onerror="this.replaceWith(Object.assign(document.createElement('div'),{className:'muted small',textContent:'(không có ảnh cắt)'}))">
      <div class="row">
        <input value="${esc(cellValue(t, cell))}" data-stt="${t.stt}" data-cell="${cell}" placeholder="${MONEY.has(cell) ? '1,234,567' : ''}">
        <button onclick="confirmCell(${t.stt}, '${cell}')">Xác nhận</button>
      </div>
      ${sug !== undefined && sug !== null ? `<div class="note">Giá trị đang điền là đề xuất: ${fmt(sug)}</div>` : ''}
      <div class="note">${esc(t.notes.join(' '))}</div>
    </div>`;
  }).join('');
}

const DEFAULT_COLUMNS = [['stt', 'STT'], ['booking_date', 'Ngày GD'], ['booking_time', 'Giờ'], ['value_date', 'Ngày HL'],
  ['txn_id', 'Số GD'], ['description', 'Diễn giải'], ['debit', 'Rút'], ['credit', 'Gửi'], ['balance', 'Số dư']];

function renderTable() {
  $('table').hidden = false;
  const cols = (result.columns && result.columns.length) ? result.columns : DEFAULT_COLUMNS;
  $('tx').querySelector('thead').innerHTML = '<tr>' + cols.map(([f, h]) =>
    `<th class="${MONEY.has(f) ? 'r' : ''}">${esc(h)}</th>`).join('') + '<th>Trạng thái</th></tr>';
  const f = $('filter').value; const q = $('q').value.trim().toLowerCase();
  const rows = result.transactions.filter((t) => (!f || t.status === f) &&
    (!q || `${t.txn_id} ${t.description} ${t.debit ?? ''} ${t.credit ?? ''} ${t.balance ?? ''} ${Object.values(t.extra || {}).join(' ')}`
      .toLowerCase().includes(q.replace(/,/g, ''))));
  const cls = (t, c) => t.review_cells.includes(c) ? 'rev' : t.confirmed_cells.includes(c) ? 'conf' : t.fixed_cells.includes(c) ? 'fix' : '';
  const val = (t, f) => {
    if (f.startsWith('extra.')) return esc((t.extra || {})[f.slice(6)] || '');
    if (MONEY.has(f)) return fmt(t[f]);
    if (f === 'booking_date' || f === 'value_date') return fdate(t[f]);
    return esc(t[f] ?? '');
  };
  $('tx').querySelector('tbody').innerHTML = rows.map((t) => `<tr onclick="showCell(${t.stt}, 'balance')">` +
    cols.map(([f]) => { const c = f === 'booking_time' ? 'time' : f;
      return `<td class="${MONEY.has(f) ? 'r ' : ''}${cls(t, c)}">${val(t, f)}</td>`; }).join('') +
    `<td>${STATUS_VI[t.status]}</td></tr>`).join('');
}

function showCell(stt, cell) {
  const t = result.transactions[stt - 1];
  const b = t.cells[cell] || t.cells.balance;
  if (!b) return;
  $('pv-title').textContent = `Dòng ${stt} · ${CELL_VI[cell] || cell} · trang ${b.page}`;
  const img = $('pv-img');
  img.onload = () => {
    const box = $('pv-box'); const pad = 6;
    Object.assign(box.style, {
      left: `${b.x0 * PREVIEW_SCALE - pad}px`, top: `${b.y0 * PREVIEW_SCALE - pad}px`,
      width: `${(b.x1 - b.x0) * PREVIEW_SCALE + 2 * pad}px`, height: `${(b.y1 - b.y0) * PREVIEW_SCALE + 2 * pad}px`,
    });
    box.scrollIntoView({ block: 'center', inline: 'center' });
  };
  img.src = api(`/pages/${b.page}`);
  $('pageview').showModal();
}

async function confirmCell(stt, cell) {
  const input = document.querySelector(`input[data-stt="${stt}"][data-cell="${cell}"]`);
  let value = input.value.trim();
  if (MONEY.has(cell)) value = value.replace(/[^\d]/g, '');
  if (cell === 'booking_date' || cell === 'value_date') {
    if (!/^\d{2}\/\d{2}\/\d{4}$/.test(value)) { alert('Ngày theo dạng dd/mm/yyyy'); return; }
  }
  const r = await fetch(api('/corrections'), { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ corrections: [{ stt, cell, value }] }) });
  if (!r.ok) { alert('Không lưu được'); return; }
  result = await (await fetch(api('/result'))).json();
  renderChecks(); renderCards(); renderTable();
}

$('filter').onchange = renderTable;
$('q').oninput = renderTable;
$('del').onclick = async () => {
  if (!confirm('Xóa tệp và kết quả khỏi máy chủ?')) return;
  await fetch(api(), { method: 'DELETE' }); location.href = '/';
};
poll();
