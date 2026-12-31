'use strict';

/* MiStripPanel 面板前端
   尺寸/配色/字号算法全部照 panel.py 的 _metrics / _cell_px / Tile.paintEvent 复刻，
   同一份 config.json 直接读得懂。 */

const OUTER = 14;      // 窗口到卡片的留白
const BOX_X = 14;      // 卡片左右内边距
const BOX_Y = 12;      // 卡片上下内边距
const BORDER = 1;
const DRAG_MIN = 5;
const SHAPE_BASE = { square: [60, 60], circle: [60, 60], rect: [88, 44], rect_v: [44, 88] };

const tauri = window.__TAURI__;
const invoke = tauri.core.invoke;
const listen = tauri.event.listen;
const appWindow = tauri.window.getCurrentWindow();

const $ = (id) => document.getElementById(id);
const cardEl = $('card');
const headerEl = $('header');
const titleEl = $('title');
const dotEl = $('dot');
const lineEl = $('line');
const boardEl = $('board');
const menuEl = $('menu');
const editorEl = $('editor');
const editorCap = $('editorCap');
const editorInput = $('editorInput');
const toastEl = $('toast');

const S = {
  boot: null,
  values: {},
  tiles: [],
  theme: 'fresh',
  swatches: [],
  locked: false,
  showHeader: false,
  menuOpen: false,
  hover: null,
};

/* ---------------- 颜色工具 ---------------- */
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const rgb = (a) => `rgb(${a[0]},${a[1]},${a[2]})`;
function rgba(a, alphaOverride) {
  if (!a || !a.length) return 'rgba(0,0,0,0)';
  const alpha = alphaOverride !== undefined ? alphaOverride : (a.length > 3 ? a[3] / 255 : 1);
  return `rgba(${a[0]},${a[1]},${a[2]},${Number(alpha).toFixed(3)})`;
}
function parseRatio(text, fallback = [3, 1]) {
  const m = String(text || '').match(/(\d+(?:\.\d+)?)\s*[:：]\s*(\d+(?:\.\d+)?)/);
  if (!m) return fallback;
  const a = Number(m[1]);
  const b = Number(m[2]);
  if (!(a > 0) || !(b > 0)) return fallback;
  return [a, b];
}

function applyPalette(p) {
  const st = document.documentElement.style;
  st.setProperty('--card-1', rgb(p.card_stops[0]));
  st.setProperty('--card-2', rgb(p.card_stops[1]));
  st.setProperty('--card-3', rgb(p.card_stops[2]));
  st.setProperty('--card-radius', `${p.card_radius}px`);
  st.setProperty('--title', p.title);
  st.setProperty('--hint', p.hint);
  st.setProperty('--dot-idle', p.dot_idle);
  st.setProperty('--shadow', rgba(p.shadow, 0.9));

  st.setProperty('--off-1', rgb(p.off_stops[0]));
  st.setProperty('--off-2', rgb(p.off_stops[1]));
  st.setProperty('--off-3', rgb(p.off_stops[2]));
  st.setProperty('--off-text', p.off_text);
  st.setProperty('--off-light', rgba(p.off_light));
  st.setProperty('--off-dark', rgba(p.off_dark));

  st.setProperty('--on-1', rgb(p.on_stops[0]));
  st.setProperty('--on-2', rgb(p.on_stops[1]));
  st.setProperty('--on-3', rgb(p.on_stops[2]));
  st.setProperty('--on-text', p.on_text);
  st.setProperty('--on-light', rgba(p.on_light));
  st.setProperty('--on-dark', rgba(p.on_dark));
  st.setProperty('--glow', p.glow ? rgba(p.glow) : rgba(p.on_stops[1].concat([110])));

  st.setProperty('--menu-bg', p.menu_bg);
  st.setProperty('--menu-fg', p.menu_fg);
  st.setProperty('--menu-border', p.menu_border);
  st.setProperty('--menu-accent', p.menu_accent);

  // 卡片背景透明度（background_opacity），边框透明度不超过它
  const bg = clamp(Number(S.boot ? S.boot.bgOpacity : 0.95), 0, 1);
  const borderA = Math.min(clamp((p.card_border_alpha || 0) / 255, 0, 1), bg);
  st.setProperty('--card-1', rgba(p.card_stops[0], bg));
  st.setProperty('--card-2', rgba(p.card_stops[1], bg));
  st.setProperty('--card-3', rgba(p.card_stops[2], bg));
  st.setProperty('--card-border', rgba(p.card_border, borderA));
  // 全透明时（bg=0）边框与阴影会留下黑边，必须一起收掉，否则看着像没透明
  if (bg <= 0.002) {
    st.setProperty('--card-border', 'transparent');
    st.setProperty('--shadow', 'transparent');
  }
}

/* ---------------- 尺寸：完全照 panel.py ---------------- */
function gridCfg() {
  return S.boot.grid;
}

function panelScale() {
  return clamp(Number(S.boot.scale) || 1, 0.2, 2.5);
}

function customBase(ratioText) {
  const [a, b] = parseRatio(ratioText || S.boot.customRatio || '3:1');
  const height = 44;
  const width = Math.round((height * a) / b);
  return [clamp(width, 18, 420), height];
}

/** 当前缩放下的 列数 / 格宽 / 格高 / 间距（panel.py::_metrics） */
function metrics() {
  const g = gridCfg();
  const cols = Math.max(1, Number(g.cols) || 3);
  let baseW = Math.max(40, Number(g.cellWidth) || 76);
  let baseH = Math.max(28, Number(g.cellHeight) || 46);
  const shape = String(S.boot.shape || 'square').toLowerCase();
  const sc = panelScale();
  if (shape === 'rect') baseW = baseH * 2;
  else if (shape === 'rect_v') baseW = Math.max(28, Math.floor(baseH / 2));
  else if (shape === 'circle') baseH = baseW;
  else if (shape === 'custom') [baseW, baseH] = customBase(S.boot.customRatio);
  return {
    cols,
    cw: Math.max(12, Math.round(baseW * sc)),
    ch: Math.max(10, Math.round(baseH * sc)),
    gap: g.gap ? Math.round(Number(g.gap) * sc) : 0,
  };
}

/** 单颗按钮的像素宽高与圆角（panel.py::_cell_px） */
function cellPx(t) {
  const shape = String(t.shape || S.boot.shape || 'square').toLowerCase();
  let baseW;
  let baseH;
  if (shape === 'custom') [baseW, baseH] = customBase(t.ratio || S.boot.customRatio);
  else [baseW, baseH] = SHAPE_BASE[shape] || SHAPE_BASE.square;
  const own = clamp(Number(t.scale) || 1, 0.4, 2.5);
  const sc = panelScale() * own;
  const w = Math.max(12, Math.round(baseW * sc));
  const h = Math.max(10, Math.round(baseH * sc));
  const factor = Number(S.boot.palette.radius_factor) || 0.13;
  const radius = shape === 'circle' ? Math.floor(w / 2) : Math.max(5, Math.round(Math.min(w, h) * factor));
  return { w, h, radius: Math.min(radius, w / 2, h / 2), shape };
}

/** 画布大小：先按几乘几，再由按钮撑大（panel.py::_layout_tiles） */
function canvasSize() {
  const m = metrics();
  const g = gridCfg();
  let w = m.cols * (m.cw + m.gap) - m.gap;
  let h = Math.max(1, Number(g.rows) || 3) * (m.ch + m.gap) - m.gap;
  const unit = panelScale();
  for (const t of S.tiles) {
    const box = cellPx(t);
    const px = Math.max(0, Math.round((Number(t.x) || 0) * unit));
    const py = Math.max(0, Math.round((Number(t.y) || 0) * unit));
    w = Math.max(w, px + box.w);
    h = Math.max(h, py + box.h);
  }
  if (!S.tiles.length) {
    w = Math.max(w, 190);
    h = Math.max(h, 52);
  }
  return { w: Math.max(40, w), h: Math.max(20, h) };
}

let fitTimer = 0;
function fitWindow(extraW = 0, extraH = 0) {
  clearTimeout(fitTimer);
  fitTimer = setTimeout(() => {
    const w = Math.ceil(Math.max(cardEl.offsetWidth + OUTER * 2, extraW + OUTER * 2));
    const h = Math.ceil(Math.max(cardEl.offsetHeight + OUTER * 2, extraH + OUTER * 2));
    invoke('log_client', { msg: `fit ${w}x${h} card=${cardEl.offsetWidth}x${cardEl.offsetHeight}` }).catch(() => {});
    invoke('fit_window', { width: w, height: h }).catch(() => {});
  }, 16);
}

/* ---------------- 文字 ---------------- */
const measureCanvas = document.createElement('canvas');
const measureCtx = measureCanvas.getContext('2d');

function fontPx(t, rect) {
  const base = Math.max(5, Math.round(Number(S.boot.fontSize) * panelScale()));
  const own = clamp(Number(t.scale) || 1, 0.4, 2.5);
  let px = t.fontSize && t.fontSize > 0
    ? Math.max(5, Math.round(t.fontSize * panelScale() * own))
    : Math.max(5, Math.round(base * own));
  px = Math.max(5, Math.min(px, rect.h - 4));
  return px;
}

function fitFont(t, text, rect, px) {
  let size = px;
  if (t.textDir === 'v') {
    size = Math.max(6, Math.min(size, rect.w - 6));
    const chars = [...text].filter((c) => !/\s/.test(c));
    const total = chars.length * size * 1.06;
    const room = rect.h - 8;
    if (total > room && room > 10) size = Math.max(5, Math.floor((size * room) / total));
    return size;
  }
  measureCtx.font = `700 ${size}px "Microsoft YaHei UI", "Microsoft YaHei", sans-serif`;
  const avail = rect.w - 10;
  const width = measureCtx.measureText(text).width;
  if (width > avail && avail > 8) size = Math.max(5, Math.floor((size * avail) / width));
  return size;
}

function tileLabel(t) {
  const name = (t.name || '').trim();
  if (name) return name;
  const note = (t.note || '').trim();
  if (note) return note;
  return `第 ${t.siid} 路`;
}

/* ---------------- 渲染 ---------------- */
function render() {
  boardEl.innerHTML = '';
  const canvas = canvasSize();
  // 卡片宽度自己定，不能靠窗口撑（窗口是靠这里算出来的）
  cardEl.style.width = `${canvas.w + BOX_X * 2 + BORDER * 2}px`;
  boardEl.style.width = `${canvas.w}px`;
  boardEl.style.height = `${canvas.h}px`;

  if (!S.tiles.length) {
    const empty = document.createElement('div');
    empty.className = 'empty';
    empty.textContent = S.boot.has_account
      ? '还没有配置插孔。\n右键 → 添加一路，或打开配置目录改 config.json。'
      : '还没有配置插孔。\n先在设置里填小米账号，再识别插排的几路。';
    boardEl.appendChild(empty);
    fitWindow();
    return;
  }

  const unit = panelScale();
  for (const t of S.tiles) {
    const box = cellPx(t);
    const div = document.createElement('div');
    div.className = 'tile';
    div.dataset.siid = String(t.siid);
    div.style.width = `${box.w}px`;
    div.style.height = `${box.h}px`;
    div.style.left = `${Math.max(0, Math.round((Number(t.x) || 0) * unit))}px`;
    div.style.top = `${Math.max(0, Math.round((Number(t.y) || 0) * unit))}px`;
    div.style.borderRadius = `${box.radius}px`;
    const opacity = clamp(Number(S.boot.btnOpacity), 0, 1);
    if (opacity < 1) div.style.opacity = String(opacity);

    const text = tileLabel(t);
    const lbl = document.createElement('span');
    lbl.className = 'lbl';
    const px = fitFont(t, text, box, fontPx(t, box));
    if (t.textDir === 'v') {
      lbl.classList.add('v');
      for (const ch of [...text].filter((c) => !/\s/.test(c))) {
        const i = document.createElement('i');
        i.textContent = ch;
        lbl.appendChild(i);
      }
    } else {
      lbl.textContent = text;
    }
    lbl.style.fontSize = `${px}px`;
    if (t.fontColor) lbl.style.color = t.fontColor;
    if (t.fontFamily) lbl.style.fontFamily = `"${t.fontFamily}"`;
    div.appendChild(lbl);

    boardEl.appendChild(div);
    bindTile(div, t);
  }
  paint();
  fitWindow();
  const dbg = getComputedStyle(cardEl);
  invoke('log_client', {
    msg:
      `canvas=${canvas.w}x${canvas.h} cardW=${cardEl.style.width} ` +
      `bg=${dbg.backgroundImage.slice(0, 90)} | ` +
      S.tiles.map((t) => `s${t.siid}@${t.x},${t.y} ${cellPx(t).w}x${cellPx(t).h}`).join(' · '),
  }).catch(() => {});
}

function paint() {
  for (const div of boardEl.querySelectorAll('.tile')) {
    const siid = Number(div.dataset.siid);
    div.classList.toggle('on', !!S.values[siid]);
  }
  const boot = S.boot;
  if (!boot) return;
  dotEl.className = 'dot';
  if (!boot.has_account) {
    dotEl.title = '还没填小米账号';
    return;
  }
  if (boot.health) {
    dotEl.classList.add('ok');
    dotEl.title = '已连上';
  } else {
    dotEl.classList.add('bad');
    dotEl.title = boot.error || '连不上云端';
  }
}

function applyChrome() {
  const boot = S.boot;
  const canvas = canvasSize();
  document.body.classList.toggle('locked', !!S.locked);
  titleEl.textContent = boot.title || '显示器电源';
  titleEl.style.fontSize = `${clamp(Math.round(canvas.w / 22), 9, 18)}px`;
  headerEl.classList.toggle('hidden', !S.showHeader);
  lineEl.classList.toggle('hidden', !S.showHeader);
  boardEl.style.cursor = S.locked ? 'default' : '';
  fitWindow();
}

function rebuild() {
  applyChrome();
  render();
}

/* ---------------- 右下角手柄：拖它增减格子数 ---------------- */
let gripBound = false;
function bindGrip() {
  if (gripBound) return;
  const grip = $('grip');
  if (!grip) return;
  gripBound = true;
  let drag = null;

  grip.addEventListener('pointerdown', (ev) => {
    if (S.locked) {
      toast('先取消「固定位置」才能拖格子');
      return;
    }
    ev.preventDefault();
    ev.stopPropagation();
    try { grip.setPointerCapture(ev.pointerId); } catch (_) {}
    const m = metrics();
    drag = {
      sx: ev.screenX, sy: ev.screenY,
      cols: m.cols,
      rows: Math.max(1, Number(S.boot.grid.rows) || 3),
      stepX: Math.max(6, m.cw + m.gap),
      stepY: Math.max(6, m.ch + m.gap),
      w0: cardEl.offsetWidth,
      h0: cardEl.offsetHeight,
    };
    grip.classList.add('on');
  });

  grip.addEventListener('pointermove', (ev) => {
    if (!drag) return;
    const dpr = window.devicePixelRatio || 1;
    const dx = (ev.screenX - drag.sx) / dpr;
    const dy = (ev.screenY - drag.sy) / dpr;
    const cols = clamp(Math.round((drag.w0 + dx) / drag.stepX), 1, 10);
    const rows = clamp(Math.round((drag.h0 + dy) / drag.stepY), 1, 10);
    if (cols === (Number(S.boot.grid.cols) || 0) && rows === (Number(S.boot.grid.rows) || 0)) return;
    S.boot.grid.cols = cols;
    S.boot.grid.rows = rows;
    rebuild();
  });

  const finish = async (ev) => {
    if (!drag) return;
    drag = null;
    grip.classList.remove('on');
    try { grip.releasePointerCapture(ev.pointerId); } catch (_) {}
    const cols = Number(S.boot.grid.cols) || 3;
    const rows = Number(S.boot.grid.rows) || 3;
    try {
      await invoke('set_grid', { cols, rows });
    } catch (e) {
      toast(shortErr(e));
    }
  };
  grip.addEventListener('pointerup', finish);
  grip.addEventListener('pointercancel', finish);
}

/* ---------------- 开关 ---------------- */
function shortErr(e) {
  const s = String(e && e.message ? e.message : e);
  return s.replace(/^Error:\s*/, '');
}

async function toggle(siid, div) {
  if (div) div.classList.add('busy');
  try {
    const r = await invoke('toggle', { siid });
    S.values[r.siid] = r.value;
    S.boot.health = true;
    S.boot.error = null;
  } catch (e) {
    toast(shortErr(e));
    S.boot.health = false;
    S.boot.error = shortErr(e);
  } finally {
    if (div) div.classList.remove('busy');
    paint();
  }
}

async function refreshNow(quiet) {
  try {
    const map = await invoke('refresh');
    for (const k of Object.keys(map)) S.values[Number(k)] = !!map[k];
    S.boot.health = true;
    S.boot.error = null;
    paint();
    if (!quiet) toast('已刷新');
  } catch (e) {
    S.boot.health = false;
    S.boot.error = shortErr(e);
    paint();
    if (!quiet) toast(shortErr(e));
  }
}

/* ---------------- 拖动 / 点击 ---------------- */
function bindTile(div, t) {
  div.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    if (S.menuOpen) closeMenu();
    if (S.locked) return;
    div.setPointerCapture(e.pointerId);
    const start = { x: e.clientX, y: e.clientY, left: div.offsetLeft, top: div.offsetTop, moved: false };

    const onMove = (ev) => {
      const dx = ev.clientX - start.x;
      const dy = ev.clientY - start.y;
      if (!start.moved && Math.abs(dx) + Math.abs(dy) < DRAG_MIN) return;
      start.moved = true;
      div.classList.add('dragging');
      div.style.left = `${Math.max(0, Math.min(start.left + dx, boardEl.offsetWidth - div.offsetWidth))}px`;
      div.style.top = `${Math.max(0, Math.min(start.top + dy, boardEl.offsetHeight - div.offsetHeight))}px`;
    };

    const onUp = async () => {
      div.removeEventListener('pointermove', onMove);
      div.removeEventListener('pointerup', onUp);
      div.removeEventListener('pointercancel', onUp);
      div.classList.remove('dragging');
      if (!start.moved) {
        toggle(t.siid, div);
        return;
      }
      const unit = panelScale();
      const nx = Math.round(div.offsetLeft / unit);
      const ny = Math.round(div.offsetTop / unit);
      t.x = nx;
      t.y = ny;
      try {
        await invoke('save_layout', { tiles: [{ siid: t.siid, x: nx, y: ny, scale: t.scale, hidden: false }] });
      } catch (e) {
        toast(shortErr(e));
      }
    };

    div.addEventListener('pointermove', onMove);
    div.addEventListener('pointerup', onUp);
    div.addEventListener('pointercancel', onUp);
  });

  div.addEventListener('contextmenu', (e) => {
    e.preventDefault();
    e.stopPropagation();
    openTileMenu(t, e.clientX, e.clientY);
  });
}

document.addEventListener('mousedown', (e) => {
  if (S.menuOpen && !e.target.closest('.menu') && !e.target.closest('.editor')) closeMenu();
  if (e.button !== 0) return;
  if (e.target.closest('.tile') || e.target.closest('.menu') || e.target.closest('.editor')) return;
  if (S.locked) return;
  appWindow.startDragging().catch(() => {});
});

document.addEventListener('contextmenu', (e) => {
  if (e.target.closest('.menu') || e.target.closest('.editor')) {
    e.preventDefault();
    return;
  }
  if (e.target.closest('.tile')) return;
  e.preventDefault();
  openPanelMenu(e.clientX, e.clientY);
});

/* 鼠标悬停在某一颗上、按方向键微调位置（Shift 一次 10 像素），照 panel.py */
let nudgeSaveTimer = 0;
document.addEventListener('pointermove', (e) => {
  const el = e.target && e.target.closest ? e.target.closest('.tile') : null;
  S.hover = el ? Number(el.dataset.siid) : null;
});

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    closeMenu();
    closeEditor();
  }
  if (e.key === 'F5') {
    e.preventDefault();
    refreshNow(false);
  }
  if (e.key.startsWith('Arrow') && S.hover != null && !S.locked) {
    const t = S.tiles.find((x) => x.siid === S.hover);
    if (!t) return;
    e.preventDefault();
    const step = (e.shiftKey ? 10 : 1) / Math.max(0.2, panelScale());
    if (e.key === 'ArrowLeft') t.x = Math.max(0, Math.round((Number(t.x) || 0) - step));
    else if (e.key === 'ArrowRight') t.x = Math.round((Number(t.x) || 0) + step);
    else if (e.key === 'ArrowUp') t.y = Math.max(0, Math.round((Number(t.y) || 0) - step));
    else if (e.key === 'ArrowDown') t.y = Math.round((Number(t.y) || 0) + step);
    rebuild();
    clearTimeout(nudgeSaveTimer);
    nudgeSaveTimer = setTimeout(() => {
      const tt = S.tiles.find((x) => x.siid === S.hover);
      if (!tt) return;
      invoke('save_layout', {
        tiles: [{ siid: tt.siid, x: tt.x, y: tt.y, scale: tt.scale, hidden: false }],
      }).catch(() => {});
    }, 320);
  }
});

/* Ctrl+滚轮缩放整块面板（与 Python 版一致：0.06 一档，钳在 0.6~2.5） */
let scaleSaveTimer = null;
document.addEventListener(
  'wheel',
  (e) => {
    if (!e.ctrlKey) return;
    e.preventDefault();
    const next = clamp(panelScale() + (e.deltaY < 0 ? 0.06 : -0.06), 0.6, 2.5);
    if (Math.abs(next - panelScale()) < 0.001) return;
    S.boot.scale = next;
    rebuild();
    clearTimeout(scaleSaveTimer);
    scaleSaveTimer = setTimeout(() => {
      invoke('set_scale', { scale: panelScale() }).catch(() => {});
    }, 260);
  },
  { passive: false }
);

/* ---------------- 菜单 ---------------- */
/** 二级菜单（Python 版的 ▸ 子菜单）：定位到父项右侧，超边界翻到左边 */
function openFly(parent, items) {
  document.querySelectorAll('.menu.fly').forEach((e) => e.remove());
  const fly = document.createElement('div');
  fly.className = 'menu fly';
  (menuEl.parentElement || document.body).appendChild(fly);
  buildMenu(items, 0, 0, { host: fly, noFit: true });
  const r = parent.getBoundingClientRect();
  const fr = fly.getBoundingClientRect();
  let left = r.right - 2;
  if (left + fr.width > window.innerWidth - 4) left = Math.max(4, r.left - fr.width + 2);
  let top = r.top - 6;
  if (top + fr.height > window.innerHeight - 4) top = Math.max(4, window.innerHeight - fr.height - 6);
  fly.style.left = `${left}px`;
  fly.style.top = `${top}px`;
  return fly;
}

function buildMenu(items, x, y, opt) {
  const o = opt || {};
  const host = o.host || menuEl;
  host.innerHTML = '';
  for (const it of items) {
    if (it.sep) {
      const s = document.createElement('div');
      s.className = 'sep';
      host.appendChild(s);
      continue;
    }
    if (it.header) {
      const h = document.createElement('div');
      h.className = 'hd';
      h.textContent = it.header;
      host.appendChild(h);
      continue;
    }
    if (it.custom) {
      host.appendChild(it.custom);
      continue;
    }
    const d = document.createElement('div');
    d.className = 'it' + (it.danger ? ' danger' : '') + (it.disabled ? ' dis' : '') + (it.sub ? ' sub' : '');
    const t1 = document.createElement('span');
    t1.className = 'tx';
    t1.textContent = (it.check !== undefined ? (it.check ? '✔ ' : '　') : '') + it.text;
    d.appendChild(t1);
    if (it.sub) {
      const ar = document.createElement('span');
      ar.className = 'k';
      ar.textContent = '▸';
      d.appendChild(ar);
      const fire = (ev) => {
        if (ev) ev.stopPropagation();
        openFly(d, it.sub);
      };
      d.addEventListener('mouseenter', fire);
      d.addEventListener('click', (ev) => ev.stopPropagation());
      d.addEventListener('mouseup', fire);
      host.appendChild(d);
      continue;
    }
    if (it.key) {
      const k = document.createElement('span');
      k.className = 'k';
      k.textContent = it.key;
      d.appendChild(k);
    }
    if (!it.disabled) {
      d.addEventListener('click', (ev) => {
        ev.stopPropagation();
        closeMenu();
        if (it.fn) it.fn();
      });
    }
    host.appendChild(d);
  }
  if (o.noFit) {
    host.classList.add('show');
    return;
  }
  host.style.left = `${x}px`;
  host.style.top = `${y}px`;
  host.classList.add('show');
  S.menuOpen = true;

  const rect = host.getBoundingClientRect();
  const cardRect = cardEl.getBoundingClientRect();
  const needW = Math.max(rect.right + 8, cardRect.right);
  const needH = Math.max(rect.bottom + 8, cardRect.bottom);
  invoke('fit_window', { width: Math.ceil(needW + OUTER), height: Math.ceil(needH + OUTER) }).catch(() => {});
  requestAnimationFrame(() => {
    const r2 = host.getBoundingClientRect();
    if (r2.right > window.innerWidth - 4) host.style.left = `${Math.max(4, window.innerWidth - r2.width - 6)}px`;
    if (r2.bottom > window.innerHeight - 4) host.style.top = `${Math.max(4, window.innerHeight - r2.height - 6)}px`;
  });
}

function closeMenu() {
  document.querySelectorAll('.menu.fly').forEach((e) => e.remove());
  if (!S.menuOpen) return;
  menuEl.classList.remove('show');
  S.menuOpen = false;
  fitWindow();
}

const SHAPE_NAME = { square: '方角', round: '圆角胶囊', circle: '圆形', custom: '自定义比例', rect: '横向长方', rect_v: '竖向长方' };
const SHAPE_NEXT = { square: 'circle', circle: 'rect', rect: 'rect_v', rect_v: 'custom', custom: 'square' };

async function patchTile(t, patch) {
  try {
    await invoke('update_tile', { siid: t.siid, patch });
    if ('name' in patch) t.name = patch.name;
    if ('note' in patch) t.note = patch.note;
    if ('shape' in patch) t.shape = patch.shape;
    if ('scale' in patch) t.scale = patch.scale;
    if ('custom_ratio' in patch) t.ratio = patch.custom_ratio;
    if ('text_dir' in patch) t.textDir = patch.text_dir;
    if ('font_size' in patch) t.fontSize = patch.font_size;
    if ('font_color' in patch) t.fontColor = patch.font_color;
    rebuild();
  } catch (e) {
    toast(shortErr(e));
  }
}

/** 逐格挪（panel.py::_move）：步长按当前缩放折算，位置仍是自由坐标 */
function moveTile(t, drow, dcol) {
  const m = metrics();
  const unit = clamp(panelScale(), 0.2, 2.5);
  const stepX = (m.cw + m.gap) / unit;
  const stepY = (m.ch + m.gap) / unit;
  const x = Math.round(Math.max(0, (Number(t.x) || 0) + dcol * stepX) * 100) / 100;
  const y = Math.round(Math.max(0, (Number(t.y) || 0) + drow * stepY) * 100) / 100;
  t.x = x;
  t.y = y;
  patchTile(t, { x, y });
}

/** 按钮右键菜单：与 panel.py::_tile_menu 一一对应，锁定后整张菜单不给弹 */
function openTileMenu(t, x, y) {
  if (S.locked) {
    toast('面板已锁定，先解锁再改按钮');
    return;
  }
  const items = [
    { header: `${tileLabel(t)}  ·  第 ${t.siid} 路` },
    { text: '重命名…', fn: () => editText('这一颗按钮叫什么', t.name || '', (v) => patchTile(t, { name: v })) },
    {
      text: '改插孔号…',
      fn: () =>
        editText('这一路对应插排的第几路（1–20）', String(t.siid), async (v) => {
          const n = parseInt(v, 10);
          if (!(n >= 1 && n <= 20)) return toast('要填 1 到 20 之间的整数');
          if (n === t.siid) return;
          try {
            await invoke('change_siid', { from: t.siid, to: n });
            await loadBoot();
          } catch (e) {
            toast(shortErr(e));
          }
        }),
    },
    {
      text: '闪烁识别（断电 3 秒）',
      fn: async () => {
        try {
          await invoke('flash', { siid: t.siid });
          toast('已断电 3 秒，看哪颗灯灭了');
        } catch (e) {
          toast(shortErr(e));
        }
        setTimeout(() => refreshNow(true), 900);
      },
    },
    {
      text: '隐藏此按钮',
      fn: async () => {
        try {
          await invoke('update_tile', { siid: t.siid, patch: { hidden: true } });
          S.tiles = S.tiles.filter((it) => it.siid !== t.siid);
          rebuild();
        } catch (e) {
          toast(shortErr(e));
        }
      },
    },
    { text: '按钮样式…', fn: () => openStyleDialog(t) },
    { text: '恢复默认样式', fn: () => resetTileStyle(t) },
    { sep: true },
    { text: '上移', fn: () => moveTile(t, -1, 0) },
    { text: '下移', fn: () => moveTile(t, 1, 0) },
    { text: '左移', fn: () => moveTile(t, 0, -1) },
    { text: '右移', fn: () => moveTile(t, 0, 1) },
    { sep: true },
    { text: '立即刷新', key: 'F5', fn: () => refreshNow(false) },
    { text: '退出', danger: true, fn: () => invoke('quit_app') },
  ];
  buildMenu(items, x, y);
}

/** 面板右键菜单：照 panel.py::_settings_menu 的条目与措辞逐条抄 */
function openPanelMenu(x, y) {
  const b = S.boot;
  const hiddenCount = Number(b && b.hiddenCount ? b.hiddenCount : 0);
  const items = [];

  if (hiddenCount) {
    items.push({ text: `显示隐藏的按钮（${hiddenCount}）`, fn: () => showHidden() });
    items.push({ sep: true });
  }
  items.push({ text: '固定位置（锁定后不可拖动）', check: S.locked, fn: () => setLock(!S.locked) });
  items.push({ text: '总在最前（压在其他窗口之上）', check: !!b.alwaysOnTop, fn: () => toggleFlag('always_on_top', !b.alwaysOnTop) });
  items.push({ text: '显示标题栏', check: !!S.showHeader, fn: () => toggleFlag('show_header', !S.showHeader) });
  items.push({
    text: '呼出快捷键…',
    key: b.hotkey ? `${b.hotkey} · 可用` : '未设置',
    fn: () => editText('呼出/收起面板的快捷键（例如 Ctrl+Alt+F9）', b.hotkey || '', async (v) => {
      try {
        await invoke('set_hotkey', { hotkey: v.trim() });
        b.hotkey = v.trim();
        toast('快捷键已更新');
      } catch (e) {
        toast(shortErr(e));
      }
    }),
  });
  items.push({ text: '鼠标悬停按钮时，方向键微调位置', check: !!b.hoverActivate, fn: () => setLook('hover_activate', !b.hoverActivate) });
  items.push({ sep: true });

  // 配色风格 ▸
  items.push({
    text: '配色风格',
    sub: S.swatches.map(([k, name]) => ({ text: name, check: k === S.theme, fn: () => switchTheme(k) })),
  });
  items.push({ sep: true });

  // 背景透明度 ▸（0% = 不透明，100% = 全透明）
  const bgNow = Math.round((1 - Number(b.bgOpacity || 0)) * 100);
  items.push({
    text: '背景透明度',
    sub: [0, 20, 30, 40, 50, 60, 70, 80, 90, 100].map((pct) => ({
      text: pct === 0 ? '0%（不透明）' : pct === 100 ? '100%（全透明）' : `${pct}%`,
      check: Math.abs(bgNow - pct) <= 3,
      fn: () => setLook('background_opacity', Math.round((1 - pct / 100) * 1000) / 1000),
    })),
  });

  // 按钮透明度 ▸
  const btnNow = Math.round((1 - Number(b.btnOpacity || 1)) * 100);
  items.push({
    text: '按钮透明度',
    sub: [0, 20, 30, 40, 50, 60, 70, 80, 90, 100].map((pct) => ({
      text: pct === 0 ? '0%（不透明）' : pct === 100 ? '100%（全透明）' : `${pct}%`,
      check: Math.abs(btnNow - pct) <= 3,
      fn: () => setLook('button_opacity', Math.round((1 - pct / 100) * 1000) / 1000),
    })),
  });

  // 面板缩放 ▸
  const zoomNow = Math.round(panelScale() * 100);
  const zoomSub = [20, 30, 40, 50, 60, 70, 85, 100, 125, 150, 175, 200].map((pct) => ({
    text: `${pct}%`,
    check: Math.abs(zoomNow - pct) < 3,
    fn: () => setScale(pct / 100),
  }));
  zoomSub.push({ sep: true });
  zoomSub.push({ text: '提示：拖面板右边/下边/右下角可增减格子', disabled: true });
  items.push({ text: '面板缩放', sub: zoomSub });

  items.push({ text: '移到屏幕右下角', fn: () => invoke('snap_bottom_right').catch((e) => toast(shortErr(e))) });

  // 按钮形状 ▸
  const ratioText = b.customRatio || '3:1';
  const [ra, rb] = parseRatio(ratioText);
  const shapeNow = String(b.shape || 'square').toLowerCase();
  const shapeSub = [
    ['square', '正方形'],
    ['circle', '圆形'],
    ['rect', '横向 2:1 长方形'],
    ['rect_v', '竖向 1:2 长方形（文字竖排）'],
  ].map(([k, label]) => ({ text: label, check: shapeNow === k, fn: () => setLook('shape', k) }));
  shapeSub.push({
    text: `自定义 ${trimNum(ra)}:${trimNum(rb)}…（自己填）`,
    check: shapeNow === 'custom',
    fn: () =>
      editText('按「宽:高」填比例，例如 3:1', ratioText, async (v) => {
        const [a, c] = parseRatio(v, [0, 0]);
        if (!(a > 0) || !(c > 0)) return toast('要写成 3:1 这样');
        await setLook('custom_ratio', `${a}:${c}`);
        await setLook('shape', 'custom');
      }),
  });
  items.push({ text: '按钮形状', sub: shapeSub });

  const g = gridCfg();
  items.push({
    text: `格子数量（横 ${g.cols} × 竖 ${g.rows}）…`,
    fn: () =>
      editText('横 × 竖，例如 3×2', `${g.cols}×${g.rows}`, async (v) => {
        const m = String(v).match(/(\d+)\s*[x×*]\s*(\d+)/);
        if (!m) return toast('要写成 3×2 这样');
        try {
          await invoke('set_grid', { cols: parseInt(m[1], 10), rows: parseInt(m[2], 10) });
          await loadBoot();
          toast('格子已改');
        } catch (e) {
          toast(shortErr(e));
        }
      }),
  });

  // 字体大小 ▸
  const fontNow = Math.round(Number(b.fontSize || 11));
  const fontSub = [9, 10, 11, 12, 13, 14, 16, 18].map((size) => ({
    text: `${size} 号`,
    check: fontNow === size,
    fn: () => setLook('font_size', size),
  }));
  fontSub.push({ sep: true });
  fontSub.push({
    text: '手动填写字号…',
    fn: () =>
      editText('字号（6–60）', String(fontNow), async (v) => {
        const n = parseFloat(v);
        if (!(n >= 6 && n <= 60)) return toast('要填 6 到 60 之间的数字');
        await setLook('font_size', n);
      }),
  });
  items.push({ text: '字体大小', sub: fontSub });

  items.push({ sep: true });
  items.push({ text: '开机自启', check: !!b.autostart, fn: () => invoke('set_autostart_flag', { on: !b.autostart }).catch((e) => toast(shortErr(e))) });
  items.push({
    text: '以系统服务启动（守护，被结束自动拉起）',
    check: !!b.serviceInstalled,
    fn: async () => {
      try {
        if (b.serviceInstalled) {
          await invoke('service_action', { action: 'uninstall' });
        } else {
          await invoke('service_action', { action: 'install' }).catch(async () => {
            await invoke('elevate_service', { action: 'install' });
          });
        }
        toast('服务状态已更新');
        setTimeout(() => loadBoot(), 800);
      } catch (e) {
        toast(shortErr(e));
      }
    },
  });

  items.push({ sep: true });
  items.push({ text: '立即刷新', key: 'F5', fn: () => refreshNow(false) });
  items.push({ text: '打开配置目录', fn: () => invoke('open_config_dir').catch((e) => toast(shortErr(e))) });
  items.push({ text: '重新登录小米账号', fn: () => reloginNow() });
  items.push({ text: '重新读取配置', fn: () => invoke('reload_config').catch((e) => toast(shortErr(e))) });
  items.push({ sep: true });
  items.push({ text: `显示器电源 ${b.version}`, disabled: true });
  items.push({ text: '退出', danger: true, fn: () => invoke('quit_app') });

  buildMenu(items, x, y);
}

/** 只留整数（3.0 → 3，2.5 → 2.5） */
function trimNum(v) {
  return Number.isInteger(v) ? String(v) : String(Math.round(v * 10) / 10);
}

async function setLook(key, value) {
  try {
    await invoke('set_look', { key, value });
    if (key === 'background_opacity') S.boot.bgOpacity = value;
    if (key === 'button_opacity') S.boot.btnOpacity = value;
    if (key === 'shape') S.boot.shape = value;
    if (key === 'custom_ratio') S.boot.customRatio = value;
    if (key === 'font_size') S.boot.fontSize = value;
    if (key === 'hover_activate') S.boot.hoverActivate = value;
    if (key === 'background_opacity') applyPalette(S.boot.palette);
    rebuild();
  } catch (e) {
    toast(shortErr(e));
  }
}

async function setScale(v) {
  const s = clamp(v, 0.2, 2.5);
  S.boot.scale = s;
  rebuild();
  try {
    await invoke('set_scale', { scale: s });
  } catch (e) {
    toast(shortErr(e));
  }
}

async function showHidden() {
  try {
    await invoke('show_hidden_tiles');
    await loadBoot();
    toast('已把隐藏的按钮放回来');
  } catch (e) {
    toast(shortErr(e));
  }
}

async function switchTheme(name) {
  try {
    const p = await invoke('set_theme', { name });
    S.theme = name;
    S.boot.palette = p;
    applyPalette(p);
    rebuild();
    toast('配色已切换');
  } catch (e) {
    toast(shortErr(e));
  }
}

async function setLock(v) {
  try {
    await invoke('set_flag', { key: 'locked', value: v });
    S.locked = v;
    applyChrome();
    toast(v ? '面板已锁定：位置不会动' : '面板已解锁');
  } catch (e) {
    toast(shortErr(e));
  }
}

async function toggleFlag(key, value) {
  try {
    await invoke('set_flag', { key, value });
    if (key === 'show_header') S.showHeader = value;
    rebuild();
  } catch (e) {
    toast(shortErr(e));
  }
}

async function addOne() {
  let siids = [];
  try {
    siids = await invoke('probe_channels', { limit: 20 });
  } catch (e) {
    toast(`识别失败：${shortErr(e)}`);
    return;
  }
  const used = new Set(S.tiles.map((t) => t.siid));
  const free = siids.filter((s) => !used.has(s));
  if (!free.length) {
    toast('没有新的一路了');
    return;
  }
  try {
    await invoke('add_tile', { siid: free[0], name: `第 ${free[0]} 路` });
    const b = normalizeBoot(await invoke('bootstrap'));
    S.boot = b;
    S.tiles = b.tiles.slice();
    S.values = {};
    for (const t of b.tiles) S.values[t.siid] = t.value;
    rebuild();
    toast(`加上了第 ${free[0]} 路，右键可改名`);
  } catch (e) {
    toast(shortErr(e));
  }
}

/* ---------------- 单行输入 ---------------- */
let editorOk = null;

function editText(caption, initial, onOk) {
  editorCap.textContent = caption;
  editorInput.value = initial;
  editorEl.classList.add('show');
  editorOk = onOk;
  const cardRect = cardEl.getBoundingClientRect();
  const needW = cardRect.right + 240;
  const needH = cardRect.bottom + 110;
  invoke('fit_window', { width: Math.ceil(needW), height: Math.ceil(needH) }).catch(() => {});
  requestAnimationFrame(() => {
    editorEl.style.left = `${Math.max(6, Math.min(cardRect.left, window.innerWidth - editorEl.offsetWidth - 6))}px`;
    editorEl.style.top = `${Math.max(6, Math.min(cardRect.top, window.innerHeight - editorEl.offsetHeight - 6))}px`;
    editorInput.focus();
    editorInput.select();
  });
}

function closeEditor() {
  editorEl.classList.remove('show');
  editorOk = null;
  fitWindow();
}

$('editorCancel').addEventListener('click', closeEditor);
$('editorOk').addEventListener('click', async () => {
  const v = editorInput.value;
  const fn = editorOk;
  closeEditor();
  if (fn) {
    try {
      await fn(v);
    } catch (e) {
      toast(shortErr(e));
    }
  }
});
editorInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter') $('editorOk').click();
});

/* ---------------- 按钮样式对话框（照 panel.py::_tile_text_dialog） ---------------- */
const STYLE_SHAPES = [
  ['global', '跟随整体'],
  ['square', '正方形'],
  ['circle', '圆形'],
  ['rect', '横向 2:1 长方形'],
  ['rect_v', '竖向 1:2 长方形（文字竖排）'],
  ['custom', '自定义比例（下面自己填 a:b）'],
];
let styleEl = null;
let styleFonts = null;

function closeStyleDialog() {
  if (!styleEl) return;
  styleEl.remove();
  styleEl = null;
  fitWindow();
}

async function openStyleDialog(t) {
  closeStyleDialog();
  if (!styleFonts) {
    try {
      styleFonts = await invoke('font_families');
    } catch (_) {
      styleFonts = [];
    }
  }
  const gRatio = S.boot.customRatio || '3:1';
  const curShape = String(t.shape || '').toLowerCase();
  const d = {
    shape: ['square', 'circle', 'rect', 'rect_v', 'custom'].includes(curShape) ? curShape : 'global',
    ratio: t.ratio || '',
    dir: t.textDir || '',
    pct: Math.round((Number(t.scale) || 1) * 100),
    px: Math.round(Number(t.fontSize) || 0),
    fam: t.fontFamily || '',
    color: String(t.fontColor || '').toUpperCase(),
  };

  const el = document.createElement('div');
  el.className = 'dlg';
  el.innerHTML = `
    <div class="dlg-hd">按钮样式 · ${esc(tileLabel(t))}</div>
    <div class="dlg-bd">
      <label>形状</label><select id="dlgShape"></select>
      <label id="lbRatio">比例</label><input id="dlgRatio" placeholder="宽:高，例如 16:9（留空跟整体 ${esc(gRatio)}）" />
      <label>文字</label>
      <select id="dlgDir">
        <option value="">跟随形状（竖长方形才竖排）</option>
        <option value="h">横排</option>
        <option value="v">竖排（一个字一行）</option>
      </select>
      <label>大小</label>
      <div class="row"><input id="dlgPct" type="number" min="0" max="300" step="5" /><span class="hint">%　0 = 跟随整体</span></div>
      <label>字号</label>
      <div class="row"><input id="dlgPx" type="number" min="0" max="80" step="1" /><span class="hint">px　0 = 跟随全局（${Math.round(Number(S.boot.fontSize) || 11)} px）</span></div>
      <label>字体</label><select id="dlgFam"></select>
      <label>颜色</label>
      <div class="row"><input id="dlgColor" type="color" /><button id="dlgColorClear" class="mini">跟随主题</button></div>
    </div>
    <div class="dlg-ft">
      <button id="dlgReset" class="mini">恢复默认样式</button>
      <span class="sp"></span>
      <button id="dlgCancel">取消</button>
      <button id="dlgOk" class="pri">确定</button>
    </div>`;
  document.body.appendChild(el);
  styleEl = el;

  const $s = (id) => el.querySelector(`#${id}`);
  const shapeSel = $s('dlgShape');
  for (const [k, label] of STYLE_SHAPES) {
    const o = document.createElement('option');
    o.value = k;
    o.textContent = label;
    shapeSel.appendChild(o);
  }
  shapeSel.value = d.shape;
  $s('dlgRatio').value = d.ratio;
  $s('dlgDir').value = d.dir;
  $s('dlgPct').value = String(d.pct);
  $s('dlgPx').value = String(d.px);
  const famSel = $s('dlgFam');
  const first = document.createElement('option');
  first.value = '';
  first.textContent = '跟随全局';
  famSel.appendChild(first);
  for (const f of styleFonts) {
    const o = document.createElement('option');
    o.value = f;
    o.textContent = f;
    famSel.appendChild(o);
  }
  if (d.fam && !styleFonts.includes(d.fam)) {
    const o = document.createElement('option');
    o.value = d.fam;
    o.textContent = d.fam;
    famSel.appendChild(o);
  }
  famSel.value = d.fam;
  $s('dlgColor').value = d.color && /^#[0-9A-F]{6}$/.test(d.color) ? d.color : '#ffffff';

  const syncRatioRow = () => {
    const on = shapeSel.value === 'custom';
    $s('lbRatio').style.display = on ? '' : 'none';
    $s('dlgRatio').style.display = on ? '' : 'none';
  };
  syncRatioRow();

  // 预览：只改内存里的这一颗并重画，点「确定」才写配置
  const preview = () => {
    t.shape = shapeSel.value === 'global' ? '' : shapeSel.value;
    t.ratio = $s('dlgRatio').value.trim() || null;
    t.textDir = $s('dlgDir').value;
    const pct = Number($s('dlgPct').value) || 0;
    t.scale = pct > 0 ? pct / 100 : 0;
    t.fontSize = Number($s('dlgPx').value) || 0;
    t.fontFamily = famSel.value || '';
    t.fontColor = d.color || '';
    rebuild();
  };

  shapeSel.addEventListener('change', () => {
    syncRatioRow();
    preview();
  });
  $s('dlgRatio').addEventListener('input', preview);
  $s('dlgDir').addEventListener('change', preview);
  $s('dlgPct').addEventListener('input', preview);
  $s('dlgPx').addEventListener('input', preview);
  famSel.addEventListener('change', preview);
  $s('dlgColor').addEventListener('input', () => {
    d.color = $s('dlgColor').value.toUpperCase();
    preview();
  });
  $s('dlgColorClear').addEventListener('click', () => {
    d.color = '';
    preview();
  });
  $s('dlgReset').addEventListener('click', async () => {
    closeStyleDialog();
    await resetTileStyle(t);
  });
  $s('dlgCancel').addEventListener('click', () => {
    closeStyleDialog();
    loadBoot();
  });
  $s('dlgOk').addEventListener('click', async () => {
    const patch = {
      shape: t.shape || '',
      custom_ratio: t.ratio || '',
      text_dir: t.textDir || null,
      scale: t.scale > 0 ? Math.round(t.scale * 100) / 100 : 0,
      font_size: t.fontSize || 0,
      font_family: t.fontFamily || '',
      font_color: t.fontColor || '',
    };
    closeStyleDialog();
    await patchTile(t, patch);
  });

  // 窗口临时放大到放得下这张对话框（和单行输入同一套办法）
  const cardRect = cardEl.getBoundingClientRect();
  invoke('fit_window', {
    width: Math.ceil(Math.max(cardRect.width + OUTER * 2, 372)),
    height: Math.ceil(Math.max(cardRect.height + OUTER * 2, 356)),
  }).catch(() => {});
  requestAnimationFrame(() => {
    const r = el.getBoundingClientRect();
    el.style.left = `${Math.max(6, Math.round((window.innerWidth - r.width) / 2))}px`;
    el.style.top = `${Math.max(6, Math.round((window.innerHeight - r.height) / 2))}px`;
  });
}

/** 恢复默认样式：形状/大小/文字/字号/字体/颜色全退回跟随主题 */
async function resetTileStyle(t) {
  await patchTile(t, {
    shape: '',
    custom_ratio: '',
    text_dir: null,
    scale: 0,
    font_size: 0,
    font_family: '',
    font_color: '',
  });
  t.shape = '';
  t.ratio = null;
  t.textDir = '';
  t.scale = 0;
  t.fontSize = 0;
  t.fontFamily = '';
  t.fontColor = '';
  rebuild();
  toast('样式已恢复默认');
}

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]);
}

/* ---------------- 轻提示 ---------------- */
let toastTimer = 0;
function toast(msg, ms = 2400) {
  toastEl.textContent = msg;
  toastEl.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastEl.classList.remove('show'), ms);
}

/* ---------------- 启动 ---------------- */
/** Rust 传过来的是 snake_case，这里统一成前端用的名字 */
function normalizeBoot(b) {
  b.bgOpacity = b.bg_opacity;
  b.btnOpacity = b.btn_opacity;
  b.fontSize = b.font_size;
  b.customRatio = b.custom_ratio;
  b.shape = b.shape || 'square';
  b.alwaysOnTop = b.always_on_top;
  b.hoverActivate = b.hover_activate;
  b.hiddenCount = b.hidden_count || 0;
  b.autostart = b.autostart;
  b.serviceInstalled = b.service_installed;
  b.grid = {
    cols: b.grid.cols,
    rows: b.grid.rows,
    cellWidth: b.grid.cellWidth,
    cellHeight: b.grid.cellHeight,
    gap: b.grid.gap,
  };
  b.tiles = (b.tiles || []).map((t) => ({
    ...t,
    textDir: t.text_dir,
    fontSize: t.font_size,
    fontColor: t.font_color,
    fontFamily: t.font_family,
  }));
  return b;
}

/** 重新拉一遍 bootstrap（改格子/改插孔号/放回隐藏按钮之后用） */
async function loadBoot() {
  const b = normalizeBoot(await invoke('bootstrap'));
  S.boot = b;
  S.theme = b.theme;
  S.locked = b.locked;
  S.showHeader = b.show_header;
  S.tiles = b.tiles.slice();
  for (const t of b.tiles) S.values[t.siid] = t.value;
  rebuild();
}

/** 面板菜单「重新登录小米账号」 */
async function reloginNow() {
  toast('正在重新登录小米账号…', 4000);
  try {
    const r = await invoke('relogin');
    toast(String(r || '已重新登录'));
    await loadBoot();
    await refreshNow(true);
  } catch (e) {
    toast(shortErr(e));
  }
}

async function boot() {
  invoke('log_client', { msg: `panel.js 起来了 ${window.innerWidth}x${window.innerHeight}` }).catch(() => {});
  const b = normalizeBoot(await invoke('bootstrap'));
  S.boot = b;
  S.theme = b.theme;
  S.locked = b.locked;
  S.showHeader = b.show_header;
  S.tiles = b.tiles.slice();
  S.values = {};
  for (const t of b.tiles) S.values[t.siid] = t.value;

  applyPalette(b.palette);
  try {
    S.swatches = await invoke('theme_swatches');
  } catch (_) {
    S.swatches = [];
  }
  rebuild();
  bindGrip();

  await listen('values', (ev) => {
    const p = ev.payload || {};
    if (p.values) {
      for (const k of Object.keys(p.values)) S.values[Number(k)] = !!p.values[k];
    }
    if (typeof p.health === 'boolean') {
      S.boot.health = p.health;
      S.boot.error = p.error || null;
    }
    paint();
  });

  // 设置窗改完配置 → 面板整份重读再画
  await listen('reload', async () => {
    try {
      const nb = normalizeBoot(await invoke('bootstrap'));
      S.boot = nb;
      S.theme = nb.theme;
      S.locked = nb.locked;
      S.showHeader = nb.show_header;
      S.tiles = nb.tiles.slice();
      for (const t of nb.tiles) {
        if (!(t.siid in S.values)) S.values[t.siid] = t.value;
      }
      applyPalette(nb.palette);
      rebuild();
    } catch (e) {
      toast(shortErr(e));
    }
  });
}

boot().catch((e) => {
  document.body.innerHTML = `<div style="color:#c33;font:12px sans-serif;padding:10px">启动出错：${shortErr(e)}</div>`;
});

/* ---------------- 开发期自检（只在 --self-test-ui 启动时跑） ----------------
   把面板菜单 / 二级菜单 / 按钮菜单 / 样式对话框在后台弹一遍，把条目数写进日志，
   全程不动鼠标、不抢焦点，用户照常用电脑。 */
async function runSelfTest() {
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const texts = (root, sel) => [...root.querySelectorAll(sel)].map((e) => e.textContent.trim());
  try {
    openPanelMenu(10, 10);
    await wait(300);
    const top = texts(menuEl, ':scope > .it');
    const subs = [...menuEl.querySelectorAll('.it.sub')];
    let fly = [];
    if (subs.length) {
      subs[0].dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
      await wait(240);
      const f = document.querySelector('.menu.fly');
      fly = f ? texts(f, '.it') : [];
      document.querySelectorAll('.menu.fly').forEach((e) => e.remove());
    }
    closeMenu();
    await wait(120);

    const t = S.tiles[0];
    openTileMenu(S.tiles[1] || t, 10, 10);
    await wait(200);
    const tileItems = texts(menuEl, '.it');
    closeMenu();
    await wait(120);

    openStyleDialog(t);
    await wait(320);
    const dlgRows = styleEl ? styleEl.querySelectorAll('.dlg-bd > label').length : -1;
    const famOpts = styleEl ? styleEl.querySelector('#dlgFam').options.length : -1;
    const dlgBox = styleEl ? `${styleEl.offsetWidth}x${styleEl.offsetHeight}` : 'none';
    closeStyleDialog();
    await wait(120);

    invoke('log_client', { msg: `SELFTEST panelMenu n=${top.length} ${JSON.stringify(top)}` });
    invoke('log_client', { msg: `SELFTEST fly n=${fly.length} ${JSON.stringify(fly)}` });
    invoke('log_client', { msg: `SELFTEST tileMenu n=${tileItems.length} ${JSON.stringify(tileItems)}` });
    invoke('log_client', { msg: `SELFTEST styleDlg rows=${dlgRows} fonts=${famOpts} box=${dlgBox}` });
    await wait(600);
    invoke('quit_app');
  } catch (e) {
    invoke('log_client', { msg: `SELFTEST ERR ${e && e.message ? e.message : e}` });
  }
}

if (location.search.includes('selftest')) {
  setTimeout(() => runSelfTest(), 1400);
}
