/* 任务栏小按钮：位置和颜色都由后端算好，这里只负责画 */
const { invoke } = window.__TAURI__.core;
const { listen } = window.__TAURI__.event;

let DATA = null;
let menuFor = null;

const $ = (id) => document.getElementById(id);

/* 名字拆行：与 Python 版 _short_label 同样的取舍 —— 有自定义字用它，
   否则取名字里的数字（最多两位），「总」「灯」单独认，再不行取前两个字 */
function shortLabel(pin) {
  const text = (pin.text || '').trim();
  if (text) return text;
  const label = pin.label || '';
  const digits = (label.match(/\d/g) || []).join('');
  if (digits) return digits.slice(0, 2);
  if (label.includes('总')) return '总';
  if (label.includes('灯')) return '灯';
  return label.slice(0, 2);
}

function linesOf(pin, width) {
  let lines = shortLabel(pin)
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean);
  if (!lines.length) lines = [pin.label || ''];
  if (lines.length > 3) lines = lines.slice(0, 3);
  // 窄按钮只留一个字：必须按「码点」截，不能 lines[0][0]（那是 UTF-16 码元，
  // emoji 会被切成半个代理 → 渲染成方框问号，🟠/🔥 就是这么变成「?」的）
  if (width < 46 && lines.length === 1 && [...lines[0]].length > 1) lines = [[...lines[0]][0]];
  return lines;
}

function css(rgb, alpha) {
  if (!rgb) return 'rgba(120,130,145,1)';
  return alpha === undefined ? `rgb(${rgb[0]},${rgb[1]},${rgb[2]})` : `rgba(${rgb[0]},${rgb[1]},${rgb[2]},${alpha})`;
}

function paint() {
  if (!DATA) return;
  const bar = $('bar');
  const pal = DATA.palette || {};
  bar.innerHTML = '';

  // 「面板」那一颗的图标/明暗只在变化时写一行日志，方便回归核对
  {
    const p0 = DATA.pins.find((p) => p.kind === 'panel');
    const sig = p0 ? `icon=${p0.icon ? 'yes' : 'no'} dim=${!!p0.dim}` : 'none';
    if (sig !== paint.lastPanelSig) {
      paint.lastPanelSig = sig;
      invoke('log_client', { msg: `PINBAR panel ${sig}` }).catch(() => {});
    }
  }

  for (const pin of DATA.pins) {
    const el = document.createElement('div');
    el.className = 'pin';
    el.style.left = pin.x + 'px';
    el.style.top = pin.y + 'px';
    el.style.width = pin.w + 'px';
    el.style.height = pin.h + 'px';
    el.title = (pin.label || '') + (pin.kind === 'link' ? '（左键打开，右键设置）' : '（左键开关，右键设置）');

    const hover = document.createElement('div');
    hover.className = 'hover';
    el.appendChild(hover);

    const box = document.createElement('div');
    box.className = 'box';
    // panel.py::TaskbarPin._paint 的 margin 是 2.5，但它的画笔宽 1 是以路径为中心画的，
    // 描边外沿还要再往外 0.5 → 实际可见外框落在 2.0..w-2.0（22 逻辑格画出来 27 物理）。
    // WebView2 的 border 是往里长的，要同样的外框就得留 2：实测 2.5 时只画出 25~26 物理。
    box.style.margin = '2px';

    const minSide = Math.min(pin.w, pin.h);
    const radius = pin.shape === 'round' ? (pin.h - 4) / 2 : Math.min(pin.w - 4, pin.h - 4) * 0.28;
    box.style.borderRadius = Math.max(3, radius) + 'px';

    const stops = (pin.on ? pal.on_stops : pal.off_stops) || [[120, 130, 145]];
    const fill = stops[Math.min(1, stops.length - 1)];
    box.style.background = css(fill);
    box.style.opacity = String((DATA.opacity ?? 100) / 100);

    const border = pal.card_border || [200, 205, 215];
    if (pin.on && pal.glow) {
      box.style.borderColor = css(pal.glow, 0.92);
      box.style.borderWidth = '2px';
    } else {
      box.style.borderColor = css(border, 0.59);
      box.style.borderWidth = '1px';
    }

    // 原版所有尺寸公式的自变量都是 min(w,h)（图标/名字/字号那几处），
    // 只有 font_px 那一路用 box（w-5,h-5）—— 这里分别用 minWH 与 inkSide 对齐，别混用。
    const boxSide = Math.min(pin.w - 4, pin.h - 4);
    const minWH = Math.min(pin.w, pin.h);
    const inkSide = Math.min(pin.w - 5, pin.h - 5);
    if (pin.kind === 'link') {
      const hasText = !!(pin.label || '').trim() && Math.min(pin.w, pin.h) >= 36;
      const wrap = document.createElement('div');
      wrap.className = 'lnk' + (hasText ? ' with-text' : '');
      if (pin.icon) {
        const img = document.createElement('img');
        img.src = pin.icon;
        const side = Math.max(10, Math.round(minWH * (hasText ? 0.5 : 0.84)));
        img.style.width = side + 'px';
        img.style.height = side + 'px';
        wrap.appendChild(img);
      } else {
        const plus = document.createElement('div');
        plus.className = 'plus';
        const ps = Math.max(12, Math.round(minWH * 0.72));
        plus.style.width = ps + 'px';
        plus.style.height = ps + 'px';
        plus.style.borderRadius = Math.min(ps * 0.28, 8) + 'px';
        plus.style.fontSize = Math.round(ps * 0.56) + 'px';
        plus.textContent = '＋';
        wrap.appendChild(plus);
      }
      if (hasText) {
        const cap = document.createElement('div');
        cap.className = 'cap';
        cap.textContent = pin.label;
        cap.style.fontSize = Math.max(5, Math.round(minWH * 0.26)) + 'px';
        cap.style.color = (pin.on ? pal.on_text : pal.off_text) || '#ffffff';
        wrap.appendChild(cap);
      }
      box.appendChild(wrap);
    } else if (pin.kind === 'panel' && pin.icon) {
      // 「面板」这一颗画程序图标；面板沉底时压到 0.42 并在右下角点一颗灰点（panel.py::TaskbarPin._paint）
      const wrap = document.createElement('div');
      wrap.className = 'pnl';
      const img = document.createElement('img');
      img.src = pin.icon;
      const side = Math.max(10, Math.round(minWH * 0.8));
      img.style.width = side + 'px';
      img.style.height = side + 'px';
      if (pin.dim) img.style.opacity = '0.42';
      wrap.appendChild(img);
      if (pin.dim) {
        const dot = document.createElement('i');
        dot.className = 'dimdot';
        wrap.appendChild(dot);
      }
      box.appendChild(wrap);
    } else {
      const txt = document.createElement('div');
      txt.className = 'txt';
      let px = DATA.font_px > 0 ? Math.round(DATA.font_px * Math.max(0.6, inkSide / 35)) : Math.round(inkSide * 0.46);
      px = Math.max(6, Math.min(px, Math.round(pin.h - 5)));
      const lines = linesOf(pin, pin.w);
      if (lines.length > 1) px = Math.max(5, Math.min(px, Math.floor((pin.h - 5) / (lines.length * 0.98))));
      txt.style.fontSize = px + 'px';
      txt.style.color = (pin.on ? pal.on_text : pal.off_text) || '#ffffff';
      for (const ln of lines) {
        const i = document.createElement('i');
        i.textContent = ln;
        // emoji（🟠/🔥 这类）在 WebView2 里靠字体回退找不到字形就变成方框问号，
        // 单给这两类字符钉死彩色 emoji 字体（Python 是 Qt 自己回退到 Segoe UI Emoji）
        if (/[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}]/u.test(ln)) {
          i.style.fontFamily = '"Segoe UI Emoji","Segoe UI Symbol","Apple Color Emoji",sans-serif';
        }
        txt.appendChild(i);
      }
      box.appendChild(txt);
    }
    el.appendChild(box);
    el.dataset.key = pin.key;

    el.addEventListener('pointerdown', (e) => {
      if (e.button === 0) {
        e.preventDefault();
        invoke('pin_click', { key: pin.key }).catch(() => {});
      }
    });
    el.addEventListener('contextmenu', (e) => {
      e.preventDefault();
      // 照原版 TaskbarPin.mousePressEvent：右键开关类直接开「详细设置」，
      // 快捷方式才弹自己的菜单。这排按钮的窗口只有任务栏那条高（~48px），
      // 窗口里自绘的菜单会被裁掉、还会把按钮区整片涂黑，所以统一走设置窗，
      // 菜单里那些项（改名/换图标/清除目标）在设置页「任务栏」里都有对应入口。
      invoke('open_settings', { tab: 'taskbar' }).catch(() => {});
    });

    bar.appendChild(el);
  }
  void minSide;
}

/** 快捷方式改名：弹自己的小输入框（和 panel.py 的「改名…」对话框一样），跑在独立小窗里 */
async function renameLink(pin) {
  await invoke('link_rename_dialog', { key: pin.key, label: pin.label || '' }).catch(() => {});
}

function openMenu(pin, x, y) {
  const m = $('menu');
  menuFor = pin.key;
  m.innerHTML = '';
  const items = [];
  if (pin.kind === 'switch') {
    items.push({ text: pin.on ? '关掉这一路' : '打开这一路', act: () => invoke('pin_click', { key: pin.key }) });
  } else if (pin.kind === 'panel') {
    items.push({ text: '显示 / 隐藏面板', act: () => invoke('pin_click', { key: pin.key }) });
  } else if (pin.kind === 'link') {
    items.push({ text: '打开', act: () => invoke('link_open', { key: pin.key }) });
    items.push({ sep: true });
    items.push({ text: '选程序或文件…', act: () => invoke('link_choose', { key: pin.key, dir: false }) });
    items.push({ text: '选文件夹…', act: () => invoke('link_choose', { key: pin.key, dir: true }) });
    items.push({ text: '换图标…', act: () => invoke('link_pick_icon', { key: pin.key }) });
    items.push({ text: '用默认图标', act: () => invoke('link_set_icon', { key: pin.key, icon: null }) });
    items.push({ sep: true });
    items.push({ text: '改名…', act: () => renameLink(pin) });
    items.push({ text: '用默认名字', act: () => invoke('link_rename', { key: pin.key, label: '' }) });
    items.push({ sep: true });
    items.push({ text: '清除目标', act: () => invoke('link_clear_target', { key: pin.key }) });
    items.push({ text: '到设置里调样式…', act: () => invoke('open_settings', { tab: 'taskbar' }).catch(() => {}) });
  }
  items.push({ text: '改名字和备注…', act: () => invoke('open_settings').catch(() => {}) });
  items.push({ sep: true });
  items.push({ text: '详细设置…', act: () => invoke('open_settings').catch(() => {}) });
  items.push({ text: '刷新状态', act: () => invoke('refresh').catch(() => {}) });

  for (const it of items) {
    if (it.sep) {
      const s = document.createElement('div');
      s.className = 'sep';
      m.appendChild(s);
      continue;
    }
    const d = document.createElement('div');
    d.className = 'it' + (it.danger ? ' danger' : '');
    d.textContent = it.text;
    d.addEventListener('click', () => {
      m.hidden = true;
      Promise.resolve(it.act()).catch(() => {});
    });
    m.appendChild(d);
  }

  m.hidden = false;
  const pad = 6;
  const w = m.offsetWidth;
  const h = m.offsetHeight;
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  m.style.left = Math.max(pad, Math.min(x, vw - w - pad)) + 'px';
  m.style.top = Math.max(pad, Math.min(y, vh - h - pad)) + 'px';
}

document.addEventListener('pointerdown', (e) => {
  const m = $('menu');
  if (!m.hidden && !m.contains(e.target)) m.hidden = true;
});

window.addEventListener('blur', () => {
  $('menu').hidden = true;
});

async function bindDrop() {
  try {
    const { getCurrentWebview } = window.__TAURI__.webview;
    await getCurrentWebview().onDragDropEvent((ev) => {
      const p = ev.payload;
      if (!p || p.type !== 'drop' || !p.paths || !p.paths.length || !p.position) return;
      const dpr = window.devicePixelRatio || 1;
      const hit = document.elementFromPoint(p.position.x / dpr, p.position.y / dpr);
      const el = hit && hit.closest ? hit.closest('.pin') : null;
      const key = el && el.dataset ? el.dataset.key : '';
      // 拖到某一颗快捷方式上＝换它的目标（和 Python 版一致，只取第一个）
      if (key && key.startsWith('link:')) {
        invoke('link_set_path', { key, path: p.paths[0] }).catch(() => {});
      }
    });
  } catch (e) {
    console.warn('拖放没挂上', e);
  }
}

async function boot() {
  try {
    DATA = await invoke('pinbar_data');
    paint();
  } catch (e) {
    console.warn(e);
  }
  await listen('pin_layout', (ev) => {
    DATA = ev.payload;
    paint();
  });
  bindDrop();

  // 自检用（开发期）：MiStripPanel.exe --self-test-pinbar 会给本页带上 ?selftest=rc，
  // 到点自己朝第一颗按钮派发一次 contextmenu，等价于用户真去右键——用来验证
  // 「右键弹设置窗」这条链路不会把主线程卡住。正常启动不会带参数，不影响使用。
  if (location.search.includes('selftest=rc')) {
    setTimeout(() => {
      const el = document.querySelector('.pin');
      if (el) {
        el.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true }));
        invoke('log_client', { msg: 'selftest: 已派发 contextmenu' }).catch(() => {});
      }
    }, 2500);
  }
}

boot();
void menuFor;
