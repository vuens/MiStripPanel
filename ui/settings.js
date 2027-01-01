'use strict';

/* MiStripPanel「详细设置」
   布局严格照 Python 版 panel.py 的 SettingsDialog：两个页签（常规 / 任务栏），
   常规页左右双栏，控件顺序、文案、按钮都对齐；任务栏页按原样排卡片。 */

const { invoke } = window.__TAURI__.core;
const appWindow = window.__TAURI__.window.getCurrentWindow();
const $ = (id) => document.getElementById(id);

const SIZES = [20, 30, 40, 50, 60, 70, 85, 100, 125, 150, 175, 200];
const FONTS = [9, 10, 11, 12, 13, 14, 16, 18];
const TB_SIZES = [70, 80, 90, 100, 110, 120, 130];

let CFG = null;          // 整份配置（和 config.json 同结构，改完整份写回）
let SWATCHES = [];       // [key, 名称, 代表色]
let FLAGS = {};          // 自启 / 服务状态
let saveTimer = null;
let dirty = false;

/* ───────────── 小工具 ───────────── */
function toast(text, ms = 1800) {
  const el = $('toast');
  el.textContent = text;
  el.hidden = false;
  clearTimeout(el._t);
  el._t = setTimeout(() => { el.hidden = true; }, ms);
}

function fill(sel, items, value) {
  // items: [{v, t}]
  sel.innerHTML = '';
  for (const it of items) {
    const o = document.createElement('option');
    o.value = String(it.v);
    o.textContent = it.t;
    sel.appendChild(o);
  }
  if (value !== undefined && value !== null) sel.value = String(value);
  if (sel.selectedIndex < 0 && sel.options.length) sel.selectedIndex = 0;
}

const pct = (v) => `${v}%`;

/* 写回配置：短时间内的连续改动合并成一次 */
function persist(delay = 60) {
  dirty = true;
  clearTimeout(saveTimer);
  saveTimer = setTimeout(async () => {
    if (!dirty) return;
    dirty = false;
    try {
      await invoke('save_config', { cfg: CFG });
    } catch (e) {
      toast('保存失败：' + e);
    }
  }, delay);
}

async function persistNow() {
  clearTimeout(saveTimer);
  dirty = false;
  await invoke('save_config', { cfg: CFG });
}

/* 弹一个单行输入框（WebView2 里没有原生 prompt，只能自绘） */
function ask(title, initial, onOk) {
  const box = document.createElement('div');
  box.className = 'modal';
  box.innerHTML = `
    <div class="modal-box">
      <div class="modal-title"></div>
      <input class="ask-input" type="text" />
      <div class="modal-foot">
        <button class="btn ask-cancel">取消</button>
        <button class="btn ask-ok">确定</button>
      </div>
    </div>`;
  box.querySelector('.modal-title').textContent = title;
  const input = box.querySelector('.ask-input');
  input.value = initial || '';
  $('app').appendChild(box);
  input.focus();
  input.select();
  const close = () => box.remove();
  const ok = () => { const v = input.value; close(); onOk(v); };
  box.querySelector('.ask-ok').onclick = ok;
  box.querySelector('.ask-cancel').onclick = close;
  input.onkeydown = (e) => {
    if (e.key === 'Enter') ok();
    if (e.key === 'Escape') close();
  };
}

/* ───────────── 载入 ───────────── */
async function boot() {
  CFG = await invoke('config_json');
  SWATCHES = await invoke('theme_swatches');
  try { FLAGS = await invoke('runtime_flags'); } catch (_) { FLAGS = {}; }

  const ver = await invoke('bootstrap').then((b) => b && b.version).catch(() => '');
  if (ver) $('ver').textContent = 'v' + ver;

  fillThemes();
  fillCommon();
  fillTaskbar();

  const q = new URLSearchParams(location.search);
  const tab = q.get('tab');
  if (tab === 'taskbar') switchTab('taskbar');

  await refreshFlags();
}

function fillThemes() {
  const list = [{ v: '', t: '跟面板一致' }].concat(SWATCHES.map((s) => ({ v: s[0], t: s[1] })));
  // 面板配色没有「跟面板一致」，直接列 14 项
  const panelList = SWATCHES.map((s) => ({ v: s[0], t: s[1] }));
  fill($('fTheme'), panelList, CFG.theme);
  fill($('tkTheme'), list, CFG.taskbar.theme || '');
}

/* ───────────── 常规页 ───────────── */
function fillCommon() {
  const c = CFG;
  $('cLock').checked = !!c.locked;
  $('cTop').checked = !!c.always_on_top;
  $('cHeader').checked = !!c.show_header;
  $('cHover').checked = !!c.hover_activate;
  $('cPin').checked = !!c.taskbar_button;

  // 隐藏的按钮
  const hidden = (c.tiles || []).filter((t) => t.hidden === true);
  const btn = $('btnShowHidden');
  if (hidden.length) {
    btn.hidden = false;
    btn.textContent = `显示隐藏的按钮（${hidden.length}）`;
  } else {
    btn.hidden = true;
  }

  $('fShape').value = c.shape || 'square';
  const ratio = (c.extra && c.extra.custom_ratio) || '';
  $('fRatio').value = ratio;

  fill($('fScale'), SIZES.map((v) => {
    const f = v / 100;
    return { v: f, t: `${v}%` };
  }), String(c.scale || 1));

  // 「透明度」= 1 - 不透明度；配置里若不是整十，补一项让下拉如实显示
  const opacityList = (cur) => {
    const list = [0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100].map((v) => ({
      v: v,
      t: v === 0 ? '0%（不透明）' : (v === 100 ? '100%（全透明）' : pct(v)),
    }));
    if (!list.some((o) => o.v === cur)) {
      list.push({ v: cur, t: `${cur}%` });
      list.sort((a, b) => a.v - b.v);
    }
    return list;
  };

  const bgTrans = Math.round((1 - (c.background_opacity ?? 0.95)) * 100);
  fill($('fBg'), opacityList(bgTrans), String(bgTrans));

  const btnTrans = Math.round((1 - (c.button_opacity ?? 1)) * 100);
  fill($('fBtn'), opacityList(btnTrans), String(btnTrans));

  fill($('fFont'), FONTS.map((v) => ({ v: v, t: `${v} 号` })), String(Math.round(c.font_size || 10)));

  // 单个按钮下拉：按 siid 升序
  const tiles = [...(c.tiles || [])].sort((a, b) => a.siid - b.siid);
  fill($('fOne'), tiles.map((t) => ({
    v: t.siid,
    t: (t.note || t.name || ('通道 ' + t.siid)) + (t.hidden ? '（隐藏）' : ''),
  })), String(tiles.length ? tiles[0].siid : ''));

  $('cAutostart').checked = !!FLAGS.autostart;
  $('cService').checked = !!FLAGS.service_installed;

  $('hkState').textContent = c.hotkey ? `${c.hotkey} · 可用` : '未设置（点右边设置）';
  $('hkState').style.color = c.hotkey ? '#9FD3A8' : '#7C8698';

  $('fCols').value = c.grid.cols;
  $('fRows').value = c.grid.rows;

  $('fUser').value = c.user_id || '';
  $('fDid').value = c.did || '';
  $('fToken').value = c.pass_token || '';
}

function bindCommon() {
  const flag = (id, key) => {
    $(id).onchange = (e) => { CFG[key] = e.target.checked; persist(); };
  };
  flag('cLock', 'locked');
  flag('cTop', 'always_on_top');
  flag('cHeader', 'show_header');
  flag('cHover', 'hover_activate');
  flag('cPin', 'taskbar_button');

  $('btnShowHidden').onclick = async () => {
    const n = await invoke('show_hidden_tiles');
    CFG = await invoke('config_json');
    fillCommon();
    toast(`已恢复 ${n} 颗按钮`);
  };

  $('fTheme').onchange = (e) => { CFG.theme = e.target.value; persist(); };
  $('fShape').onchange = (e) => {
    CFG.shape = e.target.value;
    if (e.target.value === 'custom' && !(CFG.extra && CFG.extra.custom_ratio)) {
      $('fRatio').focus();
      toast('在右边填个比例，再点「应用」');
    }
    persist();
  };

  $('btnRatio').onclick = () => {
    const raw = ($('fRatio').value || '').trim();
    const m = raw.match(/^\s*(\d+(?:\.\d+)?)\s*[:：xX*×/]\s*(\d+(?:\.\d+)?)\s*$/);
    if (!m) { toast('写成 宽:高，例如 16:9'); return; }
    const w = parseFloat(m[1]), h = parseFloat(m[2]);
    if (!(w > 0 && h > 0)) { toast('两边都得是正数'); return; }
    CFG.extra = CFG.extra || {};
    CFG.extra.custom_ratio = raw.replace('：', ':');
    CFG.shape = 'custom';
    $('fShape').value = 'custom';
    // 单颗已设自定义的也一起换
    for (const t of CFG.tiles || []) {
      if (t.shape === 'custom') t.custom_ratio = CFG.extra.custom_ratio;
    }
    persist();
    toast('比例已应用');
  };

  $('fScale').onchange = (e) => { CFG.scale = parseFloat(e.target.value); persist(); };

  $('fBg').onchange = (e) => {
    CFG.background_opacity = 1 - Number(e.target.value) / 100;
    persist();
  };
  $('fBtn').onchange = (e) => {
    CFG.button_opacity = 1 - Number(e.target.value) / 100;
    persist();
  };
  $('fFont').onchange = (e) => { CFG.font_size = Number(e.target.value); persist(); };

  $('btnOneStyle').onclick = () => {
    const siid = Number($('fOne').value);
    const t = (CFG.tiles || []).find((x) => x.siid === siid);
    if (!t) { toast('先选一颗按钮'); return; }
    styleDialog(t);
  };

  // 自启 / 服务
  $('cAutostart').onchange = async (e) => {
    try {
      await invoke('set_autostart_flag', { enabled: e.target.checked });
      toast(e.target.checked ? '已设为开机自启' : '已取消开机自启');
    } catch (err) {
      toast('改不了：' + err);
      e.target.checked = !e.target.checked;
    }
    await refreshFlags();
  };

  $('cService').onchange = async (e) => {
    const want = e.target.checked;
    if (want) {
      try {
        await invoke('service_action', { action: 'install' });
        toast('守护服务已装好');
      } catch (err) {
        // 没管理员权限：拉起 UAC 再试一次
        try {
          await invoke('elevate_service', { action: 'install' });
          toast('已请求管理员权限，确认后服务就装上了');
        } catch (e2) {
          toast('装不上：' + err);
        }
      }
    } else {
      try {
        await invoke('service_action', { action: 'uninstall' });
        toast('守护服务已卸载');
      } catch (err) {
        try {
          await invoke('elevate_service', { action: 'uninstall' });
          toast('已请求管理员权限，确认后服务就卸了');
        } catch (e2) {
          toast('卸不掉：' + err);
        }
      }
    }
    setTimeout(refreshFlags, 1500);
  };

  $('btnHk').onclick = () => hotkeyDialog();

  $('fCols').onchange = $('fRows').onchange = () => {
    const cols = Math.max(1, Math.min(10, Number($('fCols').value) || 1));
    const rows = Math.max(1, Math.min(10, Number($('fRows').value) || 1));
    $('fCols').value = cols;
    $('fRows').value = rows;
    invoke('set_grid', { cols, rows }).catch((e) => toast('改不了：' + e));
  };

  $('btnSnap').onclick = () => invoke('snap_bottom_right').catch((e) => toast('' + e));
  $('btnRefresh').onclick = async () => {
    try { await invoke('refresh'); toast('已刷新'); } catch (e) { toast('刷新失败：' + e); }
  };
  $('btnCfgDir').onclick = () => invoke('open_config_dir').catch((e) => toast('' + e));
  $('btnRelogin').onclick = async () => {
    toast('正在重新登录…', 60000);
    try {
      const msg = await invoke('relogin');
      toast(msg, 2500);
    } catch (e) {
      toast('没登上：' + e, 4000);
    }
  };
  $('btnReloadCfg').onclick = async () => {
    try {
      await invoke('reload_config');
      CFG = await invoke('config_json');
      fillCommon();
      fillTaskbar();
      toast('配置已重新读取');
    } catch (e) { toast('' + e); }
  };
  $('btnQuit').onclick = () => invoke('quit_app');

  $('cShowToken').onchange = (e) => {
    $('fToken').type = e.target.checked ? 'text' : 'password';
  };

  const syncAcc = () => {
    CFG.user_id = $('fUser').value.trim();
    CFG.did = $('fDid').value.trim();
    CFG.pass_token = $('fToken').value.trim();
  };
  $('fUser').oninput = $('fDid').oninput = $('fToken').oninput = () => { syncAcc(); persist(400); };

  $('btnApplyAcc').onclick = async () => {
    syncAcc();
    try {
      await persistNow();
      toast('正在重连…', 60000);
      const msg = await invoke('relogin');
      toast(msg, 2500);
    } catch (e) {
      toast('没连上：' + e, 4000);
    }
  };

  $('btnTestDlg').onclick = () => invoke('open_test_dialog').catch((e) => toast('' + e));

  $('btnAccHelp').onclick = () => { $('modalHelp').hidden = false; };
  $('btnHelpClose').onclick = () => { $('modalHelp').hidden = true; };
  $('modalHelp').onclick = (e) => { if (e.target === $('modalHelp')) $('modalHelp').hidden = true; };
}

async function refreshFlags() {
  try {
    FLAGS = await invoke('runtime_flags');
  } catch (_) { return; }
  $('cAutostart').checked = !!FLAGS.autostart;
  $('cService').checked = !!FLAGS.service_installed;
}

/* 单颗按钮样式：名字 / 形状 / 自定义比例 / 字号 */
function styleDialog(t) {
  const box = document.createElement('div');
  box.className = 'modal';
  box.innerHTML = `
    <div class="modal-box">
      <div class="modal-title">按钮样式 · ${t.note || t.name || t.siid}</div>
      <div class="modal-body">
        <div class="row" style="margin-bottom:8px"><span class="cap">改名字</span><input class="s-name" type="text"></div>
        <div class="row" style="margin-bottom:8px"><span class="cap">形状</span>
          <select class="s-shape">
            <option value="">跟面板一致</option>
            <option value="square">正方形</option>
            <option value="circle">圆形</option>
            <option value="rect">横向 2:1</option>
            <option value="rect_v">竖向 1:2</option>
            <option value="custom">自定义比例</option>
          </select>
        </div>
        <div class="row" style="margin-bottom:8px"><span class="cap">比例</span><input class="s-ratio" type="text" placeholder="仅自定义时用，例如 3:2"></div>
        <div class="row"><span class="cap">字号</span><input class="s-font" type="number" min="6" max="40" step="1" placeholder="跟面板一致"></div>
      </div>
      <div class="modal-foot">
        <button class="btn s-cancel">取消</button>
        <button class="btn s-ok">确定</button>
      </div>
    </div>`;
  $('app').appendChild(box);
  box.querySelector('.s-name').value = t.name || '';
  box.querySelector('.s-shape').value = t.shape && t.shape !== '' ? (t.shape === 'custom' || t.shape ? t.shape : '') : '';
  box.querySelector('.s-ratio').value = t.custom_ratio || '';
  box.querySelector('.s-font').value = t.font_size != null ? t.font_size : '';
  const close = () => box.remove();
  box.querySelector('.s-cancel').onclick = close;
  box.querySelector('.s-ok').onclick = async () => {
    const patch = {
      name: box.querySelector('.s-name').value,
      shape: box.querySelector('.s-shape').value || 'square',
      custom_ratio: box.querySelector('.s-ratio').value.trim() || null,
      font_size: box.querySelector('.s-font').value ? Number(box.querySelector('.s-font').value) : null,
    };
    close();
    try {
      await invoke('update_tile', { siid: t.siid, patch });
      CFG = await invoke('config_json');
      fillCommon();
      fillTaskbar();
      toast('已保存');
    } catch (e) { toast('' + e); }
  };
}

/* 热键：按下组合就录进去（照原程序的 QKeySequenceEdit） */
function hotkeyDialog() {
  const box = document.createElement('div');
  box.className = 'modal';
  box.innerHTML = `
    <div class="modal-box">
      <div class="modal-title">呼出快捷键</div>
      <div class="modal-body">按下想要的组合键（必须带 Ctrl / Alt / Shift / Win 之一），回车确定，Esc 取消。</div>
      <div class="hk-cap" style="margin:10px 0;font-size:15px;color:#9FD3A8"></div>
      <div class="modal-foot">
        <button class="btn hk-clear">清空</button>
        <button class="btn hk-cancel">取消</button>
        <button class="btn hk-ok">确定</button>
      </div>
    </div>`;
  $('app').appendChild(box);
  const cap = box.querySelector('.hk-cap');
  let picked = CFG.hotkey || '';
  cap.textContent = picked || '（等待按键）';

  const close = () => { document.removeEventListener('keydown', onKey, true); box.remove(); };

  const onKey = (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (e.key === 'Escape') { close(); return; }
    if (e.key === 'Enter') { apply(); return; }
    const mods = [];
    if (e.ctrlKey) mods.push('Ctrl');
    if (e.altKey) mods.push('Alt');
    if (e.shiftKey) mods.push('Shift');
    if (e.metaKey) mods.push('Win');
    const k = e.key;
    if (['Control', 'Alt', 'Shift', 'Meta'].includes(k)) {
      cap.textContent = mods.join('+') + '+…';
      return;
    }
    // 后端只认 字母/数字/F1–F24（Windows 的 RegisterHotKey 那套 VK），别的键先不收
    if (!/^[a-z0-9]$/i.test(k) && !/^F([1-9]|1\d|2[0-4])$/.test(k)) {
      cap.textContent = '这个键不行，试试字母、数字或 F1–F24';
      return;
    }
    picked = [...mods, /^[a-z]$/i.test(k) ? k.toUpperCase() : k].join('+');
    cap.textContent = picked;
  };

  const apply = async () => {
    close();
    if (!picked) { toast('没录到组合键'); return; }
    try {
      const msg = await invoke('set_hotkey', { hotkey: picked });
      CFG.hotkey = picked;
      $('hkState').textContent = msg;
      $('hkState').style.color = '#9FD3A8';
      toast(msg);
    } catch (e) {
      toast('注册不上：' + e, 3000);
    }
  };

  document.addEventListener('keydown', onKey, true);
  box.querySelector('.hk-cancel').onclick = close;
  box.querySelector('.hk-ok').onclick = apply;
  box.querySelector('.hk-clear').onclick = async () => {
    close();
    try {
      const msg = await invoke('set_hotkey', { hotkey: '' });
      CFG.hotkey = '';
      $('hkState').textContent = '未设置（点右边设置）';
      $('hkState').style.color = '#7C8698';
      toast(msg);
    } catch (e) { toast('' + e); }
  };
}

/* ───────────── 任务栏页 ───────────── */
const SHAPE_OPTS = [
  { v: 'square', t: '方形' },
  { v: 'circle', t: '圆形' },
  { v: 'rect', t: '横向' },
  { v: 'rect_v', t: '竖向' },
];

function tbItems() {
  if (!CFG.taskbar.items) CFG.taskbar.items = [];
  return CFG.taskbar.items;
}

function itemName(key) {
  const it = tbItems().find((x) => x.key === key);
  const label = (it && it.label || '').trim();
  if (label) return label;
  if (key === 'panel') return '面板';
  if (key.startsWith('link:')) return linkFileName((it && it.path) || '') || '快捷方式';
  const t = (CFG.tiles || []).find((x) => String(x.siid) === String(key));
  if (!t) return key;
  return (t.note || t.name || key).trim();
}

/* 快捷方式的默认名字：目标文件名（去掉扩展名），文件夹取目录名 */
function linkFileName(path) {
  const p = (path || '').trim().replace(/[\\/]+$/, '');
  if (!p) return '';
  const last = p.split(/[\\/]/).pop() || '';
  return last.replace(/\.[^.\\/]+$/, '') || last;
}

function itemNote(key) {
  if (key === 'panel') return '打开/收起面板';
  const t = (CFG.tiles || []).find((x) => String(x.siid) === String(key));
  if (!t) return '';
  const note = (t.note || '').trim();
  // 灰字只在「跟上面那颗的名字不一样」时才显示，否则同一行写两遍
  if (note && note !== itemName(key)) return note;
  return '';
}

function fillTaskbar() {
  const tb = CFG.taskbar;
  fill($('tkTheme'), [{ v: '', t: '跟面板一致' }].concat(SWATCHES.map((s) => ({ v: s[0], t: s[1] }))), tb.theme || '');

  const op = tb.extra && tb.extra.opacity != null ? Math.round(tb.extra.opacity) : 100;
  const ops = [];
  for (let v = 100; v >= 40; v -= 10) ops.push({ v, t: pct(v) });
  if (!ops.some((o) => o.v === op)) ops.unshift({ v: op, t: pct(op) });
  fill($('tkOpacity'), ops, String(op));

  const fonts = [{ v: 0, t: '自动' }].concat(FONTS.map((v) => ({ v, t: `${v} 号` })));
  fill($('tkFont'), fonts, String(tb.font_px || 0));
  fill($('tkRows'), [{ v: 1, t: '单行' }, { v: 2, t: '双行' }], String(tb.rows || 2));

  renderCards();
}

function renderCards() {
  const wrap = $('cards');
  wrap.innerHTML = '';
  const tb = CFG.taskbar;
  const two = (tb.rows || 1) === 2;

  for (const it of tbItems()) {
    const card = document.createElement('div');
    card.className = 'card';

    // 第一行：勾 + 名字 + 备注灰字 + 上下移
    const l1 = document.createElement('div');
    l1.className = 'l1';

    const chk = document.createElement('input');
    chk.type = 'checkbox';
    chk.checked = !!it.show;
    chk.onchange = () => { it.show = chk.checked; persist(); };
    l1.appendChild(chk);

    const name = document.createElement('button');
    name.className = 'name';
    name.textContent = itemName(it.key);
    name.title = '单击改名';
    name.onclick = () => ask('这一颗在任务栏上叫什么', name.textContent, (v) => {
      it.label = (v || '').trim();
      name.textContent = itemName(it.key);
      persist();
    });
    l1.appendChild(name);

    const note = document.createElement('span');
    note.className = 'note';
    note.textContent = itemNote(it.key);
    note.title = note.textContent;
    l1.appendChild(note);

    const up = document.createElement('button');
    up.className = 'btn mv';
    up.textContent = '↑';
    up.onclick = () => moveItem(it, -1);
    l1.appendChild(up);

    const down = document.createElement('button');
    down.className = 'btn mv';
    down.textContent = '↓';
    down.onclick = () => moveItem(it, 1);
    l1.appendChild(down);

    // 第二行：上排/下排 · 形状 · 大小 · 单行/双行
    const l2 = document.createElement('div');
    l2.className = 'l2';

    const rowSel = document.createElement('select');
    rowSel.style.width = '76px';
    fill(rowSel, [{ v: 1, t: '上排' }, { v: 2, t: '下排' }], String(it.row || 1));
    rowSel.disabled = !two;
    rowSel.onchange = () => { it.row = Number(rowSel.value); persist(); };
    l2.appendChild(rowSel);

    const shapeSel = document.createElement('select');
    shapeSel.style.width = '84px';
    fill(shapeSel, SHAPE_OPTS, it.shape || 'square');
    shapeSel.onchange = () => { it.shape = shapeSel.value; persist(); };
    l2.appendChild(shapeSel);

    const sizeSel = document.createElement('select');
    sizeSel.style.width = '82px';
    fill(sizeSel, TB_SIZES.map((v) => ({ v, t: pct(v) })), String(Math.round((it.size || 1) * 100)));
    sizeSel.onchange = () => { it.size = Number(sizeSel.value) / 100; persist(); };
    l2.appendChild(sizeSel);

    const spanSel = document.createElement('select');
    spanSel.style.width = '76px';
    fill(spanSel, [{ v: 'queue', t: '双行' }, { v: 'single', t: '单行' }], it.span === 'single' ? 'single' : 'queue');
    spanSel.onchange = () => { it.span = spanSel.value; persist(); };
    l2.appendChild(spanSel);

    // 原程序这一格的顺序：上排/下排 · 形状 · 大小 · 单行/双行 · 左侧/右侧（只有快捷方式有）
    // 别的卡留一个同宽空位，好让各列对齐
    if (it.key.startsWith('link:')) {
      const sideSel = document.createElement('select');
      sideSel.style.width = '76px';
      fill(sideSel, [{ v: 'left', t: '左侧' }, { v: 'right', t: '右侧' }], (it.extra && it.extra.side) || 'right');
      sideSel.title = '这颗快捷方式站到开关按钮们的左边还是右边（左侧＝排在整队最前面）';
      sideSel.onchange = () => {
        if (!it.extra) it.extra = {};
        it.extra.side = sideSel.value;
        persist();
      };
      l2.appendChild(sideSel);
    } else {
      const pad = document.createElement('div');
      pad.className = 'pad';
      l2.appendChild(pad);
    }

    card.appendChild(l1);
    card.appendChild(l2);
    card.dataset.key = it.key;

    // 第三行：只有快捷方式有 —— 目标路径 + 换目标 / 换图标 / 移除
    if (it.key.startsWith('link:')) {
      const l3 = document.createElement('div');
      l3.className = 'l3';

      const pathTxt = document.createElement('div');
      pathTxt.className = 'path';
      pathTxt.textContent = (it.path || '').trim() || '还没选目标（点右边「程序…」或「文件夹…」）';
      pathTxt.title = pathTxt.textContent;
      l3.appendChild(pathTxt);

      const mk = (text, title, fn) => {
        const b = document.createElement('button');
        b.className = 'btn sm';
        b.textContent = text;
        b.title = title;
        b.onclick = fn;
        l3.appendChild(b);
        return b;
      };
      mk('程序…', '选一个程序或文件当目标', () => linkAction('link_choose', { key: it.key, dir: false }));
      mk('文件夹…', '选一个文件夹当目标', () => linkAction('link_choose', { key: it.key, dir: true }));
      mk('图标…', '给它换一张自己的图标', () => linkAction('link_pick_icon', { key: it.key }));
      mk('默认图标', '用回目标自己的系统图标', () => linkAction('link_set_icon', { key: it.key, icon: null }));
      const del = mk('移除', '从任务栏去掉这一颗（不动磁盘上的文件）', () => linkAction('link_remove', { key: it.key }));
      del.classList.add('danger');

      card.appendChild(l3);
      card.classList.add('has-link');
    }
    wrap.appendChild(card);
  }
}

/* 快捷方式类的操作都会自己写盘并回传最新配置：先把手上的改动落盘，再整份换新。 */
async function linkAction(cmd, args) {
  try {
    await persistNow();
  } catch (e) {
    toast('保存失败：' + e);
    return;
  }
  try {
    const next = await invoke(cmd, args);
    if (next && next.taskbar) {
      CFG = next;
    }
    fillTaskbar();
  } catch (e) {
    toast(String(e));
  }
}

function moveItem(it, delta) {
  const items = tbItems();
  const i = items.indexOf(it);
  const j = i + delta;
  if (i < 0 || j < 0 || j >= items.length) return;
  items.splice(i, 1);
  items.splice(j, 0, it);
  persist();
  renderCards();
}

function bindTaskbar() {
  $('tkTheme').onchange = (e) => { CFG.taskbar.theme = e.target.value; persist(); };
  $('tkOpacity').onchange = (e) => {
    CFG.taskbar.extra = CFG.taskbar.extra || {};
    CFG.taskbar.extra.opacity = Number(e.target.value);
    persist();
  };
  $('tkFont').onchange = (e) => { CFG.taskbar.font_px = Number(e.target.value); persist(); };
  $('tkRows').onchange = (e) => {
    CFG.taskbar.rows = Number(e.target.value);
    persist();
    renderCards();
  };

  $('tkAll').onclick = () => {
    for (const it of tbItems()) it.show = true;
    persist();
    renderCards();
  };
  $('tkNone').onclick = () => {
    for (const it of tbItems()) it.show = false;
    persist();
    renderCards();
  };
  $('tkReset').onclick = () => {
    CFG.taskbar.theme = '';
    CFG.taskbar.rows = 2;
    CFG.taskbar.font_px = 0;
    CFG.taskbar.extra = CFG.taskbar.extra || {};
    CFG.taskbar.extra.opacity = 100;
    for (const it of tbItems()) {
      it.shape = 'square';
      it.size = 1;
      it.row = 1;
      it.span = 'queue';
      it.label = '';
    }
    persist();
    fillTaskbar();
    toast('任务栏已恢复默认');
  };
  $('tkAddLink').onclick = () => linkAction('link_add', { dir: false });
}

/* ───────────── 页签 / 窗口按钮 ───────────── */
function switchTab(name) {
  for (const b of document.querySelectorAll('.tab')) {
    b.classList.toggle('active', b.dataset.tab === name);
  }
  $('page-common').classList.toggle('active', name === 'common');
  $('page-taskbar').classList.toggle('active', name === 'taskbar');
}

/* ───────────── 把文件拖进设置窗 ─────────────
   拖到某张快捷方式卡片上：第一份换成这条的目标、其余各追加一条；
   拖到别处：每份各追加一条（和 panel.py 的 _drop_link_paths 一致）。 */
async function bindFileDrop() {
  try {
    const { getCurrentWebview } = window.__TAURI__.webview;
    await getCurrentWebview().onDragDropEvent((ev) => {
      const p = ev.payload;
      if (!p || p.type !== 'drop' || !p.paths || !p.paths.length) return;
      const dpr = window.devicePixelRatio || 1;
      let key = null;
      if (p.position) {
        const el = document.elementFromPoint(p.position.x / dpr, p.position.y / dpr);
        const card = el && el.closest ? el.closest('.card') : null;
        if (card && card.dataset.key) {
          // 只有快捷方式卡片接文件，电源那几颗不接
          if (!card.dataset.key.startsWith('link:')) return;
          key = card.dataset.key;
        }
      }
      linkAction('link_drop', { key, paths: p.paths });
    });
  } catch (e) {
    console.warn('拖放没挂上', e);
  }
}

document.addEventListener('DOMContentLoaded', async () => {
  bindCommon();
  bindTaskbar();
  for (const b of document.querySelectorAll('.tab')) {
    b.onclick = () => switchTab(b.dataset.tab);
  }
  const close = () => appWindow.close();
  $('btnClose').onclick = close;
  $('btnCloseX').onclick = close;
  await boot();
  bindFileDrop();
});
