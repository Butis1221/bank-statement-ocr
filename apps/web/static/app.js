// Relative URLs everywhere: the app may be served under a path prefix (e.g. a Hugging Face Space).
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const fmt = (v) => (v === null || v === undefined || v === '') ? '' : Number(v).toLocaleString('en-US');
// Money: a statement in a currency with cents (USD, EUR…) says so with result.decimals = 2; its amounts are then
// whole cents in the result, and units of the currency in the output table.
const DEC = () => (result && result.decimals) || 0;
const fmtMoney = (v) => (v === null || v === undefined || v === '') ? ''
  : Number(v).toLocaleString('en-US', { minimumFractionDigits: DEC(), maximumFractionDigits: DEC() });
const fmtMinor = (v) => (v === null || v === undefined || v === '') ? '' : fmtMoney(Number(v) / 10 ** DEC());
const fdate = (d) => d ? d.split('-').reverse().join('/') : '';
const MONEY = new Set(['debit', 'credit', 'balance', 'amount', 'signed_amount']);
const CELL_VI = { booking_date: 'Ngày GD', value_date: 'Ngày HL', time: 'Giờ GD', txn_id: 'Số GD',
  description: 'Diễn giải', debit: 'Số tiền rút', credit: 'Số tiền gửi', balance: 'Số dư' };
const PREVIEW_SCALE = 0.5;
let SOURCES = {};
// storage can be blocked inside an iframe (e.g. a Hugging Face Space): never let it break the app
const LS = {
  get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : v; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* ignore */ } },
};
let jobId = null, result = null, preview = null;

async function api(path, opts) {
  const r = await fetch(path, opts);
  if (r.status === 401) { location.href = './?auth=signin'; throw new Error('Phiên đăng nhập đã hết hạn'); }
  const ct = r.headers.get('content-type') || '';
  const body = ct.includes('json') ? await r.json() : null;
  if (!r.ok) throw new Error((body && body.detail) || `Lỗi ${r.status}`);
  return body;
}

// ------------------------------------------------------------------ dropdown drawn by the page
// The native <select> stays in the form (hidden) and keeps the value; call sel.fsSync() after changing it from code.
function fancySelect(sel) {
  const wrap = Object.assign(document.createElement('div'), { className: 'fs' });
  const btn = Object.assign(document.createElement('button'), { type: 'button', className: 'fs-btn' });
  const list = Object.assign(document.createElement('ul'), { className: 'fs-list', hidden: true });
  btn.setAttribute('aria-haspopup', 'listbox'); list.setAttribute('role', 'listbox');
  sel.parentNode.insertBefore(wrap, sel);
  wrap.append(btn, sel, list);
  let active = -1;
  const items = () => [...list.children];
  const setActive = (i) => {
    active = Math.max(0, Math.min(i, sel.options.length - 1));
    items().forEach((li, j) => li.classList.toggle('active', j === active));
    if (items()[active]) items()[active].scrollIntoView({ block: 'nearest' });
  };
  const close = () => { list.hidden = true; wrap.classList.remove('open'); btn.setAttribute('aria-expanded', 'false'); };
  const open = () => { list.hidden = false; wrap.classList.add('open'); btn.setAttribute('aria-expanded', 'true'); setActive(sel.selectedIndex); };
  const choose = (i) => {
    if (i !== sel.selectedIndex) { sel.selectedIndex = i; sel.dispatchEvent(new Event('change', { bubbles: true })); }
    sel.fsSync(); close(); btn.focus();
  };
  sel.fsSync = () => {
    const cur = sel.options[sel.selectedIndex];
    btn.innerHTML = `<span>${esc(cur ? cur.textContent : '')}</span>`;
    list.innerHTML = [...sel.options].map((o, i) =>
      `<li role="option" aria-selected="${i === sel.selectedIndex}" title="${esc(o.textContent)}"><span>${esc(o.textContent)}</span></li>`).join('');
  };
  btn.onclick = () => (list.hidden ? open() : close());
  list.onclick = (e) => {
    e.preventDefault();                                   // the field sits in a <label>: do not re-click the button
    const li = e.target.closest('li');
    if (li) choose(items().indexOf(li));
  };
  list.onmousemove = (e) => { const li = e.target.closest('li'); if (li) setActive(items().indexOf(li)); };
  wrap.onkeydown = (e) => {
    if (e.key === 'Escape') { if (!list.hidden) { close(); e.stopPropagation(); } return; }
    if (!['ArrowDown', 'ArrowUp', 'Enter', ' ', 'Home', 'End'].includes(e.key)) return;
    e.preventDefault();
    if (list.hidden) return open();
    if (e.key === 'Enter' || e.key === ' ') return choose(active);
    setActive(e.key === 'Home' ? 0 : e.key === 'End' ? sel.options.length - 1 : active + (e.key === 'ArrowDown' ? 1 : -1));
  };
  document.addEventListener('click', (e) => { if (!wrap.contains(e.target)) close(); });
  sel.fsSync();
}
fancySelect($('tplSelect'));

// ------------------------------------------------------------------ confirmation dialog (every delete asks first)
// askConfirm({title, body, item, ok}) -> Promise<boolean>. Esc, the Huỷ button or a click outside cancel;
// focus starts on Huỷ so Enter never deletes by accident.
function askConfirm({ title, body, item = '', ok = 'Xoá' }) {
  const dlg = $('confirmDlg');
  $('cfTitle').textContent = title; $('cfBody').textContent = body;
  $('cfItem').textContent = item; $('cfItem').hidden = !item;
  $('cfOk').textContent = ok;
  dlg.returnValue = 'cancel';
  return new Promise((resolve) => {
    dlg.addEventListener('close', () => resolve(dlg.returnValue === 'ok'), { once: true });
    dlg.showModal();
    $('cfCancel').focus();
  });
}
$('confirmDlg').addEventListener('click', (e) => { if (e.target === e.currentTarget) e.currentTarget.close('cancel'); });

// ---- "Báo kết quả sai": the owner tells the administrator a result is wrong, with a short note
function setReported(done) {
  $('report').disabled = done;
  $('report').textContent = done ? 'Đã báo kết quả sai' : 'Báo kết quả sai';
}
$('reportDlg').addEventListener('click', (e) => { if (e.target === e.currentTarget) e.currentTarget.close('cancel'); });
$('report').onclick = () => {
  const dlg = $('reportDlg'), id = jobId;
  $('rpNote').value = ''; dlg.returnValue = 'cancel';
  dlg.addEventListener('close', async () => {
    if (dlg.returnValue !== 'ok') return;
    const note = $('rpNote').value.trim();
    if (!note) return toast('Hãy ghi ngắn gọn kết quả sai ở đâu.', 'err');
    try {
      await api(`api/jobs/${id}/report`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ note }) });
      if (id === jobId) setReported(true);
      toast('Đã gửi báo lỗi cho quản trị viên.');
    } catch (err) { toast(err.message, 'err'); }
  }, { once: true });
  dlg.showModal();
  $('rpNote').focus();
};

async function deleteJobConfirmed(id, name) {
  const yes = await askConfirm({
    title: 'Xoá tệp này khỏi lịch sử?',
    body: 'Kết quả, các ô bạn đã sửa và ảnh trang của tệp sẽ bị xoá khỏi máy chủ. Không khôi phục được. File output bạn đã tải về máy không bị ảnh hưởng.',
    item: name, ok: 'Xoá tệp',
  });
  if (!yes) return false;
  try { await api(`api/jobs/${id}`, { method: 'DELETE' }); } catch (err) { toast(err.message, 'err'); return false; }
  if (id === jobId) { jobId = null; $('job').hidden = true; history.replaceState(null, '', location.pathname); }
  toast('Đã xoá tệp khỏi lịch sử.');
  loadJobs();
  if (!$('tab-history').hidden) loadHistory(true);
  return true;
}
window.deleteJobRow = (e, id) => {
  e.preventDefault(); e.stopPropagation();
  const it = hist.items.find((j) => j.id === id);
  deleteJobConfirmed(id, it ? it.filename : '');
};

// ------------------------------------------------------------------ tabs
document.querySelectorAll('.tab').forEach((b) => b.onclick = () => showTab(b.dataset.tab));
function showTab(name) {
  document.querySelectorAll('.tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
  $('tab-convert').hidden = name !== 'convert';
  $('tab-history').hidden = name !== 'history';
  $('tab-templates').hidden = name !== 'templates';
  $('tab-admin').hidden = name !== 'admin';
  if (name === 'templates') loadTemplates();
  if (name === 'history') loadHistory(true);
  if (name === 'admin') loadAdmin();
}
window.showTab = showTab;

// ------------------------------------------------------------------ templates
let editing = null;      // template id being edited, or null for a new one
let inspected = null;    // result of /inspect for a new template

function mappingText(m) {
  return Object.entries(m || {}).sort().map(([l, s]) => `${l} ← ${SOURCES[s] || s}`).join(' · ');
}

async function loadTemplates(selectId) {
  const data = await api('api/templates');
  const list = data.templates;
  $('storageInfo').textContent = data.error ? `⚠ ${data.error}` :
    (data.storage === 'postgres' ? 'Đang lưu trong database (không mất khi khởi động lại).' :
      'Đang lưu tạm trên máy chủ (chưa cấu hình DATABASE_URL — có thể mất khi khởi động lại).');
  const sel = $('tplSelect');
  const keep = selectId || sel.value || LS.get('tpl', list[0] ? list[0].id : 'default');
  sel.innerHTML = list.map((t) => `<option value="${t.id}">${esc(t.name)} (.${t.format})</option>`).join('');
  sel.value = list.some((t) => t.id === keep) ? keep : (list[0] ? list[0].id : 'default');
  sel.fsSync();
  $('tplHint').hidden = list.some((t) => !t.builtin);
  $('tplList').innerHTML = list.map((t) => `<tr>
    <td><b>${esc(t.name)}</b>${t.builtin ? ' <span class="muted small">(có sẵn)</span>' : ''}</td>
    <td>.${t.format}</td><td class="small">${esc(t.description || mappingText(t.mapping))}</td>
    <td class="r">${t.builtin ? '' : `<button class="ghost sm" onclick="editTemplate('${t.id}')">Sửa</button>
      <button class="ghost sm" onclick="deleteTemplate('${t.id}', '${esc(t.name).replace(/'/g, '')}')">Xoá</button>`}</td></tr>`).join('');
}

function sourceSelect(letter, current, constVal) {
  const opts = ['<option value="">— bỏ trống —</option>'].concat(Object.entries(SOURCES).map(([k, v]) =>
    `<option value="${k}" ${k === current ? 'selected' : ''}>${esc(v)}</option>`)).join('');
  return `<select data-letter="${letter}" onchange="this.nextElementSibling.hidden = this.value !== 'const'">${opts}</select>
    <input class="const" data-const="${letter}" placeholder="giá trị cố định" value="${esc(constVal || '')}" ${current === 'const' ? '' : 'hidden'}>`;
}

function renderMapTable(columns, mapping, constants) {
  $('mapTable').hidden = false;
  $('mapTable').querySelector('tbody').innerHTML = columns.map((c) => `<tr class="${mapping[c.letter] ? 'mapped' : ''}">
    <td><b>${c.letter}</b></td><td>${esc(c.header)}</td>
    <td class="small muted">${esc((c.samples || []).map(String).join(' | ').slice(0, 90))}</td>
    <td>${sourceSelect(c.letter, mapping[c.letter], (constants || {})[c.letter])}</td></tr>`).join('');
  $('tplSave').disabled = false;
}

function readMapping() {
  const mapping = {}, constants = {};
  document.querySelectorAll('#mapTable select[data-letter]').forEach((s) => {
    if (s.value) mapping[s.dataset.letter] = s.value;
    if (s.value === 'const') constants[s.dataset.letter] = document.querySelector(`input[data-const="${s.dataset.letter}"]`).value;
  });
  return { mapping, constants };
}

$('tplFile').onchange = async (e) => {
  const f = e.target.files[0];
  if (!f) return;
  $('tplMsg').textContent = 'Đang đọc file mẫu…';
  const fd = new FormData(); fd.append('file', f);
  try {
    inspected = await api('api/templates/inspect', { method: 'POST', body: fd });
  } catch (err) { $('tplMsg').textContent = err.message; return; }
  if (!$('tplName').value) $('tplName').value = f.name.replace(/\.[^.]+$/, '');
  $('tplInfo').textContent = `Sheet “${inspected.sheet}” · dòng tiêu đề ${inspected.header_row} · dữ liệu bắt đầu dòng ${inspected.data_start_row} · ${inspected.n_cols} cột. ` +
    'Đã gợi ý sẵn cột Ngày / Diễn giải / Số tiền — kiểm tra lại rồi lưu. Dữ liệu mẫu trong file KHÔNG được lưu.';
  renderMapTable(inspected.columns, inspected.suggested_mapping, {});
  $('tplMsg').textContent = '';
};

window.editTemplate = async (id) => {
  const t = await api(`api/templates/${id}`);
  editing = id; inspected = null;
  $('editTitle').textContent = `Sửa template: ${t.name}`;
  $('tplName').value = t.name;
  $('tplFileLabel').hidden = true; $('tplCancel').hidden = false;
  $('tplInfo').textContent = `Sheet “${t.sheet}” · dữ liệu bắt đầu dòng ${t.data_start_row} · .${t.format}`;
  renderMapTable(t.columns, t.mapping, t.constants);
  $('tplForm').scrollIntoView({ behavior: 'smooth' });
};

window.deleteTemplate = async (id, name) => {
  const yes = await askConfirm({
    title: 'Xoá template này?',
    body: 'Template sẽ không còn trong danh sách chọn khi chuyển đổi. Các tệp đã chuyển đổi bằng template này vẫn giữ nguyên kết quả.',
    item: name, ok: 'Xoá template',
  });
  if (!yes) return;
  try { await api(`api/templates/${id}`, { method: 'DELETE' }); } catch (err) { return toast(err.message, 'err'); }
  if (editing === id) resetTemplateForm();
  toast('Đã xoá template.');
  loadTemplates();
};

function resetTemplateForm() {
  editing = null; inspected = null;
  $('editTitle').textContent = 'Tạo template mới';
  $('tplForm').reset(); $('tplFileLabel').hidden = false; $('tplCancel').hidden = true;
  $('mapTable').hidden = true; $('tplSave').disabled = true; $('tplInfo').textContent = '';
}
$('tplCancel').onclick = resetTemplateForm;

$('tplForm').onsubmit = async (e) => {
  e.preventDefault();
  const { mapping, constants } = readMapping();
  if (!Object.keys(mapping).length) { $('tplMsg').textContent = 'Chọn ít nhất một cột.'; return; }
  try {
    let id = editing;
    if (editing) {
      await api(`api/templates/${editing}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: $('tplName').value, mapping, constants }) });
    } else {
      const fd = new FormData();
      fd.append('file', $('tplFile').files[0]); fd.append('name', $('tplName').value);
      fd.append('mapping', JSON.stringify(mapping)); fd.append('constants', JSON.stringify(constants));
      id = (await api('api/templates', { method: 'POST', body: fd })).id;
    }
    $('tplMsg').textContent = 'Đã lưu ✓';
    resetTemplateForm();
    await loadTemplates(id);
    LS.set('tpl', id);
  } catch (err) { $('tplMsg').textContent = err.message; }
};

// ------------------------------------------------------------------ convert
$('tplSelect').onchange = (e) => LS.set('tpl', e.target.value);

function toast(text, kind) {
  const t = Object.assign(document.createElement('div'), { className: `toast ${kind || ''}`, textContent: text });
  $('toasts').appendChild(t);
  setTimeout(() => t.remove(), kind === 'err' ? 8000 : 4000);
}

// ---- choosing the PDF: the (invisible) file input covers the drop zone, so click and drop are native
let LIMITS = { max_upload_mb: 50, max_active: 0, ttl_hours: 24 };
const DROP_HINT = 'hoặc bấm để chọn · PDF, bản scan, hoặc ảnh chụp từng trang (chọn nhiều ảnh một lúc)';
const MAX_PHOTOS = 60;
const isPdf = (f) => /\.pdf$/i.test(f.name) || f.type === 'application/pdf';
const isPhoto = (f) => /^image\//.test(f.type) || /\.(jpe?g|png|webp|heic|heif|avif|tiff?|bmp)$/i.test(f.name);
const byName = (a, b) => a.name.localeCompare(b.name, 'vi', { numeric: true, sensitivity: 'base' });
// the chosen files in the order they are sent: one PDF, or the photos sorted by name (IMG_0001, IMG_0002...)
function chosenFiles() {
  return [...$('pdfFile').files].sort(byName);
}
function showFile() {
  const files = chosenFiles();
  const reject = (msg) => { toast(msg, 'err'); $('pdfFile').value = ''; return showFile(); };
  const pdfs = files.filter(isPdf), photos = files.filter(isPhoto);
  if (files.length && pdfs.length + photos.length < files.length) return reject('Chỉ nhận tệp PDF hoặc ảnh (JPG, PNG, HEIC, WebP).');
  if (pdfs.length && files.length > 1) return reject('Chọn một tệp PDF, hoặc các ảnh chụp từng trang — không chọn lẫn hay nhiều PDF.');
  if (photos.length > MAX_PHOTOS) return reject(`Tối đa ${MAX_PHOTOS} ảnh một lần.`);
  const size = files.reduce((n, f) => n + f.size, 0);
  if (size > LIMITS.max_upload_mb * 1048576) return reject(`Tổng dung lượng lớn hơn ${LIMITS.max_upload_mb} MB.`);
  const mb = `${(size / 1048576).toFixed(1)} MB`;
  $('drop').classList.toggle('has-file', files.length > 0);
  $('dropIcon').textContent = photos.length ? 'ẢNH' : 'PDF';
  if (!files.length) {
    $('dropMain').textContent = 'Kéo thả PDF hoặc ảnh chụp sao kê vào đây';
    $('dropSub').textContent = `${DROP_HINT} · tối đa ${LIMITS.max_upload_mb} MB`;
  } else if (photos.length) {
    $('dropMain').textContent = photos.length === 1 ? photos[0].name : `${photos.length} ảnh · ${photos.length} trang`;
    $('dropSub').textContent = photos.length === 1 ? `${mb} · bấm để đổi hoặc chọn thêm ảnh`
      : `Thứ tự trang: ${photos.map((f) => f.name).join(' → ')} · ${mb}`;
  } else {
    $('dropMain').textContent = files[0].name;
    $('dropSub').textContent = `${mb} · bấm để đổi tệp khác`;
  }
}
$('pdfFile').onchange = showFile;
['dragenter', 'dragover'].forEach((ev) => $('drop').addEventListener(ev, () => $('drop').classList.add('over')));
['dragleave', 'drop'].forEach((ev) => $('drop').addEventListener(ev, () => $('drop').classList.remove('over')));

function uploadJob(form, onProgress) {          // XHR: fetch() cannot report upload progress
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open('POST', 'api/jobs');
    x.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded / e.total); };
    x.onload = () => {
      let body = null;
      try { body = JSON.parse(x.responseText); } catch { /* not JSON */ }
      if (x.status === 401) { location.href = './?auth=signin'; return reject(new Error('Phiên đăng nhập đã hết hạn')); }
      if (x.status >= 200 && x.status < 300 && body) resolve(body);
      else reject(new Error((body && body.detail) || `Lỗi ${x.status}`));
    };
    x.onerror = () => reject(new Error('Mất kết nối khi đang tải lên. Hãy thử lại.'));
    const fd = new FormData(form);
    fd.delete('file');
    chosenFiles().forEach((f) => fd.append('file', f, f.name));     // photos in page order
    x.send(fd);
  });
}

$('upload').onsubmit = async (e) => {
  e.preventDefault();
  const form = e.target;
  $('upBtn').disabled = true; $('upstate').hidden = false; $('upbar').style.width = '0%';
  $('upmsg').textContent = 'Đang tải lên…';
  try {
    const j = await uploadJob(form, (f) => {
      $('upbar').style.width = `${Math.round(f * 100)}%`;
      $('upmsg').textContent = f < 1 ? `Đang tải lên ${Math.round(f * 100)}%` : 'Đã tải lên, đang đưa vào hàng đợi…';
    });
    form.reset(); showFile();
    $('tplSelect').value = LS.get('tpl', $('tplSelect').options[0] ? $('tplSelect').options[0].value : 'default'); $('tplSelect').fsSync();
    openJob(j.id);
    loadJobs();
  } catch (err) { toast(err.message, 'err'); }
  $('upBtn').disabled = false; $('upstate').hidden = true;
};

// ---- the account's statements: results are saved on the server, so they can be opened again later
const fmtAgo = (t) => {
  const m = Math.max(0, Math.round((Date.now() / 1000 - t) / 60));
  return m < 1 ? 'vừa xong' : m < 60 ? `${m} phút trước` : m < 1440 ? `${Math.round(m / 60)} giờ trước` : null;
};
const two = (n) => String(n).padStart(2, '0');
function fmtWhen(t) {
  const d = new Date(t * 1000);
  return fmtAgo(t) || `${two(d.getDate())}/${two(d.getMonth() + 1)}/${d.getFullYear()} ${two(d.getHours())}:${two(d.getMinutes())}`;
}
function jobChip(j) {
  if (j.state === 'queued') return ['wait', 'Đang chờ'];
  if (j.state === 'running') return ['run', 'Đang xử lý'];
  if (j.state === 'error') return ['err', 'Lỗi'];
  return j.review_cells ? ['warn', `Cần kiểm tra ${j.review_cells} ô`] : ['ok', 'Xong'];
}
function jobRow(j, withDelete) {
  const [cls, label] = jobChip(j);
  const meta = [j.bank, j.account_no && `TK ${j.account_no}`, j.period_from && `${fdate(j.period_from)} – ${fdate(j.period_to)}`,
    j.transactions != null && `${j.transactions} giao dịch`, j.template && `Template: ${j.template}`,
    j.state === 'error' && j.error].filter(Boolean).join(' · ');
  return `<li class="${j.id === jobId ? 'active' : ''}"><a href="#${j.id}" onclick="openJob('${j.id}');return false">
    <span class="jname" title="${esc(j.filename || '')}">${esc(j.filename || 'Sao kê')}</span>
    <span class="jmeta muted small" title="${esc(meta)}">${esc(meta)}</span>
    <span class="jdate muted small">${esc(fmtWhen(j.created_at))}</span>
    <span class="chip ${cls}">${esc(label)}</span>
    ${withDelete ? `<button type="button" class="ghost sm icon-del" title="Xoá tệp này" aria-label="Xoá ${esc(j.filename || 'tệp')}"
      onclick="deleteJobRow(event, '${j.id}')">Xoá</button>` : ''}</a></li>`;
}
const isActive = (j) => j.state === 'queued' || j.state === 'running';
const keepText = () => (LIMITS.history_days > 0 ? `${LIMITS.history_days} ngày` : 'cho đến khi bạn xoá');

let jobsTimer = null;
async function loadJobs() {
  clearTimeout(jobsTimer);
  let data;
  try { data = await api('api/jobs?limit=5'); } catch { return; }
  LIMITS = { ...LIMITS, ...data };
  if (!$('pdfFile').files[0]) showFile();
  $('jobsBox').hidden = data.jobs.length === 0;
  $('jobList').innerHTML = data.jobs.map((j) => jobRow(j)).join('');
  if (!$('tab-history').hidden) loadHistory(true, true);
  if (data.jobs.some(isActive)) jobsTimer = setTimeout(loadJobs, 3000);
}

const hist = { items: [], more: false, q: '', seq: 0 };
async function loadHistory(reset, quiet) {
  const seq = ++hist.seq;
  const size = reset ? Math.max(20, quiet ? hist.items.length : 0) : 20;
  const before = reset || !hist.items.length ? '' : `&before=${hist.items[hist.items.length - 1].created_at}`;
  let data;
  try { data = await api(`api/jobs?limit=${Math.min(size, 100)}${before}&q=${encodeURIComponent(hist.q)}`); } catch (err) {
    if (!quiet) toast(err.message, 'err');
    return;
  }
  if (seq !== hist.seq) return;                        // a newer search answered first
  LIMITS = { ...LIMITS, ...data };
  hist.items = reset ? data.jobs : hist.items.concat(data.jobs);
  hist.more = data.has_more;
  $('histList').innerHTML = hist.items.map((j) => jobRow(j, !isActive(j))).join('');
  $('histList').hidden = hist.items.length === 0;
  $('histMore').hidden = !hist.more;
  $('histCount').textContent = hist.items.length ? `${hist.items.length}${hist.more ? '+' : ''} tệp` : '';
  $('histEmpty').hidden = hist.items.length > 0;
  $('histEmpty').textContent = hist.q ? `Không có tệp nào tên chứa “${hist.q}”.` : 'Chưa có sao kê nào. Chuyển đổi tệp đầu tiên ở tab Chuyển đổi.';
  $('histNote').textContent = `Kết quả của mỗi sao kê được lưu ${keepText()} để bạn mở lại, sửa ô và tải file output. ` +
    `Ảnh trang gốc tự xoá sau ${LIMITS.ttl_hours} giờ; tệp PDF gốc bị xoá ngay khi xử lý xong.`;
}
$('histMore').onclick = () => loadHistory(false);
let searchTimer = null;
$('histSearch').oninput = (e) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => { hist.q = e.target.value.trim(); loadHistory(true); }, 250);
};

// the worker reports a fraction per stage; turn it into one bar that only moves forward
const STAGE_SPAN = { start: [0.02, 0.02], requeued: [0, 0], analyze: [0.04, 0.04], ocr: [0.06, 0.7], parse: [0.74, 0.74],
  fields: [0.82, 0.82], validate: [0.93, 0.93], done: [1, 1] };
function overall(st) {
  const [from, to] = STAGE_SPAN[st.stage] || [0, 0];
  return from + (to - from) * (st.progress || 0);
}

let jobImages = true;      // page images are deleted after JOB_TTL_HOURS; the saved result stays
let cardsShown = 8;        // review cards shown at once (a long scan can have many)
window.openJob = (id) => {
  // the open statement's row works as a toggle: clicking it again folds the result away
  if (id === jobId && !$('job').hidden && !$('tab-convert').hidden) return closeJob();
  jobId = id; result = null; preview = null; jobImages = true; cardsShown = 8;
  if ($('tab-convert').hidden) showTab('convert');
  location.hash = id; $('imgNote').hidden = true;
  $('job').hidden = false; $('progress').hidden = false; $('progress').classList.remove('err'); $('dl').hidden = true;
  $('report').hidden = true;
  $('review').hidden = true; $('previewCard').hidden = true; $('checks').innerHTML = '';
  $('jobTitle').textContent = 'Đang mở…'; $('jobMeta').textContent = ''; $('pbar').style.width = '0%'; $('pmsg').textContent = '';
  document.querySelectorAll('.joblist li').forEach((li) => li.classList.toggle('active', li.querySelector('a').hash === `#${id}`));
  $('job').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  poll();
};

window.closeJob = () => {
  jobId = null; result = null; preview = null;
  $('job').hidden = true;
  history.replaceState(null, '', location.pathname + location.search);
  document.querySelectorAll('.joblist li.active').forEach((li) => li.classList.remove('active'));
};
$('closeJob').onclick = closeJob;
// the browser's Back / Forward buttons open and close statements too (opening one adds #<id> to the address)
window.addEventListener('hashchange', () => {
  const h = location.hash.slice(1);
  if (/^[0-9a-f]{32}$/.test(h)) { if (h !== jobId) openJob(h); } else if (jobId) closeJob();
});
document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape' || $('job').hidden || document.querySelector('dialog[open]')) return;
  if (e.target instanceof Element && e.target.closest('input, textarea, select, .fs')) return;   // Esc there belongs to the field
  closeJob();
});

async function poll() {
  const id = jobId;
  let st;
  try { st = await api(`api/jobs/${id}`); } catch (err) {
    if (id !== jobId) return;
    $('jobTitle').textContent = 'Không tìm thấy kết quả (đã hết hạn hoặc đã xoá)'; $('progress').hidden = true; return;
  }
  if (id !== jobId) return;
  $('jobTitle').textContent = st.filename || 'Sao kê';
  $('jobMeta').textContent = `Template: ${st.template || ''}`;
  if (st.state === 'done') {
    setReported(!!st.reported);
    $('progress').hidden = true; jobImages = st.images !== false;
    $('imgNote').hidden = jobImages;
    $('imgNote').textContent = `Ảnh trang gốc của tệp này đã tự xoá sau ${LIMITS.ttl_hours} giờ. Bảng kết quả, việc sửa ô và file output vẫn dùng được.`;
    loadJobs();
    return loadJob().catch((err) => {
      if (id !== jobId) return;
      $('imgNote').hidden = true;
      $('progress').hidden = false; $('progress').classList.add('err'); $('pbar').style.width = '100%';
      $('pmsg').textContent = `Không mở lại được kết quả. ${err.message}`;
    });
  }
  if (st.state === 'error') {
    $('progress').classList.add('err'); $('pbar').style.width = '100%';
    $('pmsg').textContent = `Không xử lý được: ${st.error}`;
    loadJobs(); return;
  }
  if (st.state === 'queued') {
    $('pbar').style.width = '2%';
    if (st.needs === 'scan') {
      $('pmsg').textContent = st.scan_worker_on === false
        ? 'Đây là bản scan, cần máy xử lý OCR riêng và máy đó đang tắt. Tệp sẽ được xử lý ngay khi máy bật lại; bạn có thể đóng trang.'
        : 'Đây là bản scan: đang chuyển sang máy xử lý OCR…';
    } else {
      $('pmsg').textContent = st.queue_ahead > 0 ? `Đang chờ đến lượt: còn ${st.queue_ahead} tệp phía trước.` : 'Đang chờ đến lượt…';
    }
  } else {
    $('pbar').style.width = `${Math.round(overall(st) * 100)}%`;
    $('pmsg').textContent = `${st.message || 'Đang xử lý…'} Bạn có thể đóng trang, kết quả vẫn được giữ lại.`;
  }
  setTimeout(poll, st.state === 'queued' ? 2000 : 1200);
}

async function loadJob() {
  [result, preview] = await Promise.all([api(`api/jobs/${jobId}/result`), api(`api/jobs/${jobId}/preview`)]);
  const r = result;
  $('jobMeta').textContent = [`Template: ${preview.template}`, r.bank, r.account_no && `TK ${r.account_no}`,
    r.period_from && `${fdate(r.period_from)} – ${fdate(r.period_to)}`, `${r.transactions.length} giao dịch`,
    `${r.pages} trang`, { scan: 'PDF scan', text: 'PDF văn bản', mixed: 'PDF hỗn hợp' }[r.source_type],
    `${r.timings.total}s`].filter(Boolean).join(' · ');
  $('dl').href = `api/jobs/${jobId}/output`; $('dl').hidden = false;
  $('dl').textContent = `Tải file output (.${preview.format})`;
  $('report').hidden = false;
  renderChecks(); renderCards(); renderPreview();
}

function renderChecks() {
  $('checks').innerHTML = result.reconciliation.checks.map((c) =>
    `<li class="${c.ok ? 'ok' : 'no'}" title="${esc(c.detail)}">${c.ok ? '✓' : '✗'} ${esc(c.name.replace(/\s*\(Rule \d\)/, ''))}
      <span class="small">${esc(c.detail)}</span></li>`).join('');
}

function cellValue(t, cell) {
  if (cell === 'time') return t.booking_time || '';
  if (cell === 'booking_date' || cell === 'value_date') return fdate(t[cell]);
  if (MONEY.has(cell)) return fmtMinor(t[cell]);
  return t[cell] ?? '';
}

function renderCards() {
  const items = [];
  for (const t of result.transactions) for (const cell of t.review_cells) items.push([t, cell]);
  $('review').hidden = items.length === 0;
  $('rcount').textContent = items.length;
  const rest = items.length - cardsShown;
  $('cardsMore').hidden = rest <= 0;
  $('cardsMore').textContent = `Hiện thêm ${Math.min(8, rest)} ô · còn ${rest} ô chưa hiện`;
  $('cards').innerHTML = items.slice(0, cardsShown).map(([t, cell]) => {
    const raw = t.ocr_raw[`${cell}_text`] ?? t.ocr_raw[cell];
    const sug = t.suggestions[cell];
    return `<div class="rc">
      <div><b>Dòng ${t.stt}</b> · ${CELL_VI[cell] || cell} · trang ${t.page}
        <span class="muted small">· đọc lần 1: ${raw === null || raw === undefined ? '(không đọc được)' : esc(raw)}</span></div>
      ${jobImages ? `<img src="api/jobs/${jobId}/crops/${t.stt}_${cell}.png" alt="Ảnh gốc" onclick="showCell(${t.stt}, '${cell}')"
        onerror="this.replaceWith(Object.assign(document.createElement('a'),{href:'#',className:'small',textContent:'Xem trên trang gốc',onclick:()=>{showCell(${t.stt},'${cell}');return false}}))">`
    : '<div class="note">Ảnh gốc đã tự xoá: đối chiếu với sao kê của bạn.</div>'}
      <div class="row">
        <input value="${esc(cellValue(t, cell))}" data-stt="${t.stt}" data-cell="${cell}"
          onkeydown="if(event.key==='Enter'){event.preventDefault();confirmCell(${t.stt}, '${cell}')}">
        <button onclick="confirmCell(${t.stt}, '${cell}')">Xác nhận</button>
      </div>
      ${sug !== undefined && sug !== null ? `<div class="note">Giá trị đang điền là đề xuất: ${fmtMinor(sug)}</div>` : ''}
      <div class="note">${esc(t.notes.join(' '))}</div>
    </div>`;
  }).join('');
}

// ---- output table: one page at a time (a long statement has thousands of rows), with filter and search
const PV = { job: null, page: 1, size: Number(LS.get('pvSize', 50)) || 50, review: false, q: '', hay: [], nRev: 0 };
const fold = (s) => String(s ?? '').normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/[đĐ]/g, 'd').toLowerCase();
const isRevRow = (r) => r.status === 'REVIEW' || r.cells.some((c) => c.review);

function renderPreview() {
  $('previewCard').hidden = false;
  if (PV.job !== jobId) {                               // another statement: start from the top
    Object.assign(PV, { job: jobId, page: 1, review: false, q: '' });
    $('pvSearch').value = '';
  }
  $('pvTpl').textContent = `— ${preview.template}, bắt đầu từ dòng ${preview.start_row}`;
  const cols = preview.columns;
  const n = preview.rows.length;
  $('pv').querySelector('thead').innerHTML = '<tr><th>STT</th>' + cols.map((c, i) =>
    `<th class="${MONEY.has(c.source) ? 'r' : ''}"><div>${c.letter} · ${esc(c.header || c.source_label)}</div>
      <div class="muted small">${esc(c.source_label || '')}</div>
      <button class="ghost sm" onclick="copyColumn(${i}, this)" title="Chép cả cột (${n} dòng)">Copy</button></th>`).join('') + '</tr>';
  // what a search looks in: every cell, also numbers without separators ("15534000" finds 15,534,000)
  PV.hay = preview.rows.map((r) => {
    const t = fold(`${r.stt} ${r.cells.map((c) => (c.v ?? '')).join(' ')} ${r.cells.map((c, i) => (MONEY.has(cols[i].source) ? fmtMoney(c.v) : '')).join(' ')}`);
    return `${t} ${t.replace(/[.,]/g, '')}`;
  });
  PV.nRev = preview.rows.filter(isRevRow).length;
  if (!PV.nRev) PV.review = false;
  $('pvSize').value = String(PV.size); $('pvSize').fsSync();
  drawRows();
}

function pvRows() {
  const terms = fold(PV.q).split(/\s+/).filter(Boolean).map((w) => (/^[\d.,]+$/.test(w) ? w.replace(/[.,]/g, '') : w));
  return preview.rows.filter((r, i) => (!PV.review || isRevRow(r)) && terms.every((w) => PV.hay[i].includes(w)));
}

function drawRows() {
  const cols = preview.columns;
  const rows = pvRows();
  const pages = Math.max(1, Math.ceil(rows.length / PV.size));
  PV.page = Math.min(Math.max(1, PV.page || 1), pages);
  const start = (PV.page - 1) * PV.size;
  const slice = rows.slice(start, start + PV.size);
  $('pv').querySelector('tbody').innerHTML = slice.map((r) => `<tr class="${jobImages ? '' : 'noimg'}" onclick="showCell(${r.stt}, 'balance')">
    <td>${r.stt}</td>` + r.cells.map((c, i) => {
      const money = MONEY.has(cols[i].source);
      return `<td class="${money ? 'r' : ''} ${c.review ? 'rev' : ''} ${cols[i].source === 'description' ? 'desc' : ''}">${money ? fmtMoney(c.v) : esc(c.v ?? '')}</td>`;
    }).join('') + '</tr>').join('');
  const total = preview.rows.length;
  $('pvScroll').hidden = rows.length === 0;
  $('pvEmpty').hidden = rows.length > 0;
  $('pvEmpty').textContent = PV.q ? `Không có dòng nào khớp “${PV.q}”${PV.review ? ' trong các dòng cần kiểm tra' : ''}.` : 'Không còn dòng nào cần kiểm tra.';
  $('pvRange').textContent = rows.length
    ? `Dòng ${start + 1}–${start + slice.length} / ${rows.length}${rows.length !== total ? ` · lọc từ ${total}` : ''}` : '';
  $('pvAllN').textContent = total; $('pvRevN').textContent = PV.nRev;
  $('pvRev').hidden = PV.nRev === 0;
  $('pvAll').setAttribute('aria-pressed', String(!PV.review)); $('pvRev').setAttribute('aria-pressed', String(PV.review));
  $('pvPager').hidden = total <= 25;                    // a short statement fits on one page
  $('pvPage').value = PV.page; $('pvPages').textContent = pages;
  $('pvFirst').disabled = $('pvPrev').disabled = PV.page <= 1;
  $('pvNext').disabled = $('pvLast').disabled = PV.page >= pages;
}

function goPage(p) {
  PV.page = p; drawRows();
  $('pvScroll').scrollTop = 0;
  const top = $('pvScroll').getBoundingClientRect().top;
  if (top < 64) $('previewCard').scrollIntoView({ block: 'start', behavior: 'smooth' });
}
$('pvFirst').onclick = () => goPage(1);
$('pvPrev').onclick = () => goPage(PV.page - 1);
$('pvNext').onclick = () => goPage(PV.page + 1);
$('pvLast').onclick = () => goPage(Infinity);
$('pvPage').onchange = (e) => goPage(parseInt(e.target.value, 10) || 1);
$('pvPage').onfocus = (e) => e.target.select();
fancySelect($('pvSize'));
$('pvSize').onchange = (e) => {
  const first = (PV.page - 1) * PV.size;               // keep the first visible row on screen
  PV.size = Number(e.target.value); LS.set('pvSize', PV.size);
  goPage(Math.floor(first / PV.size) + 1);
};
let pvTimer = null;
$('pvSearch').oninput = (e) => {
  clearTimeout(pvTimer);
  pvTimer = setTimeout(() => { PV.q = e.target.value.trim(); PV.page = 1; drawRows(); }, 150);
};
$('pvAll').onclick = () => { PV.review = false; goPage(1); };
$('pvRev').onclick = () => { PV.review = true; goPage(1); };

function colText(i) {
  return preview.rows.map((r) => {
    const v = r.cells[i].v;
    return v === null || v === undefined ? '' : String(v).replace(/[\t\r\n]+/g, ' ');
  });
}
async function copyText(text, btn) {
  try { await navigator.clipboard.writeText(text); } catch {
    const ta = Object.assign(document.createElement('textarea'), { value: text });
    document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove();
  }
  if (btn) { const o = btn.textContent; btn.textContent = 'Đã copy ✓'; setTimeout(() => btn.textContent = o, 1200); }
}
window.copyColumn = (i, btn) => { event.stopPropagation(); copyText(colText(i).join('\n'), btn); };
$('copyAll').onclick = (e) => {
  const cols = preview.columns.map((_, i) => colText(i));
  const lines = preview.rows.map((_, r) => cols.map((c) => c[r]).join('\t'));
  copyText(lines.join('\n'), e.target);
};

window.showCell = (stt, cell) => {
  if (!jobImages) return;                              // nothing to show any more
  const t = result.transactions[stt - 1];
  const b = t.cells[cell] || t.cells.balance || t.cells.description;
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
  img.src = `api/jobs/${jobId}/pages/${b.page}`;
  $('pageview').showModal();
};

window.confirmCell = async (stt, cell) => {
  const input = document.querySelector(`input[data-stt="${stt}"][data-cell="${cell}"]`);
  let value = input.value.trim();
  if (MONEY.has(cell) && DEC()) {                       // typed in units of the currency ("1,234.56"); sent in cents
    const n = parseFloat(value.replace(/[^\d.]/g, ''));
    if (value && Number.isNaN(n)) { toast('Số tiền không hợp lệ.', 'err'); input.focus(); return; }
    value = value ? String(Math.round(n * 10 ** DEC())) : '';
  } else if (MONEY.has(cell)) value = value.replace(/[^\d]/g, '');
  if ((cell === 'booking_date' || cell === 'value_date') && !/^\d{2}\/\d{2}\/\d{4}$/.test(value)) {
    toast('Ngày theo dạng dd/mm/yyyy.', 'err'); input.focus(); return;
  }
  try {
    await api(`api/jobs/${jobId}/corrections`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ corrections: [{ stt, cell, value }] }) });
  } catch (err) { return toast(err.message, 'err'); }
  await loadJob();
  loadJobs();
  const next = document.querySelector('#cards input');           // straight to the next cell to check
  if (next) next.focus(); else toast('Đã kiểm tra hết các ô.');
};

$('del').onclick = () => deleteJobConfirmed(jobId, $('jobTitle').textContent);
$('cardsMore').onclick = () => { cardsShown += 8; renderCards(); };

// ------------------------------------------------------------------ Quản trị: who uses the app (ADMIN_EMAILS only)
const adm = { users: [], q: '' };
const fmtDay = (t) => { if (!t) return '—'; const d = new Date(t * 1000); return `${two(d.getDate())}/${two(d.getMonth() + 1)}/${d.getFullYear()}`; };
async function loadAdmin() {
  let data;
  try { data = await api('api/admin/usage'); } catch (err) { toast(err.message, 'err'); return; }
  const T = data.totals || {};
  const tile = (n, label, sub) => `<div class="tile"><b>${fmt(n || 0)}</b><span>${label}</span>${sub ? `<small>${sub}</small>` : ''}</div>`;
  $('admTiles').innerHTML = [
    tile(T.users, 'Tài khoản', `${fmt(T.new_7d || 0)} mới trong 7 ngày`),
    tile(T.active_7d, 'Hoạt động 7 ngày', 'đăng nhập hoặc chuyển đổi'),
    tile(T.jobs_today, 'Sao kê hôm nay', `${fmt(T.jobs_7d || 0)} trong 7 ngày`),
    tile(T.jobs_30d, 'Sao kê 30 ngày', `${fmt(T.pages_30d || 0)} trang`),
    tile(T.failed_30d, 'Lỗi 30 ngày', T.jobs_30d ? `${Math.round(100 * (T.failed_30d || 0) / T.jobs_30d)}% số tệp` : ''),
  ].join('');
  const days = data.days || [];
  const max = Math.max(1, ...days.map((d) => d.jobs));
  $('admBars').innerHTML = days.map((d) => {
    const [y, m, dd] = d.day.split('-');
    return `<i style="--h:${(d.jobs / max) * 100}%" class="${d.jobs ? '' : 'zero'}" title="${dd}/${m}/${y}: ${d.jobs} sao kê · ${d.users} người"></i>`;
  }).join('');
  $('admBars').setAttribute('aria-label', `Số sao kê mỗi ngày trong 30 ngày, nhiều nhất ${max} một ngày`);
  if (days.length) { const [y, m, dd] = days[0].day.split('-'); $('admFrom').textContent = `${dd}/${m}`; }
  $('admNote').textContent = `Ai đã đăng nhập và dùng VERA đến đâu. Số sao kê tính trên lịch sử đang lưu (${LIMITS.history_days || data.history_days || 90} ngày); ` +
    'lượt đăng nhập được ghi từ khi có mục này. Chỉ quản trị viên thấy mục này.';
  adm.users = data.users || [];
  drawAdmin();
  loadProblems();
}
const PRB_KIND = { error: ['err', 'Lỗi'], reported: ['warn', 'Khách báo sai'], badly_read: ['wait', 'Đọc chưa tốt'] };
async function loadProblems() {
  let data;
  try { data = await api('api/admin/problems'); } catch (err) { toast(err.message, 'err'); return; }
  const rows = data.problems || [];
  $('prbCount').textContent = `· ${rows.length}`;
  $('prbEmpty').hidden = rows.length > 0;
  $('prbTable').hidden = rows.length === 0;
  $('prbTable').querySelector('tbody').innerHTML = rows.map((p) => {
    const [cls, label] = PRB_KIND[p.kind] || ['wait', p.kind];
    const detail = [];
    if (p.kind === 'reported') detail.push(`<b>${esc(p.filename || 'Sao kê')}</b><span class="note">“${esc(p.report)}”</span><span class="muted small">báo ${esc(fmtWhen(p.reported_at))}</span>`);
    if (p.error) detail.push(esc(p.error));
    if ((p.failed_checks || []).length) detail.push(`<span class="muted small">Không khớp: ${esc(p.failed_checks.join(' · '))}</span>`);
    const kind = { scan: 'scan', text: 'văn bản', mixed: 'hỗn hợp' }[p.source_type];
    return `<tr><td class="small">${esc(fmtWhen(p.created_at))}</td><td class="small">${esc(p.owner || '(mật khẩu admin)')}</td>
      <td><span class="chip ${cls}">${label}</span>${p.has_layout ? `<a class="lay" href="api/admin/jobs/${p.id}/layout" download>Tải bố cục che</a>` : ''}</td>
      <td class="small detail">${detail.join('<br>') || '—'}</td>
      <td class="small">${esc(p.bank || '—')}${kind ? `<span class="muted small"> · ${kind}</span>` : ''}</td>
      <td class="r">${p.pages ? fmt(p.pages) : '—'}</td><td class="r">${p.transactions ? fmt(p.transactions) : '—'}</td>
      <td class="r ${p.review_cells ? 'bad' : ''}">${p.state === 'done' ? fmt(p.review_cells) : '—'}</td></tr>`;
  }).join('');
}
function drawAdmin() {
  const q = fold(adm.q);
  const rows = adm.users.filter((u) => !q || fold(`${u.name} ${u.email}`).includes(q));
  $('admCount').textContent = `· ${rows.length}${rows.length !== adm.users.length ? ` / ${adm.users.length}` : ''}`;
  $('admEmpty').hidden = rows.length > 0;
  $('admEmpty').textContent = adm.q ? `Không có tài khoản nào khớp “${adm.q}”.` : 'Chưa có ai đăng nhập.';
  $('admTable').hidden = rows.length === 0;
  $('admTable').querySelector('tbody').innerHTML = rows.map((u) => {
    const who = u.email ? esc(u.email) : '(mật khẩu admin)';
    const pic = u.picture ? `<img src="${esc(u.picture)}" alt="" referrerpolicy="no-referrer">` : `<span class="ph">${esc((u.name || u.email || 'A')[0].toUpperCase())}</span>`;
    return `<tr><td><div class="who">${pic}<div><b>${esc(u.name && u.name !== u.email ? u.name : (u.email ? u.email.split('@')[0] : 'admin'))}</b><span class="muted small">${who}</span></div></div></td>
      <td class="small">${fmtDay(u.first_seen)}</td><td class="small">${u.last_seen ? esc(fmtWhen(u.last_seen)) : '—'}</td>
      <td class="r">${fmt(u.logins)}</td><td class="r">${fmt(u.jobs)}${u.scans ? `<span class="muted small"> · ${u.scans} scan</span>` : ''}</td>
      <td class="r">${fmt(u.pages)}</td><td class="r">${fmt(u.transactions)}</td><td class="r ${u.failed ? 'bad' : ''}">${fmt(u.failed)}</td>
      <td class="small">${esc((u.banks || []).join(', ')) || '—'}</td></tr>`;
  }).join('');
}
let admTimer = null;
$('admSearch').oninput = (e) => { clearTimeout(admTimer); admTimer = setTimeout(() => { adm.q = e.target.value.trim(); drawAdmin(); }, 120); };

// ------------------------------------------------------------------ init
fetch('auth/status').then((r) => r.json()).then((s) => {
  if (!s.user) return;
  $('userName').textContent = s.user.name || s.user.email || '';
  $('userName').title = s.user.email || '';
  if (s.user.picture) { $('userPic').src = s.user.picture; $('userPic').hidden = false; }
  document.querySelector('#user form').hidden = s.user.via !== 'google';
  $('user').hidden = false;
  $('adminTab').hidden = !s.admin;
}).catch(() => { /* header stays without the account chip */ });

(async () => {
  SOURCES = await api('api/templates/sources');
  await loadTemplates();
  loadJobs();
  const h = location.hash.slice(1);
  if (/^[0-9a-f]{32}$/.test(h)) openJob(h);
})();
