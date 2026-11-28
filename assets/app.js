/* TG网盘 —— 网盘式界面交互（原生 JS，无框架）
 * 只做三件事：把 pywebview.api 的返回画出来、把点击变成 api 调用、每 500ms 轮询一次快照。
 * 慢动作（刷新 / 下载 / 上传 / 登录）一律「发起即返回 + 轮询」——点击的同一帧先改 UI，
 * 不许出现「点了没反应，过一会儿突然变」（space-hub 2026-11-24 的坑）。 */

'use strict';

const S = {
  section: 'files',
  topic: null,
  view: 'list',
  sort: { col: 'date', desc: true },
  query: '',
  dirFilter: '',
  items: [],
  version: -1,
  login: null,
  jobs: [],
  lastStatus: '',
  loaded: false,
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function api() {
  if (!window.pywebview || !window.pywebview.api) return null;
  return window.pywebview.api;
}

async function call(name, ...args) {
  const a = api();
  if (!a || typeof a[name] !== 'function') throw new Error('界面后端还没就绪：' + name);
  return await a[name](...args);
}

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

let toastTimer = null;
function toast(text, ms) {
  const el = $('#toast');
  el.textContent = text;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), ms || 2400);
}

/* ---------------- 图标 / 类型 ---------------- */
const EXT_GROUP = {
  v: ['mp4', 'mkv', 'avi', 'mov', 'wmv', 'flv', 'webm', 'ts', 'm4v', 'rmvb'],
  a: ['mp3', 'flac', 'wav', 'aac', 'm4a', 'ogg', 'opus'],
  i: ['jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp', 'heic', 'svg', 'tif', 'tiff'],
  z: ['zip', '7z', 'rar', 'tar', 'gz', 'xz', 'bz2', 'iso'],
  d: ['doc', 'docx', 'pdf', 'txt', 'md', 'xls', 'xlsx', 'ppt', 'pptx', 'csv', 'json'],
  x: ['exe', 'msi', 'bat', 'cmd', 'ps1', 'sh', 'dll', 'apk'],
  p: ['py', 'js', 'ts', 'c', 'cpp', 'h', 'go', 'rs', 'java', 'html', 'css'],
};
function iconOf(item) {
  const ext = (item.name.split('.').pop() || '').toLowerCase();
  let cls = 't';
  for (const k of Object.keys(EXT_GROUP)) if (EXT_GROUP[k].includes(ext)) cls = k;
  return { cls: cls, text: (ext || '?').slice(0, 3).toUpperCase() };
}

/* ---------------- 顶栏账号区 ---------------- */
function renderAccount() {
  const box = $('#account');
  const lg = S.login || {};
  if (lg.ok) {
    const me = lg.me || {};
    box.innerHTML = `
      <div class="avatar" title="${esc(lg.who || '')}">${esc(lg.avatar || 'T')}</div>
      <div class="who"><b id="who-name">${esc(me.name || '（无名）')}</b>
        <i>${esc(lg.who || '')}</i></div>
      <button class="btn icon" id="btn-account-menu" title="设置 / 退出登录">⋯</button>`;
    $('#btn-account-menu').onclick = (e) => {
      e.stopPropagation();
      const r = e.currentTarget.getBoundingClientRect();
      openMenu(r.left - 130, r.bottom + 6, [
        { label: '设置', act: () => gotoSettings() },
        { label: '传输列表', act: () => toggleTransfers() },
        { sep: true },
        { label: '退出登录', danger: true, act: doLogout },
      ]);
    };
  } else {
    box.innerHTML = `<button class="btn primary" id="btn-login">登录</button>`;
    $('#btn-login').onclick = openLogin;
  }
}

/* ---------------- 面包屑 / 计数 / 目录 chips ---------------- */
function renderCrumbs(data) {
  const box = $('#crumbs');
  box.innerHTML = '';
  (data.breadcrumb || []).forEach((c, i, arr) => {
    if (i) {
      const sp = document.createElement('span');
      sp.className = 'sep';
      sp.textContent = '>';
      box.appendChild(sp);
    }
    const s = document.createElement('span');
    s.className = 'crumb' + (i === arr.length - 1 ? ' last' : '');
    s.dataset.crumb = c.value;
    s.textContent = c.label;
    if (i !== arr.length - 1) s.onclick = () => crumbClick(c.value);
    box.appendChild(s);
  });
}

function crumbClick(value) {
  if (value === '' || value === 'chat' || value === 'sec') {
    S.topic = null;
    S.dirFilter = '';
  } else if (value === 'dir') {
    S.dirFilter = '';
  } else if (String(value).startsWith('topic:')) {
    S.topic = parseInt(String(value).slice(6), 10);
  }
  loadView({ topic: S.topic === null ? '-1' : S.topic, dir_filter: S.dirFilter });
}

function renderChips(data) {
  const box = $('#dirchips');
  box.innerHTML = '';
  const dirs = data.dirs || [];
  if (!dirs.length || data.section !== 'files') return;
  const all = { name: '全部目录', value: '', count: '' };
  [all].concat(dirs.slice(0, 8)).forEach((d) => {
    const b = document.createElement('button');
    b.className = 'chip' + ((d.value === data.dir_filter) ? ' on' : '');
    b.innerHTML = `${esc(d.name)}${d.count !== '' ? ` <i>${d.count}</i>` : ''}`;
    b.onclick = () => { S.dirFilter = d.value; loadView({ dir_filter: d.value }); };
    box.appendChild(b);
  });
}

/* ---------------- 列表 / 网格 ---------------- */
function renderList(data) {
  S.items = data.items || [];
  S.version = data.version;
  S.section = data.section;
  S.view = data.view;
  S.sort = data.sort;
  document.body.classList.toggle('view-grid', S.view === 'grid');

  const body = $('#files-body');
  body.innerHTML = '';
  S.items.forEach((it) => {
    const ic = iconOf(it);
    const tr = document.createElement('tr');
    tr.dataset.id = it.msg_id;
    tr.innerHTML = `
      <td class="col-name"><div class="namecell">
        <span class="ficon ${ic.cls}">${esc(ic.text)}</span>
        <span class="fname">${esc(it.name)}${it.starred ? '<span class="star">★</span>' : ''}${
          it.split_total > 1 ? `<span class="tag">分卷 ${it.split_total}</span>` : ''}</span>
      </div></td>
      <td class="col-size">${esc(it.size_human)}</td>
      <td class="col-date">${esc(it.date_human)}</td>
      <td class="col-type">${esc(it.type)}</td>
      <td class="col-ops"><div class="rowops">
        <button data-op="download" title="下载">↓</button>
        <button data-op="star" title="收藏">${it.starred ? '★' : '☆'}</button>
        <button data-op="link" title="复制链接">⧉</button>
        <button data-op="more" title="更多">⋯</button>
      </div></td>`;
    tr.onclick = (e) => selectRow(tr, e);
    tr.ondblclick = () => download(it.msg_id);
    tr.oncontextmenu = (e) => { e.preventDefault(); selectRow(tr); rowMenu(e, it); };
    tr.querySelectorAll('.rowops button').forEach((b) => {
      b.onclick = (e) => {
        e.stopPropagation();
        const op = b.dataset.op;
        if (op === 'download') download(it.msg_id);
        else if (op === 'star') star(it.msg_id, !it.starred);
        else if (op === 'link') copyLink(it.msg_id);
        else { const r = b.getBoundingClientRect(); rowMenu({ clientX: r.left, clientY: r.bottom + 4 }, it); }
      };
    });
    body.appendChild(tr);
  });

  const grid = $('#grid-view');
  grid.innerHTML = '';
  S.items.forEach((it) => {
    const ic = iconOf(it);
    const d = document.createElement('div');
    d.className = 'card';
    d.dataset.id = it.msg_id;
    d.innerHTML = `
      <div class="ficon ${ic.cls}">${esc(ic.text)}</div>
      <div class="cname">${esc(it.name)}${it.starred ? ' ★' : ''}</div>
      <div class="cmeta"><span>${esc(it.date_human)}</span><span>${esc(it.size_human)}</span></div>`;
    d.ondblclick = () => download(it.msg_id);
    d.oncontextmenu = (e) => { e.preventDefault(); rowMenu(e, it); };
    d.onclick = () => {
      $$('#grid-view .card').forEach((c) => c.classList.remove('sel'));
      d.classList.add('sel');
    };
    grid.appendChild(d);
  });

  $('#empty').classList.toggle('show', S.items.length === 0);
  $('#empty-text').textContent = S.query
    ? '没有匹配「' + S.query + '」的文件'
    : (data.section === 'trash' ? '回收站是空的（Telegram 侧删除不可恢复，这里只记本地清单）'
      : data.section === 'starred' ? '还没有收藏：右键文件 → 收藏'
      : (S.login && !S.login.ok) ? '还没登录 —— 点右上角「登录」扫一次码'
      : '这里还没有文件：点右上角「上传」或把文件拖进来');

  // 计数 / 排序箭头 / chips / 存储
  $('#counts').innerHTML = data.matched === data.scope_total
    ? `<b>${data.matched}</b> 个文件`
    : `命中 <b>${data.matched}</b> / 共 ${data.scope_total}`;
  $$('.sortgroup button').forEach((b) => b.classList.toggle('on', b.dataset.sort === S.sort.col));
  $$('#files-table thead th[data-sort]').forEach((th) => {
    const on = th.dataset.sort === S.sort.col;
    th.classList.toggle('sorted', on);
    const ar = th.querySelector('.arrow');
    if (ar) ar.textContent = on ? (S.sort.desc ? '▼' : '▲') : '';
  });
  renderCrumbs(data);
  renderChips(data);
  const c = data.counts || {};
  $('#cnt-files').textContent = c.files || '';
  $('#cnt-starred').textContent = c.starred || '';
  $('#cnt-trash').textContent = c.trash || '';
  $('#st-total').textContent = data.total_files == null ? '0' : data.total_files;
  $('#st-size').textContent = data.total_human || '0 B';
  $('#st-chat').textContent = data.chat ? '会话：' + data.chat : '';
  renderSettings(data);
}

function selectRow(tr, e) {
  $$('#files-body tr').forEach((r) => r.classList.remove('sel'));
  tr.classList.add('sel');
  if (e) e.stopPropagation();
}

/* ---------------- 右键菜单 ---------------- */
function closeMenu() { $('#ctxmenu').classList.remove('show'); }

function openMenu(x, y, items) {
  const m = $('#ctxmenu');
  m.innerHTML = '';
  items.forEach((it) => {
    if (it.sep) {
      const d = document.createElement('div');
      d.className = 'sep';
      m.appendChild(d);
      return;
    }
    const d = document.createElement('div');
    d.className = 'mi' + (it.danger ? ' danger' : '');
    d.textContent = it.label;
    d.onclick = () => { closeMenu(); it.act && it.act(); };
    m.appendChild(d);
  });
  m.classList.add('show');
  const w = m.offsetWidth, h = m.offsetHeight;
  m.style.left = Math.max(8, Math.min(x, window.innerWidth - w - 8)) + 'px';
  m.style.top = Math.max(8, Math.min(y, window.innerHeight - h - 8)) + 'px';
}

function rowMenu(e, it) {
  openMenu(e.clientX, e.clientY, [
    { label: '下载', act: () => download(it.msg_id) },
    { label: it.starred ? '取消收藏' : '收藏', act: () => star(it.msg_id, !it.starred) },
    { label: '复制链接', act: () => copyLink(it.msg_id) },
    { label: '移动到目录…', act: () => moveToDir(it) },
    { label: '详情', act: () => showDetail(it.msg_id) },
    { sep: true },
    { label: '删除', danger: true, act: () => del(it) },
  ]);
}

document.addEventListener('click', closeMenu);
window.addEventListener('keydown', (e) => { if (e.key === 'Escape') { closeMenu(); closeModal(); } });

/* ---------------- 动作 ---------------- */
async function loadView(opts) {
  const o = opts || {};
  try {
    const data = await call('list_view',
      o.section || null,
      o.topic === undefined ? null : o.topic,
      o.query === undefined ? null : o.query,
      o.sort || null,
      o.desc === undefined ? null : o.desc,
      o.view || null,
      o.dir_filter === undefined ? null : o.dir_filter);
    S.topic = data.topic;
    S.dirFilter = data.dir_filter;
    S.query = data.query;
    renderList(data);
  } catch (err) {
    $('#status-text').textContent = '读取失败：' + err.message;
  }
}

async function refresh() {
  $('#btn-refresh') || null;
  const st = $('#status-text');
  const old = st.textContent;
  st.innerHTML = '<span class="spin"></span> 正在读取会话…';
  try {
    const r = await call('refresh_async');
    if (!r.accepted) { st.textContent = old; toast('正在读取，稍等'); }
  } catch (err) {
    st.textContent = '刷新失败：' + err.message;
  }
}

async function download(id) {
  try {
    const r = await call('enqueue_download', id);
    if (r.ok) {
      toast('已加入下载队列：' + r.name);
      ensureTransfersOpen();
    } else toast(r.why || '下载失败');
  } catch (err) { toast('下载失败：' + err.message); }
}

async function star(id, on) {
  try {
    const r = await call('star', id, on);
    loadView({});
    toast(r.starred ? '已收藏' : '已取消收藏');
  } catch (err) { toast('操作失败：' + err.message); }
}

async function copyLink(id) {
  try {
    const r = await call('copy_link', id);
    if (r.ok) toast(r.copied ? '已复制链接' : '链接：' + r.link, 3000);
    else toast(r.why || '拿不到链接');
  } catch (err) { toast('复制失败：' + err.message); }
}

async function del(it) {
  if (!confirm('删除「' + it.name + '」？\n\nTelegram 侧删除后不可恢复（这里只保留本地删除记录）。')) return;
  try {
    const r = await call('delete_msg', it.msg_id);
    if (r.ok) { toast('已删除 ' + r.deleted); loadView({}); }
    else toast(r.why || '删除失败');
  } catch (err) { toast('删除失败：' + err.message); }
}

function closeModal() { $('#modal').classList.remove('show'); }

function showModal(html) {
  $('#modal-box').innerHTML = html;
  $('#modal').classList.add('show');
  $('#modal').onclick = (e) => { if (e.target.id === 'modal') closeModal(); };
  return $('#modal-box');
}

async function showDetail(id) {
  try {
    const r = await call('detail', id);
    if (!r.ok) { toast(r.why || '没有详情'); return; }
    const it = r.item;
    const box = showModal(`
      <h3>文件详情</h3>
      <p class="hint">Telegram 侧没有版本历史；下面这些都是消息本体的事实。</p>
      <div class="kv">
        <b>文件名</b><span>${esc(it.name)}</span>
        <b>大小</b><span>${esc(it.size_human)}</span>
        <b>时间</b><span>${esc(it.date_human)}</span>
        <b>类型</b><span>${esc(it.type)}</span>
        <b>话题</b><span>${esc(it.topic)}</span>
        <b>目录</b><span>${esc(it.dir || '（未分类）')}</span>
        <b>msg_id</b><span>${it.msg_id}</span>
        <b>分卷</b><span>${it.split_total > 1 ? it.split_total + ' 卷（下载自动合并）' : '无'}</span>
        <b>链接</b><span>${esc(r.link || '—')}</span>
        <b>保存到</b><span>${esc(r.dest)}</span>
      </div>
      <div class="modal-ops"><button class="btn" onclick="closeModal()">关闭</button>
        <button class="btn primary" id="dl-from-detail">下载</button></div>`);
    box.querySelector('#dl-from-detail').onclick = () => { closeModal(); download(id); };
  } catch (err) { toast('取详情失败：' + err.message); }
}

async function moveToDir(it) {
  const box = showModal(`
    <h3>移动到目录</h3>
    <p class="hint">Telegram 不允许改文件名；这里改的是 caption 里的目录（本程序的「文件夹」）。</p>
    <div class="field"><label>目录名（留空 = 未分类）</label>
      <input id="dir-input" value="${esc(it.dir || '')}" placeholder="例：照片/2026"></div>
    <div class="modal-ops"><button class="btn" onclick="closeModal()">取消</button>
      <button class="btn primary" id="dir-ok">确定</button></div>`);
  box.querySelector('#dir-input').focus();
  box.querySelector('#dir-ok').onclick = async () => {
    const v = box.querySelector('#dir-input').value;
    closeModal();
    try {
      const r = await call('set_dir', it.msg_id, v);
      if (r.ok) { toast('已移动到「' + (r.dir || '未分类') + '」'); loadView({}); }
      else toast(r.why || '移动失败');
    } catch (err) { toast('移动失败：' + err.message); }
  };
}

/* ---------------- 传输面板 ---------------- */
function ensureTransfersOpen() {
  document.body.classList.add('transfers-open');
  call('toggle_transfers', true).catch(() => {});
}

async function toggleTransfers() {
  const open = !document.body.classList.contains('transfers-open');
  document.body.classList.toggle('transfers-open', open);
  try { await call('toggle_transfers', open); } catch (e) { /* 忽略 */ }
}

function renderJobs(snap) {
  const box = $('#jobs');
  const jobs = (snap.jobs || []).slice().reverse();
  if (!jobs.length) {
    box.innerHTML = '<div class="empty-mini">还没有传输任务<br>上传或下载后这里显示进度、速度、剩余时间</div>';
    $('#cnt-transfers').textContent = '';
    return;
  }
  const act = jobs.filter((j) => j.active).length;
  $('#cnt-transfers').textContent = act ? String(act) : '';
  const html = jobs.map((j) => {
    const cls = j.state === '完成' ? 'done' : (j.state === '失败' ? 'failed' : (j.active ? 'active' : ''));
    const kind = j.kind === 'upload' ? '↑ 上传' : '↓ 下载';
    const ops = [];
    if (j.active) ops.push(`<button class="btn small act-cancel" data-id="${j.id}">取消</button>`);
    if (j.state === '失败' || j.state === '已暂停' || j.state === '已取消')
      ops.push(`<button class="btn small act-retry" data-id="${j.id}">重试</button>`);
    return `<div class="job ${cls}" data-id="${j.id}">
      <div class="jtop"><span class="jname" title="${esc(j.name)}">${esc(j.name)}</span>
        <span class="jstate">${kind} · ${esc(j.state)}</span></div>
      <div class="bar"><i style="width:${j.pct}%"></i></div>
      <div class="jmeta"><span>${esc(j.done)} / ${esc(j.total)} · ${esc(j.speed)}</span>
        <span>${j.active ? '剩 ' + esc(j.eta) : esc(j.note || '')}</span></div>
      ${ops.length ? `<div class="jops">${ops.join('')}</div>` : ''}
    </div>`;
  }).join('');
  box.innerHTML = html;
  box.querySelectorAll('.act-cancel').forEach((b) => {
    b.onclick = async () => { await call('cancel_job', parseInt(b.dataset.id, 10)); toast('已请求取消'); };
  });
  box.querySelectorAll('.act-retry').forEach((b) => {
    b.onclick = async () => {
      b.disabled = true;
      b.textContent = '…';
      const r = await call('retry_job', parseInt(b.dataset.id, 10));
      if (!r.ok) toast(r.why || '不能重试');
    };
  });
}

/* ---------------- 设置面板 ---------------- */
function renderSettings(data) {
  const d = data || {};
  $('#set-dest').textContent = d.dest || (S.snapDest || '-');
  $('#set-view').textContent = S.view === 'grid' ? '图标网格' : '列表';
  const lg = S.login || {};
  $('#set-me').textContent = lg.ok ? ((lg.me.name || '') + '（' + (lg.who || '') + '）') : '未登录';
  $('#set-session').textContent = S.snapState || '';
}

function gotoSettings() {
  S.section = 'settings';
  $$('.nav-item').forEach((n) => n.classList.toggle('on', n.dataset.section === 'settings'));
  $('#settings').classList.add('show');
}

function leaveSettings() {
  $('#settings').classList.remove('show');
}

/* ---------------- 登录 ---------------- */
function openLogin() {
  const box = showModal(`
    <h3>登录 Telegram</h3>
    <p class="hint">推荐扫码：不用等验证码。手机 Telegram → 设置 → 设备 → 扫描二维码。</p>
    <div class="tabs"><button class="on" data-tab="qr">扫码登录</button>
      <button data-tab="code">手机号 + 验证码</button></div>
    <div id="tab-qr">
      <div class="qrbox">
        <canvas id="qr-canvas" width="172" height="172"></canvas>
        <div class="qr-note" id="qr-note">点下面「开始扫码」申请二维码…</div>
      </div>
      <div class="modal-ops"><button class="btn" onclick="closeModal()">关闭</button>
        <button class="btn primary" id="qr-start">开始扫码</button></div>
    </div>
    <div id="tab-code" style="display:none">
      <div class="field"><label>手机号（带国家码，例 +8613800000000）</label>
        <input id="login-phone" placeholder="+86..."></div>
      <div id="login-extra"></div>
      <div class="modal-ops"><button class="btn" onclick="closeModal()">关闭</button>
        <button class="btn primary" id="code-start">发送验证码</button></div>
    </div>`);
  box.querySelectorAll('.tabs button').forEach((b) => {
    b.onclick = () => {
      box.querySelectorAll('.tabs button').forEach((x) => x.classList.remove('on'));
      b.classList.add('on');
      box.querySelector('#tab-qr').style.display = b.dataset.tab === 'qr' ? '' : 'none';
      box.querySelector('#tab-code').style.display = b.dataset.tab === 'code' ? '' : 'none';
    };
  });
  box.querySelector('#qr-start').onclick = async () => {
    box.querySelector('#qr-note').textContent = '正在申请登录令牌…';
    await call('login_start_qr');
  };
  box.querySelector('#code-start').onclick = async () => {
    const phone = box.querySelector('#login-phone').value.trim();
    if (!phone) { toast('先填手机号'); return; }
    box.querySelector('#code-start').disabled = true;
    await call('login_start_code', phone);
  };
}

function drawQR(matrix) {
  const cv = $('#qr-canvas');
  if (!cv || !matrix || !matrix.length) return;
  const n = matrix.length;
  const scale = Math.floor(172 / (n + 4));
  const size = scale * (n + 4);
  cv.width = size; cv.height = size;
  const g = cv.getContext('2d');
  g.fillStyle = '#fff'; g.fillRect(0, 0, size, size);
  g.fillStyle = '#111';
  const off = scale * 2;
  for (let y = 0; y < n; y++) {
    for (let x = 0; x < n; x++) {
      if (matrix[y][x]) g.fillRect(off + x * scale, off + y * scale, scale, scale);
    }
  }
}

function renderLoginModal(lg) {
  const box = $('#modal-box');
  if (!box || !$('#modal').classList.contains('show')) return;
  const note = box.querySelector('#qr-note');
  if (note) {
    const qr = lg.qr || {};
    if (qr.matrix) drawQR(qr.matrix);
    note.textContent = qr.note || lg.note || '点「开始扫码」申请二维码…';
    if (qr.url && qr.matrix) {
      const a = document.createElement('div');
      a.style.marginTop = '6px';
      a.textContent = qr.url;
      note.appendChild(a);
    }
  }
  if (lg.waiting) {
    let f = box.querySelector('#login-extra');
    if (f && !box.querySelector('#login-input')) {
      f.innerHTML = `<div class="field"><label>${esc(lg.waiting.prompt)}</label>
        <input id="login-input" type="${lg.waiting.secret ? 'password' : 'text'}"></div>`;
      const inp = box.querySelector('#login-input');
      const send = document.createElement('button');
      send.className = 'btn primary';
      send.textContent = '提交';
      send.onclick = async () => { await call('login_supply', inp.value); inp.value = ''; };
      f.appendChild(send);
      inp.focus();
    }
  }
}

async function doLogout() {
  if (!confirm('退出登录？\nsession 会被改名备份（不删），下次要重新扫码登录。')) return;
  const r = await call('logout');
  if (r.ok) {
    toast('已退出登录');
    S.login = null;
    renderAccount();
    loadView({});
  } else toast(r.why || '退出失败');
}

/* ---------------- 轮询 ---------------- */
let pollTimer = null;

async function poll() {
  try {
    const snap = await call('snapshot');
    S.snapDest = snap.dest;
    S.snapState = snap.login && snap.login.err ? snap.login.err : '';
    if (snap.login) {
      const before = S.login ? (S.login.ok + '|' + (S.login.me && S.login.me.name) + '|' + S.login.avatar) : '';
      S.login = snap.login;
      const after = S.login.ok + '|' + (S.login.me && S.login.me.name) + '|' + S.login.avatar;
      if (before !== after) renderAccount();
    }
    $('#status-text').textContent = snap.status || '';
    const pct = snap.progress || 0;
    $('#prog-wrap').classList.toggle('show', pct > 0.5 && pct < 100);
    $('#prog-bar').style.width = pct + '%';
    if (snap.active) $('#st-speed').textContent = snap.active.speed || '';
    else $('#st-speed').textContent = '';
    renderJobs(snap);
    if (snap.login && snap.login.qr) renderLoginModal(snap.login);
    if (snap.version !== S.version) {
      if (!S.loaded) S.loaded = true;
      loadView({});
    }
    if (snap.transfers_open !== undefined) {
      document.body.classList.toggle('transfers-open', !!snap.transfers_open);
    }
    $('#set-dest').textContent = snap.dest;
    $('#st-chat').textContent = snap.chat ? '会话：' + snap.chat : '';
  } catch (err) { /* 窗口关闭时后端没了，忽略 */ }
}

/* ---------------- 事件绑定 ---------------- */
function bind() {
  // 左侧导航
  $$('.nav-item').forEach((n) => {
    n.onclick = async () => {
      const sec = n.dataset.section;
      if (sec === 'transfers') { toggleTransfers(); return; }
      $$('.nav-item').forEach((x) => x.classList.remove('on'));
      n.classList.add('on');
      if (sec === 'settings') { gotoSettings(); return; }
      leaveSettings();
      S.section = sec;
      S.topic = null;
      S.dirFilter = '';
      if (sec === 'recent') { S.sort = { col: 'date', desc: true }; }
      await loadView({ section: sec, topic: '-1', dir_filter: '', sort: S.sort.col, desc: S.sort.desc });
    };
  });

  // 顶栏按钮
  $('#btn-upload').onclick = async () => {
    const r = await call('pick_upload_files');
    if (r.ok) { toast('已加入上传队列：' + r.count + ' 个文件'); ensureTransfersOpen(); }
    else if (!r.cancelled) toast(r.why || '没有上传');
  };
  $('#btn-upload-dir').onclick = async () => {
    toast('选文件夹…');
    const r = await call('pick_upload_dir');
    if (r.ok) { toast('已加入上传队列：' + r.count + ' 个文件'); ensureTransfersOpen(); }
    else if (!r.cancelled) toast(r.why || '没有上传');
  };
  $('#btn-newfolder').onclick = () => {
    const box = showModal(`<h3>新建文件夹</h3>
      <p class="hint">Telegram 只有「话题」没有文件夹：论坛群里这里会新建一个话题；
      不是论坛群就只能用文件详情里的「移动到目录」。</p>
      <div class="field"><label>名称</label><input id="folder-name" placeholder="例：电影"></div>
      <div class="modal-ops"><button class="btn" onclick="closeModal()">取消</button>
        <button class="btn primary" id="folder-ok">新建</button></div>`);
    box.querySelector('#folder-name').focus();
    box.querySelector('#folder-ok').onclick = async () => {
      const name = box.querySelector('#folder-name').value.trim();
      closeModal();
      const r = await call('new_folder', name);
      if (r.ok) { toast('已新建话题'); loadView({}); } else toast(r.why || '新建失败', 4000);
    };
  };
  $$('#viewswitch button').forEach((b) => {
    b.onclick = async () => {
      await switchView(b.dataset.view);
    };
  });
  $$('#settings .set-row button[data-view]').forEach((b) => {
    b.onclick = async () => { await switchView(b.dataset.view); leaveSettings(); };
  });

  // 搜索（输入即过滤，纯本地）
  let searchTimer = null;
  $('#search').oninput = () => {
    const v = $('#search').value;
    $('#searchbox').classList.toggle('has-value', !!v);
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadView({ query: v }), 120);
  };
  $('#btn-search-clear').onclick = () => {
    $('#search').value = '';
    $('#searchbox').classList.remove('has-value');
    loadView({ query: '' });
  };

  // 排序
  $$('[data-sort]').forEach((el) => {
    el.onclick = () => loadView({ sort: el.dataset.sort, desc: null });
  });

  // 传输面板
  $('#btn-transfers-close').onclick = toggleTransfers;
  $('#btn-transfers-toggle2').onclick = toggleTransfers;
  $('#btn-clear-finished').onclick = async () => {
    const r = await call('clear_finished');
    toast('清了 ' + (r.removed || 0) + ' 条');
  };

  // 设置里的动作
  $('#btn-pick-dest').onclick = async () => {
    const r = await call('pick_dest');
    if (r.ok) { toast('下载目录：' + r.dest); loadView({}); }
  };
  $('#btn-open-dest').onclick = () => call('open_dest');
  $('#btn-logout').onclick = doLogout;
  $('#btn-refresh-settings').onclick = async () => { toast('重新校验登录态…'); await call('bootstrap'); };

  // 拖拽：Python 侧 DOM drop 处理真正上传，这里只管视觉反馈
  let dragDepth = 0;
  window.addEventListener('dragenter', (e) => { dragDepth++; $('#dropzone').classList.add('show'); });
  window.addEventListener('dragleave', () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) $('#dropzone').classList.remove('show');
  });
  window.addEventListener('dragover', (e) => e.preventDefault());
  window.addEventListener('drop', () => {
    dragDepth = 0;
    $('#dropzone').classList.remove('show');
    toast('正在上传拖入的文件…');
  });

  // 快捷键：F5 刷新，Esc 关面板
  window.addEventListener('keydown', (e) => {
    if (e.key === 'F5') { e.preventDefault(); refresh(); }
  });
}

async function switchView(v) {
  if (!['list', 'grid'].includes(v)) return;
  await call('set_view', v);
  $$('#viewswitch button').forEach((b) => b.classList.toggle('on', b.dataset.view === v));
  await loadView({ view: v });
}

/* ---------------- 启动 ---------------- */
async function boot() {
  bind();
  try {
    const hello = await call('hello');
    S.snapState = hello.state;
    document.title = hello.title;
    if (hello.chat) $('#st-chat').textContent = '会话：' + hello.chat;
    S.login = hello.login;
    renderAccount();
    await call('bootstrap');
    await loadView({ section: 'files', topic: '-1' });
  } catch (err) {
    $('#status-text').textContent = '启动失败：' + err.message;
  }
  if (!pollTimer) pollTimer = setInterval(poll, 500);
  poll();
}

if (window.pywebview && window.pywebview.api) boot();
else window.addEventListener('pywebviewready', boot);

// 供 Python 自检读取（window.__tgshelf）
window.__tgshelf = { state: S, loadView: loadView, boot: boot };
