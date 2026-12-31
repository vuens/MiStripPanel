/* 「按钮测试与备注」：备注是主数据，按钮名默认跟着备注走 */
const { invoke } = window.__TAURI__.core;
const { listen } = window.__TAURI__.event;

const $ = (id) => document.getElementById(id);
let ROWS = [];
let dirty = false;

function noteOf(row) {
  return row.note || '';
}

function capText(row) {
  const base = `第 ${row.index} 路 · siid ${row.siid}`;
  const tail = row.listed ? '' : '（设置里不显示）';
  const name = row.name || '';
  const same = !row.note || name === row.note;
  const extra = name && !same ? ` · 按钮「${name}」` : '';
  return base + extra + tail;
}

function render() {
  const host = $('rows');
  host.innerHTML = '';
  if (!ROWS.length) {
    const p = document.createElement('div');
    p.className = 'empty';
    p.textContent = '面板上还没有按钮，点下面的「识别并添加」。';
    host.appendChild(p);
    return;
  }
  for (const row of ROWS) {
    const line = document.createElement('div');
    line.className = 'row';

    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.checked = row.listed;
    cb.title = '勾上＝设置页里列着这一路（下拉、任务栏页都能选到它）\n不勾＝只在设置里藏起来，面板上的按钮照样显示、照样能用';
    cb.addEventListener('change', async () => {
      try {
        await invoke('set_listed', { siid: row.siid, listed: cb.checked });
        row.listed = cb.checked;
        cap.textContent = capText(row);
        cap.className = 'cap' + (row.listed ? '' : ' dim');
      } catch (e) {
        cb.checked = row.listed;
        $('status').textContent = String(e);
      }
    });

    const cap = document.createElement('div');
    cap.className = 'cap' + (row.listed ? '' : ' dim');
    cap.textContent = capText(row);
    const hiddenTip = row.hidden ? '这一路的按钮在面板上被藏起来了，设置页里照常列着'
      : `按钮上现在写的是「${row.name || ''}」，面板上显示着`;
    cap.title = hiddenTip;

    const edit = document.createElement('input');
    edit.type = 'text';
    edit.placeholder = '备注：这个孔接的是什么';
    edit.value = noteOf(row);
    edit.addEventListener('input', () => { dirty = true; });

    const flash = document.createElement('button');
    flash.textContent = '闪一下';
    flash.title = `siid ${row.siid}：断电 3 秒再通电，看哪个插孔跟着变`;
    flash.addEventListener('click', async () => {
      flash.disabled = true;
      $('status').textContent = `正在闪 siid ${row.siid}…`;
      try {
        await invoke('flash', { siid: row.siid });
        $('status').textContent = `siid ${row.siid} 闪完了，看哪个孔刚才变了。`;
      } catch (e) {
        $('status').textContent = String(e);
      }
      flash.disabled = false;
    });

    line.append(cb, cap, edit, flash);
    host.appendChild(line);
    row._edit = edit;
  }
}

async function load() {
  const data = await invoke('test_rows');
  ROWS = data.rows || [];
  render();
  fit();
}

async function fit() {
  const app = document.getElementById('app');
  const h = Math.ceil(app.getBoundingClientRect().height) + 2;
  try {
    await invoke('fit_test', { height: h });
  } catch (e) {
    void e;
  }
}

async function save() {
  const map = {};
  for (const row of ROWS) {
    if (row._edit) map[String(row.siid)] = row._edit.value.trim();
  }
  $('save').disabled = true;
  try {
    const res = await invoke('save_remarks', { remarks: map });
    const changed = res.changed || 0;
    const followed = res.followed || 0;
    dirty = false;
    if (!changed) {
      $('status').textContent = '备注没有改动';
    } else if (followed) {
      $('status').textContent = `已保存 ${changed} 条备注，${followed} 个按钮跟着改了字`;
    } else {
      $('status').textContent = `已保存 ${changed} 条备注`;
    }
    await load();
    window.__TAURI__.window.getCurrentWindow().setFocus().catch(() => {});
  } catch (e) {
    $('status').textContent = String(e);
  }
  $('save').disabled = false;
}

$('save').addEventListener('click', save);

$('poll').addEventListener('click', async () => {
  $('status').textContent = '正在问插排…';
  try {
    const res = await invoke('refresh');
    const vals = Object.values(res || {});
    const on = vals.filter(Boolean).length;
    $('status').textContent = `问完了：${on} 路通电、${vals.length - on} 路断电（共 ${vals.length} 路）`;
  } catch (e) {
    $('status').textContent = String(e);
  }
});

$('probe').addEventListener('click', async () => {
  $('status').textContent = '正在让插排自己报数…（可能要点 20 秒）';
  $('probe').disabled = true;
  try {
    const list = await invoke('probe_channels', { limit: 20 });
    const have = new Set(ROWS.map((r) => r.siid));
    const add = (list || []).filter((s) => !have.has(s));
    for (const s of add) {
      await invoke('add_tile', { siid: s, name: `开关 ${s}` });
    }
    $('status').textContent = `认出 ${(list || []).length} 路，新加了 ${add.length} 路；现在挨个闪一遍…`;
    await load();
    for (const row of ROWS) {
      try {
        await invoke('flash', { siid: row.siid });
      } catch (e) {
        void e;
      }
    }
    $('status').textContent = `认出 ${(list || []).length} 路，新加了 ${add.length} 路；刚才每一路都闪过了。`;
  } catch (e) {
    $('status').textContent = String(e);
  }
  $('probe').disabled = false;
});

$('close').addEventListener('click', async () => {
  if (dirty) {
    $('status').textContent = '备注还没保存，先点「保存备注」再关。';
    return;
  }
  await window.__TAURI__.window.getCurrentWindow().close();
});

listen('test_rows', async () => {
  await load();
});

load().catch((e) => {
  $('status').textContent = String(e);
});

window.addEventListener('resize', () => fit());
