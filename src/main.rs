#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod cloud;
mod service;
mod config;
mod hotkey;
mod pinbar;
mod link;
mod state;
mod theme;

use pinbar::PINBAR;
use serde::Serialize;
use state::AppState;
use std::collections::HashMap;
use tauri::menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, TrayIconBuilder, TrayIconEvent};
use tauri::{Emitter, Manager, WebviewUrl, WebviewWindowBuilder};

const WIN: &str = "panel";

#[derive(Serialize)]
struct TileView {
    siid: i64,
    name: String,
    note: String,
    x: f64,
    y: f64,
    shape: String,
    ratio: Option<String>,
    scale: f64,
    text_dir: String,
    font_size: Option<f64>,
    font_color: Option<String>,
    font_family: Option<String>,
    value: bool,
}

#[derive(Serialize)]
struct BootView {
    version: String,
    title: String,
    theme: String,
    palette: serde_json::Value,
    themes: Vec<(String, String)>,
    grid: serde_json::Value,
    tiles: Vec<TileView>,
    show_header: bool,
    locked: bool,
    scale: f64,
    font_size: f64,
    shape: String,
    custom_ratio: Option<String>,
    bg_opacity: f64,
    btn_opacity: f64,
    health: bool,
    error: Option<String>,
    has_account: bool,
    hotkey: String,
    always_on_top: bool,
    hover_activate: bool,
    hidden_count: usize,
    autostart: bool,
    service_installed: bool,
}

fn tile_views(st: &AppState) -> Vec<TileView> {
    let cfg = st.cfg_snapshot();
    let values = st.values_snapshot();
    let mut tiles: Vec<TileView> = cfg
        .tiles
        .iter()
        .filter(|t| t.hidden != Some(true))
        .map(|t| TileView {
            siid: t.siid,
            name: if t.name.trim().is_empty() { format!("siid {}", t.siid) } else { t.name.clone() },
            note: t.note.clone(),
            x: t.x,
            y: t.y,
            shape: t.shape.trim().to_string(),
            ratio: t.custom_ratio.clone(),
            scale: if t.scale > 0.0 { t.scale } else { 1.0 },
            text_dir: t.text_dir.clone().unwrap_or_else(|| "h".into()),
            font_size: t.font_size,
            font_color: t.font_color.clone(),
            font_family: t.extra.get("font_family").and_then(|v| v.as_str()).map(|s| s.to_string()),
            value: values.get(&t.siid).copied().unwrap_or(false),
        })
        .collect();
    tiles.sort_by_key(|t| (t.y as i64, t.x as i64));
    tiles
}

#[tauri::command]
fn bootstrap(st: tauri::State<'_, AppState>) -> BootView {
    let cfg = st.cfg_snapshot();
    let health = st.health_snapshot();
    let theme_name = if theme::is_known(&cfg.theme) { cfg.theme.clone() } else { "fresh".into() };
    BootView {
        version: env!("CARGO_PKG_VERSION").to_string(),
        title: cfg.title.clone(),
        theme: theme_name.clone(),
        palette: theme::palette(&theme_name),
        themes: theme::THEME_ORDER.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect(),
        grid: serde_json::json!({
            "cols": cfg.grid.cols, "rows": cfg.grid.rows,
            "cellWidth": cfg.grid.cell_width, "cellHeight": cfg.grid.cell_height, "gap": cfg.grid.gap
        }),
        tiles: tile_views(&st),
        show_header: cfg.show_header,
        locked: cfg.locked,
        scale: cfg.scale,
        font_size: cfg.font_size,
        shape: if cfg.shape.trim().is_empty() { "square".into() } else { cfg.shape.clone() },
        custom_ratio: cfg.extra.get("custom_ratio").and_then(|v| v.as_str()).map(|s| s.to_string()),
        bg_opacity: cfg.background_opacity,
        btn_opacity: cfg.button_opacity,
        health: health.online,
        error: health.error.clone(),
        has_account: !(cfg.user_id.trim().is_empty() || cfg.pass_token.trim().is_empty() || cfg.did.trim().is_empty()),
        hotkey: cfg.hotkey.clone(),
        always_on_top: cfg.always_on_top,
        hover_activate: cfg.hover_activate,
        hidden_count: cfg.tiles.iter().filter(|t| t.hidden == Some(true)).count(),
        autostart: service::autostart_enabled(),
        service_installed: service::installed(),
    }
}

#[derive(Serialize)]
struct ToggleOut {
    siid: i64,
    value: bool,
}

#[tauri::command]
async fn toggle(app: tauri::AppHandle, siid: i64) -> Result<ToggleOut, String> {
    let st = app.state::<AppState>();
    let want = {
        let values = st.values_snapshot();
        !values.get(&siid).copied().unwrap_or(false)
    };
    st.set_value(siid, want).await?;
    let out = ToggleOut { siid, value: want };
    let _ = app.emit("values", serde_json::json!({ "values": { siid.to_string(): want }, "health": true, "error": null }));
    // 点完 1.2 秒再校准一次真值（与 Python 版一致）
    let app2 = app.clone();
    let siids = vec![siid];
    tauri::async_runtime::spawn(async move {
        tokio::time::sleep(std::time::Duration::from_millis(1200)).await;
        let st = app2.state::<AppState>();
        let _ = st.refresh_values().await;
        emit_values(&app2);
        let _ = siids;
    });
    Ok(out)
}

fn emit_values(app: &tauri::AppHandle) {
    let st = app.state::<AppState>();
    let values = st.values_snapshot();
    let health = st.health_snapshot();
    let map: HashMap<String, bool> = values.iter().map(|(k, v)| (k.to_string(), *v)).collect();
    let _ = app.emit(
        "values",
        serde_json::json!({ "values": map, "health": health.online, "error": health.error }),
    );
}

#[tauri::command]
async fn refresh(app: tauri::AppHandle) -> Result<HashMap<String, bool>, String> {
    let st = app.state::<AppState>();
    let res = st.refresh_values().await;
    emit_values(&app);
    match res {
        Ok(map) => Ok(map.into_iter().map(|(k, v)| (k.to_string(), v)).collect()),
        Err(e) => Err(e),
    }
}

/// 前端量完内容尺寸后叫窗口贴合（宽高是逻辑像素）。
#[tauri::command]
fn fit_window(app: tauri::AppHandle, width: f64, height: f64) -> Result<(), String> {
    let Some(w) = app.get_webview_window(WIN) else {
        return Err("窗口不在了".into());
    };
    let cw = width.max(120.0).min(1400.0);
    let ch = height.max(48.0).min(1200.0);
    w.set_size(tauri::LogicalSize::new(cw, ch)).map_err(|e| e.to_string())
}

/// 保存布局：每颗的位置/缩放/隐藏，以及面板自己的位置。
#[derive(serde::Deserialize)]
struct LayoutTile {
    siid: i64,
    x: f64,
    y: f64,
    scale: f64,
    hidden: bool,
}

#[tauri::command]
fn save_layout(app: tauri::AppHandle, tiles: Vec<LayoutTile>) -> Result<(), String> {
    let st = app.state::<AppState>();
    {
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        for t in tiles {
            if let Some(item) = cfg.tiles.iter_mut().find(|it| it.siid == t.siid) {
                item.x = t.x;
                item.y = t.y;
                if t.scale > 0.0 {
                    item.scale = t.scale;
                }
                if t.hidden {
                    item.hidden = Some(true);
                } else {
                    item.hidden = None;
                }
            }
        }
    }
    st.save_cfg()
}

#[tauri::command]
fn set_theme(app: tauri::AppHandle, name: String) -> Result<serde_json::Value, String> {
    let name = name.to_lowercase();
    if !theme::is_known(&name) {
        return Err(format!("没有这套配色：{name}"));
    }
    let st = app.state::<AppState>();
    {
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        cfg.theme = name.clone();
    }
    st.save_cfg()?;
    Ok(theme::palette(&name))
}

#[tauri::command]
fn set_flag(app: tauri::AppHandle, key: String, value: bool) -> Result<(), String> {
    let st = app.state::<AppState>();
    {
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        match key.as_str() {
            "show_header" => cfg.show_header = value,
            "locked" => cfg.locked = value,
            "always_on_top" => cfg.always_on_top = value,
            _ => return Err(format!("不认识的开关：{key}")),
        }
    }
    if key == "always_on_top" {
        if let Some(w) = app.get_webview_window(WIN) {
            let _ = w.set_always_on_top(value);
        }
    }
    st.save_cfg()
}

#[tauri::command]
async fn probe_channels(app: tauri::AppHandle, limit: i64) -> Result<Vec<i64>, String> {
    let st = app.state::<AppState>();
    st.probe(limit).await
}

#[tauri::command]
async fn devices(app: tauri::AppHandle) -> Result<Vec<serde_json::Value>, String> {
    let st = app.state::<AppState>();
    st.devices().await
}

/// 改一颗按钮的任一属性（名字、备注、形状、大小、方向、字体、显隐、位置）。
#[tauri::command]
fn update_tile(app: tauri::AppHandle, siid: i64, patch: serde_json::Value) -> Result<(), String> {
    let st = app.state::<AppState>();
    {
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        let Some(t) = cfg.tiles.iter_mut().find(|t| t.siid == siid) else {
            return Err(format!("面板上没有 siid {siid}"));
        };
        let obj = patch.as_object().ok_or("参数格式不对")?;
        for (k, v) in obj {
            match k.as_str() {
                "name" => t.name = v.as_str().unwrap_or_default().to_string(),
                "note" => t.note = v.as_str().unwrap_or_default().to_string(),
                "shape" => t.shape = v.as_str().unwrap_or("square").to_string(),
                "custom_ratio" => {
                    t.custom_ratio = v.as_str().filter(|s| !s.trim().is_empty()).map(|s| s.to_string())
                }
                "scale" => {
                    // 0 表示「跟随整体」，别钳成 0.6；其余照 Python 的 0.6–1.6 钳
                    let raw = v.as_f64().unwrap_or(1.0);
                    t.scale = if raw <= 0.0 { 0.0 } else { raw.clamp(0.6, 1.6) };
                }
                "text_dir" => t.text_dir = v.as_str().map(|s| s.to_string()),
                "font_size" => t.font_size = v.as_f64().map(|f| f.clamp(6.0, 96.0)),
                "font_color" => {
                    t.font_color = v.as_str().filter(|s| !s.trim().is_empty()).map(|s| s.to_string())
                }
                "font_family" => {
                    let s = v.as_str().unwrap_or("").trim().to_string();
                    if s.is_empty() {
                        t.extra.remove("font_family");
                    } else {
                        t.extra.insert("font_family".into(), serde_json::Value::String(s));
                    }
                }
                "hidden" => t.hidden = if v.as_bool().unwrap_or(false) { Some(true) } else { None },
                "x" => t.x = v.as_f64().unwrap_or(t.x),
                "y" => t.y = v.as_f64().unwrap_or(t.y),
                _ => {}
            }
        }
    }
    st.save_cfg()
}

#[tauri::command]
fn add_tile(app: tauri::AppHandle, siid: i64, name: String) -> Result<(), String> {
    let st = app.state::<AppState>();
    {
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        if cfg.tiles.iter().any(|t| t.siid == siid) {
            if let Some(t) = cfg.tiles.iter_mut().find(|t| t.siid == siid) {
                t.hidden = None;
            }
        } else {
            let cols = cfg.grid.cols.max(1) as f64;
            let idx = cfg.tiles.len() as f64;
            let x = idx % cols;
            let y = (idx / cols).floor();
            cfg.tiles.push(config::Tile {
                siid,
                name: if name.trim().is_empty() { format!("siid {siid}") } else { name },
                note: String::new(),
                x,
                y,
                shape: "square".into(),
                custom_ratio: None,
                scale: 1.0,
                text_dir: None,
                font_size: None,
                font_color: None,
                hidden: None,
                extra: serde_json::Map::new(),
            });
        }
    }
    st.save_cfg()
}

#[tauri::command]
fn remove_tile(app: tauri::AppHandle, siid: i64) -> Result<(), String> {
    let st = app.state::<AppState>();
    {
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        cfg.tiles.retain(|t| t.siid != siid);
    }
    st.save_cfg()
}

/// 闪一下：通 0.4 秒再断（用于认灯）。
#[tauri::command]
async fn flash(app: tauri::AppHandle, siid: i64) -> Result<(), String> {
    let st = app.state::<AppState>();
    st.set_value(siid, true).await?;
    emit_values(&app);
    tokio::time::sleep(std::time::Duration::from_millis(400)).await;
    st.set_value(siid, false).await?;
    emit_values(&app);
    Ok(())
}

/// 设置页配色下拉用：每套配一个代表色块。
#[tauri::command]
fn theme_swatches() -> Vec<(String, String, String)> {
    theme::THEME_ORDER
        .iter()
        .map(|(k, n)| {
            let p = theme::palette(k);
            let c = p
                .get("on_stops")
                .and_then(|v| v.as_array())
                .and_then(|a| a.get(1))
                .and_then(|v| v.as_array())
                .map(|rgb| {
                    format!(
                        "#{:02X}{:02X}{:02X}",
                        rgb[0].as_f64().unwrap_or(0.0) as u8,
                        rgb[1].as_f64().unwrap_or(0.0) as u8,
                        rgb[2].as_f64().unwrap_or(0.0) as u8
                    )
                })
                .unwrap_or_else(|| "#888888".to_string());
            (k.to_string(), n.to_string(), c)
        })
        .collect()
}

/// 前端出错时留个痕迹（写到程序目录的 debug.log），排查白屏用。
#[tauri::command]
fn log_client(msg: String) {
    use std::io::Write;
    let p = config::app_dir().join("debug.log");
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(p) {
        let _ = writeln!(f, "[client] {msg}");
    }
}

#[tauri::command]
fn hide_panel(app: tauri::AppHandle) {
    if let Some(w) = app.get_webview_window(WIN) {
        let _ = w.hide();
    }
}

#[tauri::command]
fn quit_app(app: tauri::AppHandle) {
    // 装了守护服务的话，主动退出要留个「别再拉起」的记号，否则 5 秒后又被拉起来
    if service::installed() {
        service::set_pause();
    }
    app.exit(0);
}

/// 设置窗用：把整份配置原样给前端（带着 deskbook 等遗留块，改完整体写回）。
#[tauri::command]
fn config_json(state: tauri::State<'_, AppState>) -> serde_json::Value {
    let cfg = state.cfg_snapshot();
    serde_json::to_value(&cfg).unwrap_or(serde_json::Value::Null)
}

/// 设置窗保存：前端回传全量配置，反序列化后落盘，并通知面板重画。
#[tauri::command]
fn save_config(app: tauri::AppHandle, state: tauri::State<'_, AppState>, cfg: serde_json::Value) -> Result<(), String> {
    let new_cfg: config::Config = serde_json::from_value(cfg).map_err(|e| format!("配置格式不对：{e}"))?;
    state.replace_cfg(new_cfg)?;
    let _ = app.emit("reload", ());
    // 主题/透明度/字号变化后窗口尺寸可能要重算
    if let Some(w) = app.get_webview_window(WIN) {
        let _ = w.set_always_on_top(state.cfg_snapshot().always_on_top);
    }
    sync_pinbar(&app);
    Ok(())
}

/// 在 IPC 回调 / 托盘菜单回调里**同步**建窗会把主线程钉死：WebView2 的窗口只能在事件循环
/// 里建，回调里同步 build() 会让主线程去等一个永远不会被处理的消息，结果就是一块白板 +
/// 标题栏「(未响应)」——任务栏小按钮右键弹设置窗时看到的就是这个。
///
/// 光把 build() 挪到别的线程也不行：Tauri 内部会跨线程等主线程执行建窗，主线程照样被卡住
/// （窗口能出来，但整个进程从此不响应任何消息）。唯一正确的做法是把「建窗」投递给主线程
/// 的事件循环（run_on_main_thread），让事件循环自己在泵消息的时候建 —— 建完就恢复。
fn open_window_later<F>(app: &tauri::AppHandle, f: F)
where
    F: FnOnce() + Send + 'static,
{
    let app = app.clone();
    std::thread::spawn(move || {
        // 先让当前 IPC / 菜单事件彻底走完，再往主线程投
        std::thread::sleep(std::time::Duration::from_millis(60));
        if let Err(e) = app.run_on_main_thread(f) {
            log_line("window", &format!("run_on_main_thread failed: {e}"));
        }
    });
}

fn log_line(tag: &str, msg: &str) {
    use std::io::Write;
    let p = config::app_dir().join("debug.log");
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(p) {
        let _ = writeln!(f, "[{tag}] {msg}");
    }
}

#[tauri::command]
fn open_settings(app: tauri::AppHandle, tab: Option<String>) -> Result<(), String> {
    let t = tab.unwrap_or_else(|| "common".to_string());
    let h = app.clone();
    open_window_later(&app, move || {
        match open_settings_win(&h, &t) {
            Ok(()) => log_line("settings", &format!("open tab={t} ok")),
            // 失败必须落日志：原来这里 `let _ =`，用户只看到「点了没反应」
            Err(e) => log_line("settings", &format!("build failed: {e}")),
        }
    });
    Ok(())
}

fn open_settings_win(app: &tauri::AppHandle, tab: &str) -> tauri::Result<()> {
    if let Some(w) = app.get_webview_window("settings") {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
        return Ok(());
    }
    WebviewWindowBuilder::new(app, "settings", WebviewUrl::App(format!("settings.html?tab={tab}").into()))
        .title("MiStripPanel 详细设置")
        // 跟原程序一样：不要系统标题栏，整窗自绘（圆角窗口配系统标题栏总会差几个像素）
        .decorations(false)
        .transparent(true)
        // 与面板窗、任务栏窗一致：shadow(true) 在 Windows 上会给无边框窗加一圈
        // WS_THICKFRAME + 系统阴影，圆角外面那四个角就露出一块白 —— 用户看到的就是
        // 「设置窗口四个角是白的」。这里必须显式关掉。
        .shadow(false)
        .inner_size(1120.0, 700.0)
        .min_inner_size(680.0, 400.0)
        .center()
        .build()?;
    Ok(())
}

fn toggle_panel_visible(app: &tauri::AppHandle) {
    let Some(w) = app.get_webview_window(WIN) else { return };
    let visible = w.is_visible().unwrap_or(false);
    if visible {
        let _ = w.hide();
    } else {
        let _ = w.show();
        let _ = w.set_focus();
    }
}

/// 热键用：跟原程序一样三段轮 —— 叫到最上层 → 取消总在最前（沉回普通层）→ 隐藏。
fn cycle_panel_visible(app: &tauri::AppHandle) {
    let Some(w) = app.get_webview_window(WIN) else { return };
    let visible = w.is_visible().unwrap_or(false);
    let on_top = w.is_always_on_top().unwrap_or(false);
    let st = app.state::<AppState>();

    if !visible {
        let _ = w.show();
        let _ = w.set_always_on_top(true);
        let _ = w.set_focus();
        if let Ok(mut cfg) = st.cfg.lock() {
            cfg.always_on_top = true;
        }
    } else if on_top {
        let _ = w.set_always_on_top(false);
        if let Ok(mut cfg) = st.cfg.lock() {
            cfg.always_on_top = false;
        }
    } else {
        let _ = w.hide();
        return;
    }
    let _ = st.save_cfg();
    // 让面板/设置页把「总在最前」勾选、按钮上的图钉状态一起变
    let _ = app.emit(
        "reload",
        serde_json::json!({ "always_on_top": st.cfg_snapshot().always_on_top }),
    );
}

/* ── 任务栏小按钮 ── */

fn pinbar_payload(app: &tauri::AppHandle) -> serde_json::Value {
    let st = app.state::<AppState>();
    let cfg = st.cfg_snapshot();
    let tb = &cfg.taskbar;
    let theme_key = if tb.theme.trim().is_empty() { cfg.theme.clone() } else { tb.theme.clone() };
    let pal = theme::palette(&theme_key);
    let dpr = app
        .get_webview_window(PINBAR)
        .and_then(|w| w.scale_factor().ok())
        .unwrap_or(1.0);
    let values = st.values_snapshot();
    let geo = pinbar::taskbar_geom(dpr);
    let (bbox, placed) = match geo {
        Some(g) => pinbar::layout(&tb.items, &values, g, tb.rows.max(1), !cfg.always_on_top),
        None => (Vec::new(), Vec::new()),
    };
    let opacity = tb.extra.get("opacity").and_then(|v| v.as_f64()).unwrap_or(100.0);
    serde_json::json!({
        "pins": placed,
        "bbox": bbox,
        "palette": pal,
        "font_px": tb.font_px,
        "opacity": opacity,
        "dpr": dpr,
    })
}

/// 前台是不是铺满整块屏幕的窗口（全屏视频、全屏游戏）。
/// 照 panel.py::_foreground_fullscreen 抄：壳窗口、桌面、Shell 窗口都排掉，
/// 而且只有全屏窗口正好压在本机任务栏那块屏上才算 —— 别的屏在放全屏，任务栏这排照常摆着。
fn foreground_fullscreen() -> bool {
    use windows::core::PCWSTR;
    use windows::Win32::Foundation::{RECT, RECT as _R};
    use windows::Win32::Graphics::Gdi::{
        GetMonitorInfoW, MonitorFromWindow, MONITORINFO, MONITOR_DEFAULTTONEAREST,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        FindWindowW, GetClassNameW, GetDesktopWindow, GetForegroundWindow, GetShellWindow,
        GetWindowRect, GetWindowThreadProcessId,
    };
    unsafe {
        let hwnd = GetForegroundWindow();
        if hwnd.0.is_null() {
            return false;
        }
        let mut pid = 0u32;
        GetWindowThreadProcessId(hwnd, Some(&mut pid));
        if pid == std::process::id() {
            return false;
        }
        // 桌面、开始菜单、任务栏这些壳窗口不是全屏视频（点桌面、Win+D 时 Progman 会变前台）
        let mut buf = [0u16; 96];
        let n = GetClassNameW(hwnd, &mut buf);
        let cls = if n > 0 { String::from_utf16_lossy(&buf[..n as usize]) } else { String::new() };
        const SHELL_CLASSES: [&str; 11] = [
            "Progman",
            "WorkerW",
            "Shell_TrayWnd",
            "Shell_SecondaryTrayWnd",
            "TaskListThumbnailWnd",
            "ForegroundStaging",
            "MultitaskingViewFrame",
            "XamlExplorerHostIslandWindow",
            "Windows.UI.Core.CoreWindow",
            "ApplicationManager_DesktopShellWindow",
            "Windows.Internal.Shell.TabProxyWindow",
        ];
        if SHELL_CLASSES.contains(&cls.as_str()) {
            return false;
        }
        if hwnd == GetDesktopWindow() || hwnd == GetShellWindow() {
            return false;
        }
        let mut rect = RECT::default();
        if GetWindowRect(hwnd, &mut rect).is_err() {
            return false;
        }
        let mon = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
        if mon.0.is_null() {
            return false;
        }
        if let Ok(tray) = FindWindowW(windows::core::w!("Shell_TrayWnd"), PCWSTR::null()) {
            if !tray.0.is_null() {
                let tm = MonitorFromWindow(tray, MONITOR_DEFAULTTONEAREST);
                if !tm.0.is_null() && tm != mon {
                    return false;
                }
            }
        }
        let mut info = MONITORINFO {
            cbSize: std::mem::size_of::<MONITORINFO>() as u32,
            ..Default::default()
        };
        if !GetMonitorInfoW(mon, &mut info).as_bool() {
            return false;
        }
        let m: _R = info.rcMonitor;
        let tol = 2;
        (rect.left - m.left).abs() <= tol
            && (rect.top - m.top).abs() <= tol
            && (rect.right - m.right).abs() <= tol
            && (rect.bottom - m.bottom).abs() <= tol
    }
}

/// 对一次位：任务栏动了、换主题变高、被 Start11 重建都跟得上。
fn sync_pinbar(app: &tauri::AppHandle) {
    use std::sync::atomic::{AtomicBool, Ordering};
    static HIDDEN_BY_FULLSCREEN: AtomicBool = AtomicBool::new(false);

    let Some(w) = app.get_webview_window(PINBAR) else { return };
    let st = app.state::<AppState>();
    let cfg = st.cfg_snapshot();
    let want = cfg.taskbar_button && !cfg.taskbar.items.is_empty();
    if !want {
        let _ = w.hide();
        HIDDEN_BY_FULLSCREEN.store(false, Ordering::Relaxed);
        return;
    }
    // 前台在放全屏视频/游戏：先把这排小按钮收起来，退出全屏再摆回来
    if foreground_fullscreen() {
        if !HIDDEN_BY_FULLSCREEN.swap(true, Ordering::Relaxed) {
            let _ = w.hide();
        }
        return;
    }
    if HIDDEN_BY_FULLSCREEN.swap(false, Ordering::Relaxed) {
        // 不收焦点地重新显示（窗口本来就带 WS_EX_NOACTIVATE）
        let _ = w.show();
    }
    // 任务栏（Start11/资源管理器）一刷新就爱把我们这排盖住或被人藏起来：
    // 每轮对位都重新声明置顶 + 确认可见（Python 版是 raise_pin() 每轮抬一次）
    if !w.is_visible().unwrap_or(false) {
        let _ = w.show();
    }
    pinbar::raise_topmost(app);
    let payload = pinbar_payload(app);
    {
        // 只在这种"条数变了"的时候落一行日志，避免每秒刷盘
        use std::io::Write;
        use std::sync::atomic::{AtomicUsize, Ordering};
        static LAST: AtomicUsize = AtomicUsize::new(usize::MAX);
        let n = payload["pins"].as_array().map(|a| a.len()).unwrap_or(0);
        if LAST.swap(n, Ordering::Relaxed) != n {
            let keys: Vec<String> = cfg
                .taskbar
                .items
                .iter()
                .filter(|i| i.show)
                .map(|i| i.key.clone())
                .collect();
            let p = config::app_dir().join("debug.log");
            if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(p) {
                let _ = writeln!(f, "[pinbar] pins={n} shown_items={keys:?}");
            }
        }
    }
    let bbox = payload["bbox"].as_array().cloned().unwrap_or_default();
    if bbox.len() < 4 {
        // 量不到任务栏（正在重建）：先留着，等下一轮
        return;
    }
    let x = bbox[0].as_f64().unwrap_or(0.0);
    let y = bbox[1].as_f64().unwrap_or(0.0);
    let bw = bbox[2].as_f64().unwrap_or(10.0);
    let bh = bbox[3].as_f64().unwrap_or(10.0);

    let _ = w.set_position(tauri::LogicalPosition::new(x, y));
    let _ = w.set_size(tauri::LogicalSize::new(bw, bh));

    let dpr = payload["dpr"].as_f64().unwrap_or(1.0);
    if let Ok(h) = w.hwnd() {
        pinbar::set_pin_region(h.0 as isize, &[], 0.0);
        let placed: Vec<pinbar::Placed> = serde_json::from_value(payload["pins"].clone()).unwrap_or_default();
        pinbar::set_pin_region(h.0 as isize, &placed, dpr);
        // 别抢焦点：点小按钮不能把任务栏/前景窗口的焦点拿走
        unsafe {
            use windows::Win32::UI::WindowsAndMessaging::{
                GetWindowLongPtrW, SetWindowLongPtrW, GWL_EXSTYLE, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW,
            };
            let hwnd = windows::Win32::Foundation::HWND(h.0 as *mut _);
            let ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
            let want_ex = ex | WS_EX_NOACTIVATE.0 as isize | WS_EX_TOOLWINDOW.0 as isize;
            if want_ex != ex {
                SetWindowLongPtrW(hwnd, GWL_EXSTYLE, want_ex);
            }
        }
    }
    if !w.is_visible().unwrap_or(false) {
        let _ = w.show();
    }
    let _ = app.emit_to(PINBAR, "pin_layout", payload);
}

/// 面板整体缩放：Ctrl+滚轮 / 设置页滑块都走这里。
#[tauri::command]
fn set_scale(app: tauri::AppHandle, scale: f64) -> Result<f64, String> {
    let st = app.state::<AppState>();
    let v = scale.clamp(0.6, 2.5);
    {
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        cfg.scale = v;
    }
    st.save_cfg()?;
    Ok(v)
}

#[tauri::command]
fn test_rows(app: tauri::AppHandle) -> serde_json::Value {
    let st = app.state::<AppState>();
    let cfg = st.cfg_snapshot();
    let mut tiles = cfg.tiles.clone();
    // 按 siid 从小到大：设备自己的通道号才是稳定的，不跟面板摆放顺序走
    tiles.sort_by_key(|t| t.siid);
    let rows: Vec<serde_json::Value> = tiles
        .iter()
        .enumerate()
        .map(|(i, t)| {
            let listed = !t
                .extra
                .get("setting_hidden")
                .and_then(|v| v.as_bool())
                .unwrap_or(false);
            serde_json::json!({
                "siid": t.siid,
                "index": i + 1,
                "name": t.name,
                "note": t.note,
                "hidden": t.hidden.unwrap_or(false),
                "listed": listed,
            })
        })
        .collect();
    serde_json::json!({ "rows": rows })
}

#[tauri::command]
fn set_listed(app: tauri::AppHandle, siid: i64, listed: bool) -> Result<(), String> {
    let st = app.state::<AppState>();
    {
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        let Some(t) = cfg.tiles.iter_mut().find(|t| t.siid == siid) else {
            return Err(format!("面板上没有 siid {siid}"));
        };
        if listed {
            t.extra.remove("setting_hidden");
        } else {
            t.extra.insert("setting_hidden".into(), serde_json::Value::Bool(true));
        }
    }
    st.save_cfg()?;
    let _ = app.emit("reload", ());
    Ok(())
}

/// 写备注：备注是这个孔接的啥；按钮字没单独改过的就跟着备注走。
#[tauri::command]
fn save_remarks(
    app: tauri::AppHandle,
    remarks: HashMap<String, String>,
) -> Result<serde_json::Value, String> {
    let st = app.state::<AppState>();
    let mut changed = 0;
    let mut followed = 0;
    {
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        for (k, raw) in remarks.iter() {
            let Ok(siid) = k.trim().parse::<i64>() else { continue };
            let Some(t) = cfg.tiles.iter_mut().find(|t| t.siid == siid) else { continue };
            let text = raw.trim().to_string();
            let old = t.note.trim().to_string();
            if text == old {
                continue;
            }
            t.note = text.clone();
            let name_now = t.name.trim().to_string();
            if name_now.is_empty() || name_now == old {
                if text.is_empty() {
                    t.name = format!("第 {siid} 路");
                } else {
                    t.name = text.clone();
                    followed += 1;
                }
            }
            changed += 1;
        }
    }
    if changed > 0 {
        st.save_cfg()?;
        let _ = app.emit("reload", ());
        sync_pinbar(&app);
    }
    Ok(serde_json::json!({ "changed": changed, "followed": followed }))
}

#[tauri::command]
fn fit_test(app: tauri::AppHandle, height: f64) -> Result<(), String> {
    let Some(w) = app.get_webview_window("testdlg") else {
        return Err("窗口不在了".into());
    };
    let h = height.max(220.0).min(900.0);
    w.set_size(tauri::LogicalSize::new(560.0, h)).map_err(|e| e.to_string())
}

#[tauri::command]
fn open_test_dialog(app: tauri::AppHandle) -> Result<(), String> {
    let h = app.clone();
    open_window_later(&app, move || {
        if let Err(e) = open_test_win(&h) {
            log_line("testdlg", &format!("build failed: {e}"));
        }
    });
    Ok(())
}

fn open_test_win(app: &tauri::AppHandle) -> tauri::Result<()> {
    if let Some(w) = app.get_webview_window("testdlg") {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
        return Ok(());
    }
    WebviewWindowBuilder::new(app, "testdlg", WebviewUrl::App("testdlg.html".into()))
        .title("按钮测试与备注")
        .inner_size(560.0, 460.0)
        .min_inner_size(520.0, 260.0)
        .always_on_top(true)
        .resizable(false)
        .build()?;
    Ok(())
}

#[tauri::command]
fn pinbar_data(app: tauri::AppHandle) -> serde_json::Value {
    pinbar_payload(&app)
}

#[tauri::command]
async fn pin_click(app: tauri::AppHandle, key: String) -> Result<(), String> {
    if key == "panel" {
        toggle_panel_visible(&app);
        return Ok(());
    }
    if key.starts_with("link:") {
        return link_open(app.clone(), key);
    }
    let siid: i64 = key.parse().map_err(|_| "这一颗不认识".to_string())?;
    let st = app.state::<AppState>();
    let cur = st.values_snapshot().get(&siid).copied().unwrap_or(false);
    st.set_value(siid, !cur).await?;
    emit_values(&app);
    sync_pinbar(&app);
    Ok(())
}

/* ── 任务栏快捷方式（link:N） ── */

fn settings_hwnd(app: &tauri::AppHandle) -> Option<isize> {
    app.get_webview_window("settings")
        .and_then(|w| w.hwnd().ok())
        .map(|h| h.0 as isize)
}

/// 从 1 往上找第一个没被占用的 link:N（和 panel.py 的 _next_link_key 一样）。
fn next_link_key(cfg: &config::Config) -> String {
    let mut n = 1u32;
    loop {
        let k = format!("link:{n}");
        if !cfg.taskbar.items.iter().any(|i| i.key == k) {
            return k;
        }
        n += 1;
    }
}

/// 新条目落在哪一行：跟「已经显示出来的条目里出现次数多的那一行」走。
fn home_row(cfg: &config::Config) -> u32 {
    let mut one = 0;
    let mut two = 0;
    for it in cfg.taskbar.items.iter().filter(|i| i.show) {
        if it.row == 2 {
            two += 1;
        } else {
            one += 1;
        }
    }
    if two > one {
        2
    } else {
        1
    }
}

fn after_link_change(app: &tauri::AppHandle) -> serde_json::Value {
    let _ = app.emit("reload", ());
    sync_pinbar(app);
    config_json(app.state::<AppState>())
}

/// 挑一个程序/文件（dir=false）或文件夹（dir=true）当目标；用户取消就原样返回配置。
#[tauri::command]
/// 挑目标（「选程序或文件…」「选文件夹…」与点开空目标时的兜底共用）。
/// missing 有值＝原来那个目标不见了，标题上说明一下（panel.py::_choose_link_target 的 missing 参数）。
fn choose_target(
    app: &tauri::AppHandle,
    key: &str,
    dir: bool,
    initial: Option<&str>,
    missing: Option<&str>,
) -> Result<serde_json::Value, String> {
    let st = app.state::<AppState>();
    let key = key.trim().to_string();
    {
        let cfg = st.cfg_snapshot();
        if !cfg.taskbar.items.iter().any(|i| i.key == key) {
            return Err(format!("没有这一条：{key}"));
        }
    }
    let owner = settings_hwnd(app);
    let title_file = match missing {
        Some(p) => format!("原来的目标不在了（{p}），重新选一个"),
        None => "选择程序或文件".to_string(),
    };
    let picked = if dir {
        crate::link::pick_dir("选择文件夹", owner)
    } else {
        crate::link::pick_file(
            &title_file,
            &[("程序或快捷方式", "*.exe;*.lnk;*.url;*.bat;*.cmd"), ("所有文件", "*.*")],
            initial,
            owner,
        )
    };
    let Some(p) = picked else {
        return Ok(config_json(app.state::<AppState>()));
    };
    {
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        let Some(it) = cfg.taskbar.items.iter_mut().find(|i| i.key == key) else {
            return Err(format!("没有这一条：{key}"));
        };
        // 换了目标就回到「按文件名显示」，名字不再脱钩（panel.py 的 _set_link_path 同此）
        it.extra.remove("label");
        it.path = Some(p.clone());
        it.show = true;
    }
    crate::link::forget(&p);
    st.save_cfg()?;
    Ok(after_link_change(app))
}

#[tauri::command]
fn link_choose(
    app: tauri::AppHandle,
    key: String,
    dir: Option<bool>,
    initial: Option<String>,
) -> Result<serde_json::Value, String> {
    choose_target(&app, &key, dir.unwrap_or(false), initial.as_deref(), None)
}

/// 「＋ 添加快捷方式」：没给路径就先挑。返回新配置。
#[tauri::command]
fn link_add(
    app: tauri::AppHandle,
    path: Option<String>,
    dir: Option<bool>,
) -> Result<serde_json::Value, String> {
    let st = app.state::<AppState>();
    let mut picked = path.map(|s| s.trim().to_string()).filter(|s| !s.is_empty());
    if picked.is_none() {
        let owner = settings_hwnd(&app);
        picked = if dir.unwrap_or(false) {
            crate::link::pick_dir("选择文件夹", owner)
        } else {
            crate::link::pick_file(
                "选择程序或文件",
                &[("程序或快捷方式", "*.exe;*.lnk;*.url;*.bat;*.cmd"), ("所有文件", "*.*")],
                None,
                owner,
            )
        };
    }
    let Some(p) = picked else {
        return Ok(config_json(app.state::<AppState>()));
    };
    {
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        let key = next_link_key(&cfg);
        let row = home_row(&cfg);
        let mut extra = serde_json::Map::new();
        extra.insert("side".into(), serde_json::Value::String("right".into()));
        cfg.taskbar.items.push(config::TaskbarItem {
            key,
            show: true,
            size: 1.0,
            shape: "square".into(),
            row,
            label: String::new(),
            span: "queue".into(),
            path: Some(p.clone()),
            extra,
        });
    }
    crate::link::forget(&p);
    st.save_cfg()?;
    Ok(after_link_change(&app))
}

/// 拖进来的多份：第一份设成这条的目标，其余各追加一条（panel.py 的 _drop_link_paths）。
#[tauri::command]
fn link_drop(
    app: tauri::AppHandle,
    key: Option<String>,
    paths: Vec<String>,
) -> Result<serde_json::Value, String> {
    let st = app.state::<AppState>();
    let mut list: Vec<String> = paths
        .into_iter()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty() && std::path::Path::new(s).exists())
        .collect();
    if list.is_empty() {
        return Ok(config_json(app.state::<AppState>()));
    }
    {
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        let mut first = list.remove(0);
        let target_key = match key.as_deref().map(str::trim).filter(|k| !k.is_empty()) {
            Some(k) if cfg.taskbar.items.iter().any(|i| i.key == k) => k.to_string(),
            _ => {
                let k = next_link_key(&cfg);
                let row = home_row(&cfg);
                let mut extra = serde_json::Map::new();
                extra.insert("side".into(), serde_json::Value::String("right".into()));
                cfg.taskbar.items.push(config::TaskbarItem {
                    key: k.clone(),
                    show: true,
                    size: 1.0,
                    shape: "square".into(),
                    row,
                    label: String::new(),
                    span: "queue".into(),
                    path: None,
                    extra,
                });
                k
            }
        };
        if let Some(it) = cfg.taskbar.items.iter_mut().find(|i| i.key == target_key) {
            it.extra.remove("label");
            it.path = Some(std::mem::take(&mut first));
            it.show = true;
        }
        for p in list {
            let k = next_link_key(&cfg);
            let row = home_row(&cfg);
            let mut extra = serde_json::Map::new();
            extra.insert("side".into(), serde_json::Value::String("right".into()));
            cfg.taskbar.items.push(config::TaskbarItem {
                key: k,
                show: true,
                size: 1.0,
                shape: "square".into(),
                row,
                label: String::new(),
                span: "queue".into(),
                path: Some(p),
                extra,
            });
        }
    }
    crate::link::clear_cache();
    st.save_cfg()?;
    Ok(after_link_change(&app))
}

/// 直接给这条设目标（不弹对话框）。
#[tauri::command]
fn link_set_path(app: tauri::AppHandle, key: String, path: String) -> Result<serde_json::Value, String> {
    let p = path.trim().to_string();
    if p.is_empty() || !std::path::Path::new(&p).exists() {
        return Err(format!("找不到：{p}"));
    }
    let st = app.state::<AppState>();
    {
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        let Some(it) = cfg.taskbar.items.iter_mut().find(|i| i.key == key.trim()) else {
            return Err(format!("没有这一条：{key}"));
        };
        it.extra.remove("label");
        it.path = Some(p.clone());
        it.show = true;
    }
    crate::link::forget(&p);
    st.save_cfg()?;
    Ok(after_link_change(&app))
}

/// 换图标：给了路径就用自己的图，给空就用回系统图标。
#[tauri::command]
fn link_set_icon(
    app: tauri::AppHandle,
    key: String,
    icon: Option<String>,
) -> Result<serde_json::Value, String> {
    let st = app.state::<AppState>();
    let icon = icon.map(|s| s.trim().to_string()).filter(|s| !s.is_empty());
    let mut target = String::new();
    {
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        let Some(it) = cfg.taskbar.items.iter_mut().find(|i| i.key == key.trim()) else {
            return Err(format!("没有这一条：{key}"));
        };
        target = it.path.clone().unwrap_or_default();
        match &icon {
            Some(v) => {
                it.extra.insert("icon".into(), serde_json::Value::String(v.clone()));
            }
            None => {
                it.extra.remove("icon");
            }
        }
    }
    crate::link::forget(&target);
    st.save_cfg()?;
    Ok(after_link_change(&app))
}

/// 弹出挑图片的对话框选图标。
#[tauri::command]
fn link_pick_icon(app: tauri::AppHandle, key: String) -> Result<serde_json::Value, String> {
    let owner = settings_hwnd(&app);
    let picked = crate::link::pick_file(
        "选一个图标",
        &[
            ("图标图片", "*.ico;*.png;*.bmp;*.jpg;*.jpeg"),
            ("程序或文件（取它自己的图标）", "*.exe;*.lnk;*.url"),
            ("所有文件", "*.*"),
        ],
        None,
        owner,
    );
    let Some(p) = picked else {
        return Ok(config_json(app.state::<AppState>()));
    };
    link_set_icon(app, key, Some(p))
}

#[tauri::command]
fn link_remove(app: tauri::AppHandle, key: String) -> Result<serde_json::Value, String> {
    let st = app.state::<AppState>();
    {
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        let before = cfg.taskbar.items.len();
        cfg.taskbar.items.retain(|i| i.key != key.trim());
        if cfg.taskbar.items.len() == before {
            return Err(format!("没有这一条：{key}"));
        }
    }
    st.save_cfg()?;
    Ok(after_link_change(&app))
}

/// 打开这条指向的目标（左键点任务栏上那颗按钮走这里）。
#[tauri::command]
fn link_open(app: tauri::AppHandle, key: String) -> Result<(), String> {
    let st = app.state::<AppState>();
    let cfg = st.cfg_snapshot();
    let Some(it) = cfg.taskbar.items.iter().find(|i| i.key == key.trim()) else {
        return Err(format!("没有这一条：{key}"));
    };
    let Some(p) = it.path.clone().filter(|p| !p.trim().is_empty()) else {
        // 还没设目标：先让人挑一个，而不是报错（panel.py::_open_link）
        choose_target(&app, &key, false, None, None)?;
        return Ok(());
    };
    if !std::path::Path::new(&p).exists() {
        // 目标不在了：说明一下并重新挑
        choose_target(&app, &key, false, Some(&p), Some(&p))?;
        return Ok(());
    }
    crate::link::open_path(&p)
}

/// 设置页卡片上那颗图标（和任务栏上一致）。
#[tauri::command]
fn link_icon(app: tauri::AppHandle, key: String) -> Option<String> {
    let st = app.state::<AppState>();
    let cfg = st.cfg_snapshot();
    let it = cfg.taskbar.items.iter().find(|i| i.key == key.trim())?;
    let p = it.path.clone()?;
    let custom = it.extra.get("icon").and_then(|v| v.as_str());
    crate::link::icon_data_url(&p, custom)
}


fn start_poller(app: tauri::AppHandle) {
    tauri::async_runtime::spawn(async move {
        loop {
            let interval = {
                let st = app.state::<AppState>();
                let cfg = st.cfg_snapshot();
                cfg.refresh_interval.clamp(1, 3600)
            };
            tokio::time::sleep(std::time::Duration::from_secs(interval)).await;
            let st = app.state::<AppState>();
            let _ = st.refresh_values().await;
            emit_values(&app);
            sync_pinbar(&app);
        }
    });
}

/// 任务栏会被 Start11 / 换分辨率 / 全屏应用改来改去，1.2 秒对一次位。
fn start_pin_sync(app: tauri::AppHandle) {
    tauri::async_runtime::spawn(async move {
        loop {
            tokio::time::sleep(std::time::Duration::from_millis(1200)).await;
            sync_pinbar(&app);
        }
    });
}

fn build_tray(app: &tauri::AppHandle) -> tauri::Result<()> {
    // 菜单条目与 panel.py 的 `_tray_menu` 一一对应：两项显示/隐藏、详细设置，
    // 四个勾选项（固定位置 / 总在最前 / 显示标题栏 / 开机自启），
    // 一个服务开关、重新读取配置、退出。勾选状态每次点完立刻回写。
    let cfg = app.state::<AppState>().cfg_snapshot();
    let show = MenuItem::with_id(app, "show", "显示面板", true, None::<&str>)?;
    let hide = MenuItem::with_id(app, "hide", "隐藏面板", true, None::<&str>)?;
    let settings = MenuItem::with_id(app, "settings", "详细设置", true, None::<&str>)?;
    let lock = CheckMenuItem::with_id(app, "lock", "固定位置", true, cfg.locked, None::<&str>)?;
    let top = CheckMenuItem::with_id(app, "top", "总在最前", true, cfg.always_on_top, None::<&str>)?;
    let header = CheckMenuItem::with_id(app, "header", "显示标题栏", true, cfg.show_header, None::<&str>)?;
    let auto = CheckMenuItem::with_id(app, "auto", "开机自启", true, service::autostart_enabled(), None::<&str>)?;
    let svc = CheckMenuItem::with_id(
        app,
        "svc",
        "以系统服务启动（守护）",
        true,
        service::installed(),
        None::<&str>,
    )?;
    let reload = MenuItem::with_id(app, "reload", "重新读取配置", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "退出", true, None::<&str>)?;
    let sep1 = PredefinedMenuItem::separator(app)?;
    let sep2 = PredefinedMenuItem::separator(app)?;
    let sep3 = PredefinedMenuItem::separator(app)?;
    let sep4 = PredefinedMenuItem::separator(app)?;
    let sep5 = PredefinedMenuItem::separator(app)?;
    let menu = Menu::with_items(
        app,
        &[
            &show,
            &hide,
            &sep1,
            &settings,
            &sep2,
            &lock,
            &top,
            &header,
            &sep3,
            &auto,
            &svc,
            &sep4,
            &reload,
            &sep5,
            &quit,
        ],
    )?;

    // 勾选项动作：改配置 → 写盘 → 让面板重画 → 把勾回写（和设置页里改是一个效果）
    let set_bool = |app: &tauri::AppHandle, key: &str, value: bool| {
        let st = app.state::<AppState>();
        if let Ok(mut cfg) = st.cfg.lock() {
            match key {
                "locked" => cfg.locked = value,
                "always_on_top" => cfg.always_on_top = value,
                "show_header" => cfg.show_header = value,
                _ => {}
            }
        }
        let _ = st.save_cfg();
        if key == "always_on_top" {
            if let Some(w) = app.get_webview_window(WIN) {
                let _ = w.set_always_on_top(value);
            }
        }
        let _ = app.emit("reload", ());
    };

    let mut builder = TrayIconBuilder::with_id("main")
        .tooltip("显示器电源面板")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(move |app, event| match event.id().as_ref() {
            "show" => {
                if let Some(w) = app.get_webview_window(WIN) {
                    let _ = w.show();
                    let _ = w.set_focus();
                }
            }
            "hide" => {
                if let Some(w) = app.get_webview_window(WIN) {
                    let _ = w.hide();
                }
            }
            "settings" => {
                let h = app.clone();
                open_window_later(app, move || {
                    if let Err(e) = open_settings_win(&h, "common") {
                        log_line("settings", &format!("tray build failed: {e}"));
                    }
                });
            }
            "lock" => {
                let now = !lock.is_checked().unwrap_or(false);
                let _ = lock.set_checked(now);
                set_bool(app, "locked", now);
            }
            "top" => {
                let now = !top.is_checked().unwrap_or(false);
                let _ = top.set_checked(now);
                set_bool(app, "always_on_top", now);
                sync_pinbar(app);
            }
            "header" => {
                let now = !header.is_checked().unwrap_or(false);
                let _ = header.set_checked(now);
                set_bool(app, "show_header", now);
            }
            "auto" => {
                let now = !auto.is_checked().unwrap_or(false);
                let _ = auto.set_checked(now);
                let _ = service::set_autostart(now);
            }
            "svc" => {
                let now = !svc.is_checked().unwrap_or(false);
                let _ = svc.set_checked(now);
                let action = if now { "install" } else { "uninstall" };
                if service::install().is_err() && now {
                    let _ = elevate_action(action);
                } else if !now {
                    let _ = service::uninstall();
                }
            }
            "reload" => {
                let cfg = config::load();
                let _ = app.state::<AppState>().replace_cfg(cfg);
                let _ = app.emit("reload", ());
                sync_pinbar(app);
            }
            "quit" => {
                if service::installed() {
                    service::set_pause();
                }
                app.exit(0);
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click { button: MouseButton::Left, button_state, .. } = event {
                if button_state == tauri::tray::MouseButtonState::Up {
                    toggle_panel_visible(tray.app_handle());
                }
            }
        });

    if let Some(icon) = app.default_window_icon().cloned() {
        builder = builder.icon(icon);
    }
    builder.build(app)?;
    Ok(())
}

/// 单实例：同一台机器只开一份，否则两个进程会抢同一个热键、任务栏会出现两排按钮。
fn single_instance() -> bool {
    use windows::core::HSTRING;
    use windows::Win32::Foundation::{GetLastError, ERROR_ALREADY_EXISTS};
    use windows::Win32::System::Threading::CreateMutexW;
    unsafe {
        match CreateMutexW(None, true, &HSTRING::from("Global\\MiStripPanel-SingleInstance")) {
            Ok(h) => {
                if GetLastError() == ERROR_ALREADY_EXISTS {
                    let _ = windows::Win32::Foundation::CloseHandle(h);
                    false
                } else {
                    // 句柄故意不关：整个进程生命周期都占着这个名字
                    std::mem::forget(h);
                    true
                }
            }
            Err(_) => true,
        }
    }
}

/// 设置页用：开机自启 / 守护服务的当前状态。
#[tauri::command]
fn runtime_flags() -> serde_json::Value {
    serde_json::json!({
        "autostart": service::autostart_enabled(),
        "service_installed": service::installed(),
        "service_text": service::state_text(),
        "service_name": service::SERVICE_NAME,
    })
}

#[tauri::command]
fn set_autostart_flag(enabled: bool) -> Result<(), String> {
    service::set_autostart(enabled)
}

#[tauri::command]
fn service_action(action: String) -> Result<String, String> {
    match action.as_str() {
        "install" => service::install(),
        "uninstall" => service::uninstall(),
        _ => Ok(service::state_text()),
    }
}

/// 提权跑一条自己（给托盘/菜单里的服务开关用，和设置页那个按钮同一条路）。
fn elevate_action(action: &str) -> Result<(), String> {
    use windows::core::HSTRING;
    use windows::Win32::UI::Shell::ShellExecuteW;
    use windows::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;
    let exe = std::env::current_exe().map_err(|e| format!("拿不到自己的路径：{e}"))?;
    let args = format!("--service-{action}");
    let ret = unsafe {
        ShellExecuteW(
            None,
            &HSTRING::from("runas"),
            &HSTRING::from(exe.to_string_lossy().to_string()),
            &HSTRING::from(args),
            None,
            SW_SHOWNORMAL,
        )
    };
    if (ret.0 as isize) > 32 {
        Ok(())
    } else {
        Err(format!("提权失败（返回 {}），可能点了取消", ret.0 as isize))
    }
}

/// 面板右键菜单 / 托盘里那些「外观」项：改一点看到一点，改完存盘并让面板重画。
/// 键名与 Python 版 config.json 里的一致，别新造。
#[tauri::command]
fn set_look(app: tauri::AppHandle, key: String, value: serde_json::Value) -> Result<(), String> {
    let st = app.state::<AppState>();
    {
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        match key.as_str() {
            "background_opacity" => {
                cfg.background_opacity = value.as_f64().unwrap_or(cfg.background_opacity).clamp(0.0, 1.0)
            }
            "button_opacity" => {
                cfg.button_opacity = value.as_f64().unwrap_or(cfg.button_opacity).clamp(0.0, 1.0)
            }
            "shape" => cfg.shape = value.as_str().unwrap_or("square").to_string(),
            "font_size" => {
                cfg.font_size = value.as_f64().unwrap_or(cfg.font_size).clamp(6.0, 60.0)
            }
            "theme" => cfg.theme = value.as_str().unwrap_or("fresh").to_string(),
            "custom_ratio" => {
                let s = value.as_str().unwrap_or("").trim().to_string();
                if s.is_empty() {
                    cfg.extra.remove("custom_ratio");
                } else {
                    cfg.extra.insert("custom_ratio".into(), serde_json::Value::String(s));
                }
            }
            "hover_activate" => cfg.hover_activate = value.as_bool().unwrap_or(true),
            _ => return Err(format!("不认识的外观项：{key}")),
        }
    }
    st.save_cfg()?;
    let _ = app.emit("reload", ());
    Ok(())
}

/// 系统里装了哪些字体（「按钮样式」对话框的字体下拉用，对应 Python 版的 QFontDatabase.families()）
#[tauri::command]
fn font_families() -> Vec<String> {
    use windows::Win32::Foundation::LPARAM;
    use windows::Win32::Graphics::Gdi::{
        CreateCompatibleDC, DeleteDC, EnumFontFamiliesExW, GetDC, ReleaseDC, DEFAULT_CHARSET,
        LOGFONTW, TEXTMETRICW,
    };

    unsafe extern "system" fn cb(
        lf: *const LOGFONTW,
        _tm: *const TEXTMETRICW,
        _ty: u32,
        lp: LPARAM,
    ) -> i32 {
        let names = &mut *(lp.0 as *mut Vec<String>);
        let mut s = String::new();
        for &c in (*lf).lfFaceName.iter() {
            if c == 0 {
                break;
            }
            s.push(char::from_u32(c as u32).unwrap_or('?'));
        }
        if !s.is_empty() && !s.starts_with('@') && !names.iter().any(|n| n == &s) {
            names.push(s);
        }
        1
    }

    let mut out: Vec<String> = Vec::new();
    unsafe {
        let mut hdc = CreateCompatibleDC(None);
        let mut from_screen = false;
        if hdc.0.is_null() {
            hdc = GetDC(None);
            from_screen = true;
        }
        if hdc.0.is_null() {
            return out;
        }
        let mut lf = LOGFONTW::default();
        lf.lfCharSet = DEFAULT_CHARSET;
        EnumFontFamiliesExW(hdc, &lf, Some(cb), LPARAM(&mut out as *mut _ as isize), 0);
        if from_screen {
            ReleaseDC(None, hdc);
        } else {
            let _ = DeleteDC(hdc);
        }
    }
    out.sort();
    out
}

/// 改插孔号：把某颗从第 a 路改成第 b 路（同时把任务栏里跟着它的那颗也改过去）。
#[tauri::command]
fn change_siid(app: tauri::AppHandle, from: i64, to: i64) -> Result<(), String> {
    if from == to {
        return Ok(());
    }
    let st = app.state::<AppState>();
    {
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        if cfg.tiles.iter().any(|t| t.siid == to) {
            return Err(format!("第 {to} 路已经被别的按钮占用"));
        }
        if let Some(t) = cfg.tiles.iter_mut().find(|t| t.siid == from) {
            t.siid = to;
        } else {
            return Err(format!("面板上没有 siid {from}"));
        }
        let old_key = from.to_string();
        for it in cfg.taskbar.items.iter_mut() {
            if it.key == old_key {
                it.key = to.to_string();
            }
        }
    }
    st.save_cfg()?;
    let _ = app.emit("reload", ());
    sync_pinbar(&app);
    Ok(())
}

/// 快捷方式改名：传空串＝回到「用默认名字」（按目标文件名显示）。
#[tauri::command]
fn link_rename(app: tauri::AppHandle, key: String, label: String) -> Result<serde_json::Value, String> {
    {
        let st = app.state::<AppState>();
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        let Some(it) = cfg.taskbar.items.iter_mut().find(|i| i.key == key) else {
            return Err("没有这一颗".into());
        };
        let v = label.trim().to_string();
        if v.is_empty() {
            it.label = String::new();
        } else {
            it.label = v;
        }
        st.save_cfg()?;
    }
    Ok(after_link_change(&app))
}

/// 「改名…」：弹一个自己的小输入框（panel.py::_rename_dialog 的等价物）。
/// 不用系统 prompt / inputbox：WebView2 里那个既不统一也容易被拦。
#[tauri::command]
fn link_rename_dialog(app: tauri::AppHandle, key: String, label: String) -> Result<(), String> {
    if let Some(w) = app.get_webview_window("rename") {
        let _ = w.close();
    }
    let url = format!(
        "rename.html?key={}&label={}",
        urlencoding::encode(&key),
        urlencoding::encode(&label)
    );
    let (wx, wy) = match app.primary_monitor() {
        Ok(Some(m)) => {
            let sf = if m.scale_factor() > 0.2 { m.scale_factor() } else { 1.0 };
            let p = m.position();
            let s = m.size();
            (
                p.x as f64 / sf + (s.width as f64 / sf - 360.0) / 2.0,
                p.y as f64 / sf + (s.height as f64 / sf - 132.0) / 2.0,
            )
        }
        _ => (200.0, 200.0),
    };
    let h = app.clone();
    open_window_later(&app, move || {
        let r = WebviewWindowBuilder::new(&h, "rename", WebviewUrl::App(url.into()))
            .title("改个名字")
            .decorations(false)
            .transparent(true)
            .shadow(false)
            .resizable(false)
            .always_on_top(true)
            .skip_taskbar(true)
            .inner_size(360.0, 132.0)
            .position(wx, wy)
            .build();
        if let Err(e) = r {
            log_line("rename", &format!("build failed: {e}"));
        }
    });
    Ok(())
}

/// 清除目标：留着这颗空壳，等重新挑一个（和 Python 版「清除目标」一样）。
#[tauri::command]
fn link_clear_target(app: tauri::AppHandle, key: String) -> Result<serde_json::Value, String> {
    {
        let st = app.state::<AppState>();
        let mut cfg = st.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        let Some(it) = cfg.taskbar.items.iter_mut().find(|i| i.key == key) else {
            return Err("没有这一颗".into());
        };
        it.path = None;
        it.extra.remove("icon");
        it.label = String::new();
        st.save_cfg()?;
        link::clear_cache();
    }
    Ok(after_link_change(&app))
}

/// 装/卸服务要管理员：用 runas 重新拉起自己跑 `--service-install/--service-uninstall`。
#[tauri::command]
fn elevate_service(action: String) -> Result<(), String> {
    elevate_action(&action)
}

/// 设置页「呼出快捷键 设置…」：存新热键并把旧的注销、新的注册上，立刻生效。
#[tauri::command]
fn set_hotkey(app: tauri::AppHandle, state: tauri::State<'_, AppState>, hotkey: String) -> Result<String, String> {
    let spec = hotkey.trim().to_string();
    if !spec.is_empty() && hotkey::parse(&spec).is_none() {
        return Err("写法不认识，照 Alt+Shift+Q 这样写".into());
    }
    {
        let mut cfg = state.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        cfg.hotkey = spec.clone();
    }
    state.save_cfg()?;
    hotkey::stop();
    std::thread::sleep(std::time::Duration::from_millis(150));
    if spec.is_empty() {
        return Ok("已清空（不再占用热键）".into());
    }
    let h = app.clone();
    hotkey::spawn(&spec, move || cycle_panel_visible(&h)).map(|_| format!("{spec} · 可用"))
}

/// 设置页「格子数量」：改了行列立刻重排面板。
#[tauri::command]
fn set_grid(app: tauri::AppHandle, state: tauri::State<'_, AppState>, cols: u32, rows: u32) -> Result<(), String> {
    {
        let mut cfg = state.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        cfg.grid.cols = cols.clamp(1, 10);
        cfg.grid.rows = rows.clamp(1, 10);
    }
    state.save_cfg()?;
    let _ = app.emit("reload", ());
    Ok(())
}

/// 设置页「打开配置目录」。
#[tauri::command]
fn open_config_dir() -> Result<(), String> {
    use windows::core::HSTRING;
    use windows::Win32::UI::Shell::ShellExecuteW;
    use windows::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;
    let dir = config::app_dir();
    let ret = unsafe {
        ShellExecuteW(
            None,
            &HSTRING::from("open"),
            &HSTRING::from(dir.to_string_lossy().to_string()),
            None,
            None,
            SW_SHOWNORMAL,
        )
    };
    if (ret.0 as isize) > 32 {
        Ok(())
    } else {
        Err(format!("打不开：{}", dir.display()))
    }
}

/// 设置页「移到屏幕右下角」。
#[tauri::command]
fn snap_bottom_right(app: tauri::AppHandle) -> Result<(), String> {
    use windows::Win32::Foundation::RECT;
    use windows::Win32::UI::WindowsAndMessaging::{
        SystemParametersInfoW, SPI_GETWORKAREA, SYSTEM_PARAMETERS_INFO_UPDATE_FLAGS,
    };
    let Some(w) = app.get_webview_window(WIN) else {
        return Err("面板没开".into());
    };
    let mut rc = RECT::default();
    unsafe {
        let _ = SystemParametersInfoW(
            SPI_GETWORKAREA,
            0,
            Some(&mut rc as *mut _ as *mut std::ffi::c_void),
            SYSTEM_PARAMETERS_INFO_UPDATE_FLAGS(0),
        );
    }
    let size = w.outer_size().map_err(|e| e.to_string())?;
    let x = (rc.right - size.width as i32 - 12).max(0);
    let y = (rc.bottom - size.height as i32 - 12).max(0);
    w.set_position(tauri::PhysicalPosition::new(x, y))
        .map_err(|e| e.to_string())?;
    Ok(())
}

/// 设置页「重新读取配置」：从磁盘重读，面板重画。
#[tauri::command]
fn reload_config(app: tauri::AppHandle, state: tauri::State<'_, AppState>) -> Result<(), String> {
    let cfg = config::load();
    state.replace_cfg(cfg)?;
    let _ = app.emit("reload", ());
    sync_pinbar(&app);
    Ok(())
}

/// 设置页「重新登录米家」：丢掉当前客户端重新登一次，并把状态拉一遍。
#[tauri::command]
async fn relogin(app: tauri::AppHandle, state: tauri::State<'_, AppState>) -> Result<String, String> {
    state.drop_client().await;
    match state.refresh_values().await {
        Ok(map) => {
            emit_values(&app);
            Ok(format!("已重新登录，读到 {} 路状态", map.len()))
        }
        Err(e) => Err(e),
    }
}

/// 设置页「显示隐藏的按钮（N）」：把所有隐藏的通道恢复显示。
#[tauri::command]
fn show_hidden_tiles(app: tauri::AppHandle, state: tauri::State<'_, AppState>) -> Result<u32, String> {
    let mut count = 0u32;
    {
        let mut cfg = state.cfg.lock().map_err(|_| "配置被占用".to_string())?;
        for t in cfg.tiles.iter_mut() {
            if t.hidden == Some(true) {
                t.hidden = Some(false);
                count += 1;
            }
        }
    }
    state.save_cfg()?;
    let _ = app.emit("reload", ());
    Ok(count)
}

fn report_cli(text: &str, ok: bool) -> ! {    if cfg!(debug_assertions) {
        println!("{text}");
    } else {
        show_message(text);
    }
    std::process::exit(if ok { 0 } else { 1 });
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let want_settings = args.iter().any(|a| a == "--settings");

    // 调试用：把某个目标的图标导出成 PNG，看取到的是不是对的（--dump-icon <目标> <out.png>）
    if let Some(i) = args.iter().position(|a| a == "--dump-icon") {
        let target = args.get(i + 1).cloned().unwrap_or_default();
        let out = args.get(i + 2).cloned().unwrap_or_else(|| "icon.png".into());
        match link::icon_data_url(&target, None) {
            Some(url) => {
                let b64 = url.split(',').nth(1).unwrap_or("");
                match base64::Engine::decode(&base64::engine::general_purpose::STANDARD, b64) {
                    Ok(bytes) => {
                        let _ = std::fs::write(&out, &bytes);
                        println!("ok {} bytes -> {out}", bytes.len());
                    }
                    Err(e) => println!("decode fail: {e}"),
                }
            }
            None => println!("no icon for {target}"),
        }
        std::process::exit(0);
    }

    // 服务与自启这几条要在单实例互斥之前处理：服务进程和 GUI 同名，不能互相挡
    if args.iter().any(|a| a == "--service-run") {
        std::process::exit(service::run_service());
    }
    if args.iter().any(|a| a == "--service-install") {
        match service::install() {
            Ok(m) => {
                service::log(&format!("安装服务：{m}"));
                report_cli(&m, true)
            }
            Err(e) => {
                service::log(&format!("安装服务失败：{e}"));
                report_cli(&e, false)
            }
        }
    }
    if args.iter().any(|a| a == "--service-uninstall") {
        match service::uninstall() {
            Ok(m) => {
                service::log(&format!("卸载服务：{m}"));
                report_cli(&m, true)
            }
            Err(e) => report_cli(&e, false),
        }
    }
    if args.iter().any(|a| a == "--service-status") {
        let text = format!(
            "{}：{}",
            service::SERVICE_NAME,
            service::state_text()
        );
        report_cli(&text, true);
    }
    if args.iter().any(|a| a == "--autostart-on") {
        match service::set_autostart(true) {
            Ok(()) => report_cli(&format!("已开启开机自启：{}", service::autostart_command()), true),
            Err(e) => report_cli(&e, false),
        }
    }
    if args.iter().any(|a| a == "--autostart-off") {
        match service::set_autostart(false) {
            Ok(()) => report_cli("已关闭开机自启", true),
            Err(e) => report_cli(&e, false),
        }
    }

    if !single_instance() {
        // 已经有实例在跑：把它的面板叫到前面来就行，不再开第二份
        unsafe {
            use windows::core::HSTRING;
            use windows::Win32::UI::WindowsAndMessaging::{
                FindWindowW, SetForegroundWindow, ShowWindow, SW_SHOWNORMAL,
            };
            if let Ok(h) = FindWindowW(None, &HSTRING::from("显示器电源")) {
                let _ = ShowWindow(h, SW_SHOWNORMAL);
                let _ = SetForegroundWindow(h);
            }
        }
        return;
    }

    // 面板起来了：清掉上次「主动退出」的记号；开了自启就把注册表路径刷成当前 exe
    service::clear_pause();
    if service::autostart_enabled() {
        let _ = service::set_autostart(true);
    }

    if args.iter().any(|a| a == "--version") {
        let text = format!("显示器电源面板 v{}", env!("CARGO_PKG_VERSION"));
        if cfg!(debug_assertions) {
            println!("{text}");
        } else {
            show_message(&text);
        }
        return;
    }

    if args.iter().any(|a| a == "--list") || args.iter().any(|a| a == "--probe") {
        let probe = args.iter().any(|a| a == "--probe");
        let rt = tokio::runtime::Builder::new_current_thread().enable_all().build();
        if let Ok(rt) = rt {
            rt.block_on(async move {
                let st = AppState::load();
                let cfg = st.cfg_snapshot();
                if probe {
                    match st.probe(20).await {
                        Ok(list) => println!("这台设备有这些开关路：{list:?}"),
                        Err(e) => println!("识别失败：{e}"),
                    }
                } else {
                    let siids: Vec<i64> = cfg.tiles.iter().map(|t| t.siid).collect();
                    match st.refresh_values().await {
                        Ok(map) => {
                            for s in siids {
                                let v = map.get(&s).copied().unwrap_or(false);
                                let name = cfg
                                    .tiles
                                    .iter()
                                    .find(|t| t.siid == s)
                                    .map(|t| t.name.clone())
                                    .unwrap_or_default();
                                println!("siid {s:>2}  {:>6}  {}", if v { "通" } else { "断" }, name);
                            }
                        }
                        Err(e) => println!("读取失败：{e}"),
                    }
                }
            });
        }
        return;
    }

    tauri::Builder::default()
        .manage(AppState::load())        .invoke_handler(tauri::generate_handler![
            bootstrap, toggle, refresh, fit_window, save_layout, set_theme, set_flag,
            probe_channels, devices, hide_panel, quit_app, update_tile, add_tile, remove_tile, flash,
            theme_swatches, log_client, config_json, save_config, open_settings,
            pinbar_data, pin_click, test_rows, set_listed, save_remarks, fit_test, open_test_dialog,
            set_scale, runtime_flags, set_autostart_flag, service_action, elevate_service,
            set_hotkey, set_grid, open_config_dir, snap_bottom_right, reload_config, relogin,
            show_hidden_tiles, set_look, change_siid, font_families,
            link_choose, link_add, link_drop, link_set_path, link_set_icon, link_pick_icon,
            link_remove, link_open, link_icon, link_rename, link_rename_dialog, link_clear_target
        ])
        .setup(move |app| {
            let handle = app.handle().clone();
            let st = app.state::<AppState>();
            let cfg = st.cfg_snapshot();

            // --self-test-ui 是给开发期用的：面板前端会自己把菜单/对话框弹一遍写进日志，
            // 不用鼠标去点（用户正在用电脑，不能抢焦点）。
            let probe = if std::env::args().any(|a| a == "--self-test-ui") {
                "?selftest=1"
            } else {
                ""
            };
            let mut win = WebviewWindowBuilder::new(app, WIN, WebviewUrl::App(format!("index.html{probe}").into()))
                .title(&cfg.title)
                .decorations(false)
                .transparent(true)
                // 不开系统阴影：Windows 上 shadow(true) 会给无边框窗加一圈 WS_THICKFRAME，
                // 外框比内容大 11×6 物理像素 —— 面板整体偏右下、边上 11px 还会吃掉点击。
                // 卡片自己的阴影是 CSS 画的，不依赖系统那圈。
                .shadow(false)
                .skip_taskbar(true)
                .resizable(false)
                .always_on_top(cfg.always_on_top)
                .no_redirection_bitmap(true)
                .inner_size(320.0, 260.0)
                .on_page_load(|webview, payload| {
                    use std::io::Write;
                    let p = config::app_dir().join("debug.log");
                    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(p) {
                        let _ = writeln!(f, "[page] {:?} {}", payload.event(), payload.url());
                    }
                });

            if let Some((x, y)) = cfg.pos {
                win = win.position(x as f64, y as f64);
            }
            let window = win.build()?;

            if let Some((x, y)) = cfg.pos {
                let _ = x;
                let _ = y;
            } else if let Some(monitor) = window.current_monitor().ok().flatten() {
                // 第一次打开：落在主屏右下角（留一点边）
                let size = monitor.size();
                let scale = monitor.scale_factor();
                let wsize = window.outer_size().unwrap_or(tauri::PhysicalSize::new(320, 140));
                let px = size.width as f64 / scale - (wsize.width as f64 / scale) - 24.0;
                let py = size.height as f64 / scale - (wsize.height as f64 / scale) - 80.0;
                let _ = window.set_position(tauri::LogicalPosition::new(px.max(0.0), py.max(0.0)));
            }

            // 原版语义（panel.py:2803 `if not panel_hidden: show()`）：
            // panel_hidden=false 就启动即把面板显示出来；true 就启动先收着，等热键/托盘叫出来。
            // WebView2 初始化那一两拍里窗口还没真正可见，必须延后一拍再 show，否则显示不出。
            {
                let show_handle = handle.clone();
                let hidden = cfg.panel_hidden;
                tauri::async_runtime::spawn(async move {
                    tokio::time::sleep(std::time::Duration::from_millis(900)).await;
                    if let Some(w) = show_handle.get_webview_window(WIN) {
                        if hidden {
                            let _ = w.hide();
                        } else if !w.is_visible().unwrap_or(false) {
                            let _ = w.show();
                        }
                    }
                });
            }

            let moved_handle = handle.clone();
            window.on_window_event(move |event| {
                if let tauri::WindowEvent::Moved(pos) = event {
                    let st = moved_handle.state::<AppState>();
                    let scale = moved_handle
                        .get_webview_window(WIN)
                        .and_then(|w| w.scale_factor().ok())
                        .unwrap_or(1.0);
                    if let Ok(mut cfg) = st.cfg.lock() {
                        cfg.pos = Some(((pos.x as f64 / scale).round() as i32, (pos.y as f64 / scale).round() as i32));
                    }
                    let _ = st.save_cfg();
                }
            });

            let tray_handle = handle.clone();
            if let Err(e) = build_tray(&tray_handle) {
                eprintln!("托盘没建起来：{e}");
            }

            // 热键：按一下显示/隐藏面板
            {
                let hk_handle = handle.clone();
                let spec = cfg.hotkey.clone();
                let res = hotkey::spawn(&spec, move || {
                    cycle_panel_visible(&hk_handle);
                });
                {
                    use std::io::Write;
                    let p = config::app_dir().join("debug.log");
                    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(p) {
                        let _ = writeln!(f, "[hotkey] {spec} -> {res:?}");
                    }
                }
            }

            start_poller(handle.clone());

            // 任务栏小按钮：独立无边框窗，只占任务栏那一条
            {
                let pin_probe = if args.iter().any(|a| a == "--self-test-pinbar") {
                    "?selftest=rc"
                } else {
                    ""
                };
                let pin = WebviewWindowBuilder::new(
                    app,
                    PINBAR,
                    WebviewUrl::App(format!("pinbar.html{pin_probe}").into()),
                )
                    .title("MiStripPanel 任务栏")
                    .decorations(false)
                    .transparent(true)
                    .shadow(false)
                    .skip_taskbar(true)
                    .resizable(false)
                    .always_on_top(true)
                    .no_redirection_bitmap(true)
                    .inner_size(12.0, 12.0)
                    .position(0.0, 0.0)
                    .build();
                match pin {
                    Ok(w) => {
                        let _ = w.hide();
                        sync_pinbar(&handle);
                        start_pin_sync(handle.clone());
                    }
                    Err(e) => {
                        use std::io::Write;
                        let p = config::app_dir().join("debug.log");
                        if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(p) {
                            let _ = writeln!(f, "[pinbar] build failed: {e}");
                        }
                    }
                }
            }

            if want_settings {
                let tab = args
                    .iter()
                    .find_map(|a| a.strip_prefix("--settings-tab="))
                    .unwrap_or("common")
                    .to_string();
                let sh = handle.clone();
                tauri::async_runtime::spawn(async move {
                    tokio::time::sleep(std::time::Duration::from_millis(500)).await;
                    // 别把错误吞掉：设置窗起不来时原来是一行 `let _ =`，用户只看到「点了没反应」，
                    // 日志里什么也没有，排查全靠猜。这里失败必须落一行。
                    if let Err(e) = open_settings_win(&sh, &tab) {
                        use std::io::Write;
                        let p = config::app_dir().join("debug.log");
                        if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(p) {
                            let _ = writeln!(f, "[settings] build failed: {e}");
                        }
                    }
                });
            }

            // 自检用：把「按钮测试与备注」小窗也开出来
            if args.iter().any(|a| a == "--test-dialog") {
                let th = handle.clone();
                tauri::async_runtime::spawn(async move {
                    tokio::time::sleep(std::time::Duration::from_millis(5200)).await;
                    let _ = open_test_win(&th);
                });
            }

            // 先把值拉一遍，别等第一个轮询周期
            let boot_handle = handle.clone();
            tauri::async_runtime::spawn(async move {
                let st = boot_handle.state::<AppState>();
                let _ = st.refresh_values().await;
                emit_values(&boot_handle);
            });

            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("启动失败");
}

fn show_message(text: &str) {
    use windows::core::HSTRING;
    use windows::Win32::UI::WindowsAndMessaging::{MessageBoxW, MB_ICONINFORMATION, MB_OK};
    unsafe {
        MessageBoxW(None, &HSTRING::from(text), &HSTRING::from("显示器电源面板"), MB_OK | MB_ICONINFORMATION);
    }
}



