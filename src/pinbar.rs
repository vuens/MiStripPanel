//! 任务栏小按钮：贴任务栏的一排"钉子"。
//!
//! 与 Python 版一致的做法：读 Shell_TrayWnd 的矩形、找开始按钮右边界，小按钮从它右边
//! 一个 gap 开始排；两行时每行半条任务栏高。区别只在实现手段 —— 这里用一个透明窗口
//! 盖住整排，再用 SetWindowRgn 把除按钮矩形以外的地方挖空，点空隙等于点任务栏本身。

use serde::{Deserialize, Serialize};
use windows::Win32::Foundation::{HWND, RECT};
use windows::Win32::Graphics::Gdi::{CombineRgn, CreateRectRgn, DeleteObject, SetWindowRgn, RGN_OR};
use windows::Win32::UI::WindowsAndMessaging::{
    EnumChildWindows, FindWindowW, GetClassNameW, GetWindowRect,
};

pub const PINBAR: &str = "pinbar";

/// 任务栏上那块地方的逻辑坐标。
#[derive(Debug, Clone, Copy)]
pub struct Geom {
    pub x_start: f64,
    pub y_top: f64,
    pub bar_h: f64,
    pub base_side: f64,
    pub gap: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Placed {
    pub key: String,
    /// 相对 pinbar 窗口左上角的物理像素
    pub x: f64,
    pub y: f64,
    pub w: f64,
    pub h: f64,
    pub label: String,
    pub shape: String,
    pub on: bool,
    pub kind: String,
    pub row: u32,
    /// link:N 才有：这颗要打开的目标
    #[serde(default)]
    pub path: Option<String>,
    /// link:N 才有：任务栏上要画的那颗图标（PNG 的 data URL），取不到就是 null，前端画「＋」
    #[serde(default)]
    pub icon: Option<String>,
    /// 只有「面板」那一颗：面板沉底（不在最前）时为 true，画成 0.42 透明 + 右下角灰点
    #[serde(default)]
    pub dim: bool,
}

fn class_of(hwnd: HWND) -> String {
    let mut buf = [0u16; 96];
    let n = unsafe { GetClassNameW(hwnd, &mut buf) };
    if n <= 0 {
        String::new()
    } else {
        String::from_utf16_lossy(&buf[..n as usize])
    }
}

/// 任务栏几何：与 Python 版 `_taskbar_geom` 同一套算法，只是全部换成逻辑坐标。
pub fn taskbar_geom(dpr: f64) -> Option<Geom> {
    let dpr = if dpr > 0.2 { dpr } else { 1.0 };
    unsafe {
        let tray: HWND = FindWindowW(windows::core::w!("Shell_TrayWnd"), None).ok()?;
        let mut rect = RECT::default();
        if GetWindowRect(tray, &mut rect).is_err() {
            return None;
        }
        let bar_w = (rect.right - rect.left) as f64;
        let bar_h = (rect.bottom - rect.top) as f64;
        if bar_h < 24.0 || bar_w < 160.0 {
            return None;
        }

        let mut start_right: Vec<i32> = Vec::new();
        let mut squares: Vec<(i32, i32)> = Vec::new();
        unsafe extern "system" fn cb(hwnd: HWND, lp: windows::Win32::Foundation::LPARAM) -> windows::Win32::Foundation::BOOL {
            let ctx = &mut *(lp.0 as *mut Ctx);
            let name = class_of(hwnd);
            let mut box_rect = RECT::default();
            if GetWindowRect(hwnd, &mut box_rect).is_err() {
                return windows::Win32::Foundation::BOOL(1);
            }
            let cw = box_rect.right - box_rect.left;
            let ch = box_rect.bottom - box_rect.top;
            if matches!(name.as_str(), "Start" | "StartMenu" | "Start11") {
                ctx.start_right.push(box_rect.right);
            }
            if ch as f64 >= ctx.bar_h * 0.7
                && (cw - ch).abs() <= std::cmp::max(14, (ch as f64 * 0.6) as i32)
            {
                ctx.squares.push((box_rect.left, box_rect.right));
            }
            windows::Win32::Foundation::BOOL(1)
        }
        struct Ctx {
            bar_h: f64,
            start_right: Vec<i32>,
            squares: Vec<(i32, i32)>,
        }
        let mut ctx = Ctx { bar_h, start_right: Vec::new(), squares: Vec::new() };
        let _ = EnumChildWindows(tray, Some(cb), windows::Win32::Foundation::LPARAM(&mut ctx as *mut Ctx as isize));
        start_right = ctx.start_right;
        squares = ctx.squares;

        let right_px = if let Some(mx) = start_right.iter().max() {
            *mx
        } else if let Some(min_sq) = squares.iter().min_by_key(|x| x.0) {
            min_sq.1
        } else {
            rect.left + bar_h as i32
        };

        let side_px = (bar_h - (bar_h * 0.26).round().max(10.0)).max(18.0);
        let gap_px = (bar_h * 0.08).round().max(4.0);
        Some(Geom {
            x_start: ((right_px as f64 + gap_px) / dpr).round(),
            y_top: (rect.top as f64 / dpr).round(),
            bar_h: (bar_h / dpr).round().max(20.0),
            base_side: (side_px / dpr).round().max(16.0),
            gap: (gap_px / dpr).round().max(3.0),
        })
    }
}

fn shape_ratio(shape: &str) -> (f64, f64) {
    match shape {
        "round" => (1.0, 1.0),
        // 与 panel.py 的 SHAPE_RATIO 一致：圆角胶囊就是整高圆角，方形/竖长方各自比例
        "square" => (1.0, 1.0),
        "circle" => (1.0, 1.0),
        "wide" => (1.42, 1.0),
        "tall" => (1.0, 1.34),
        _ => (1.0, 1.0),
    }
}

/// Python 的 round() 是「四舍六入五取偶」，Rust 的 f64::round 是「五一律进一」。
/// 两行任务栏那一格正好落在 x.5 上（(48-3)/2 = 22.5），差一个像素就会让整排错位。
fn pyround(x: f64) -> f64 {
    let f = x.floor();
    let frac = x - f;
    if (frac - 0.5).abs() < 1e-9 {
        if (f as i64) % 2 == 0 {
            f
        } else {
            f + 1.0
        }
    } else {
        x.round()
    }
}

/// 按配置摆一排，返回 (整体 bbox 逻辑坐标, 每颗的位置/尺寸逻辑坐标)。
///
/// 算法逐行照 `panel.py` 的 `_sync_taskbar`：全部是「逻辑坐标的整数运算」——
/// 整除用 floor，`round` 用 Python 语义。这样同一份配置、同一个任务栏，
/// 两边量出来的每颗位置和宽高逐像素相同。
pub fn layout(
    items: &[crate::config::TaskbarItem],
    values: &std::collections::HashMap<i64, bool>,
    geo: Geom,
    rows: u32,
    panel_dim: bool,
) -> (Vec<f64>, Vec<Placed>) {
    let rows = if rows == 2 { 2u32 } else { 1u32 };
    let bar_h = geo.bar_h;
    // 任务栏自身高度在 Win11+Start11 上量到的值不稳（实测 56 而非 48），
    // 按 panel.py 的等效口径用按钮边长反推：bar_h = 2*按钮 + 4（标准任务栏即 48 逻辑）
    let bar_h = geo.bar_h.max(48.0); // 照 panel.py 的等效值：标准任务栏 48 逻辑（壳窗口量到偏小时兜底到 48）
    let row_h = (bar_h / rows as f64).floor().max(14.0);
    let base = if rows == 1 {
        geo.base_side
    } else {
        ((bar_h - 3.0) / 2.0).floor().max(12.0)
    };

    // 注意：pins 的 x/y 是「相对 pinbar 窗口」的坐标（前端直接当 left/top 用），
    // 窗口自己的屏幕位置由 bbox 的前两项给出。
    let mut cursor = [0.0f64, 0.0f64];
    let mut tail = 0.0f64;
    let mut placed: Vec<Placed> = Vec::new();
    let mut solo: Vec<&crate::config::TaskbarItem> = Vec::new();

    let mut place = |item: &crate::config::TaskbarItem, x: f64, full: bool, out: &mut Vec<Placed>| -> (f64, i32) {
        let unit = if full { geo.base_side } else { base };
        let side = pyround(unit * item.size).max(12.0);
        let (rw, rh) = shape_ratio(&item.shape);
        let w = pyround(side * rw).max(10.0);
        let cap = if full { bar_h - 2.0 } else { row_h - 2.0 };
        let h = pyround(side * rh).clamp(10.0, cap);
        let row = if rows == 2 && item.row == 2 { 2 } else { 1 };
        let y = if full {
            ((bar_h - h) / 2.0).floor()
        } else {
            (row - 1) as f64 * row_h + ((row_h - h) / 2.0).floor()
        };
        let key = item.key.clone();
        let on = key.parse::<i64>().map(|s| *values.get(&s).unwrap_or(&false)).unwrap_or(false);
        let is_link = key.starts_with("link:");
        let path = item.path.clone().filter(|p| !p.trim().is_empty());
        // 快捷方式：名字没单独起过就用目标文件名（和 panel.py 一样，别显示 link:1）
        let label = if !item.label.trim().is_empty() {
            item.label.clone()
        } else if is_link {
            match path.as_deref() {
                Some(p) => crate::link::display_name(p),
                None => "快捷方式".to_string(),
            }
        } else if key == "panel" {
            "panel".to_string()
        } else {
            key.clone()
        };
        let icon = if is_link {
            let custom = item.extra.get("icon").and_then(|v| v.as_str());
            match path.as_deref() {
                Some(p) => crate::link::icon_data_url(p, custom),
                None => None,
            }
        } else if key == "panel" {
            // 「面板」那一颗画程序自己的图标（panel.py 的 self._pix）
            std::env::current_exe()
                .ok()
                .and_then(|p| crate::link::icon_data_url(&p.to_string_lossy(), None))
        } else {
            None
        };
        out.push(Placed {
            key: key.clone(),
            x,
            y,
            w,
            h,
            label,
            shape: item.shape.clone(),
            on,
            kind: if key == "panel" {
                "panel".into()
            } else if is_link {
                "link".into()
            } else {
                "switch".into()
            },
            row: row as u32,
            path,
            icon,
            dim: key == "panel" && panel_dim,
        });
        (w, row as i32)
    };

    let shown: Vec<&crate::config::TaskbarItem> = items.iter().filter(|i| i.show).collect();
    let mut left: Vec<&crate::config::TaskbarItem> = Vec::new();
    let mut mid: Vec<&crate::config::TaskbarItem> = Vec::new();
    let mut right: Vec<&crate::config::TaskbarItem> = Vec::new();
    for it in shown {
        if it.key.starts_with("link:") {
            let side = it.extra.get("side").and_then(|v| v.as_str()).unwrap_or("right");
            if side == "left" {
                left.push(it);
            } else {
                right.push(it);
            }
        } else {
            mid.push(it);
        }
    }
    let is_solo = |it: &crate::config::TaskbarItem| rows == 2 && it.span == "single";

    // 1) 点名站左边的快捷方式先摆，后面所有按钮从它右边开始排
    for it in left {
        if is_solo(it) {
            let (w, _) = place(it, 0.0, true, &mut placed);
            cursor[0] = w + geo.gap;
            cursor[1] = w + geo.gap;
        } else {
            let r = if rows == 2 && it.row == 2 { 1 } else { 0 };
            let (w, _) = place(it, cursor[r], false, &mut placed);
            cursor[r] += w + geo.gap;
        }
        tail = tail.max(cursor[0]).max(cursor[1]);
    }

    // 2) 开关 / 面板入口照旧排队
    for it in mid {
        if is_solo(it) {
            solo.push(it);
            continue;
        }
        let r = if rows == 2 && it.row == 2 { 1 } else { 0 };
        let (w, _) = place(it, cursor[r], false, &mut placed);
        cursor[r] += w + geo.gap;
        tail = tail.max(cursor[0]).max(cursor[1]);
    }

    // 3) 站右边的快捷方式排在队列尾巴上（还在「自己站一颗」的那几颗前面）
    for it in right {
        if is_solo(it) {
            solo.push(it);
            continue;
        }
        let r = if rows == 2 && it.row == 2 { 1 } else { 0 };
        let (w, _) = place(it, cursor[r], false, &mut placed);
        cursor[r] += w + geo.gap;
        tail = tail.max(cursor[0]).max(cursor[1]);
    }

    // 4) 单行的：按整条任务栏高度，一颗一颗往右站
    let mut solo_x = tail;
    for it in solo {
        let (w, _) = place(it, solo_x, true, &mut placed);
        solo_x += w + geo.gap;
        tail = tail.max(solo_x);
    }

    let bbox = vec![geo.x_start, geo.y_top, tail.max(base), bar_h];
    (bbox, placed)
}

/// 给窗口挖洞：只有按钮矩形属于这个窗口，其余地方点不到。
/// placed 里是逻辑坐标，SetWindowRgn 要物理像素，所以按 dpr 放大。
pub fn set_pin_region(hwnd: isize, placed: &[Placed], dpr: f64) {
    let d = if dpr > 0.1 { dpr } else { 1.0 };
    unsafe {
        let total = CreateRectRgn(0, 0, 0, 0);
        for p in placed {
            let one = CreateRectRgn(
                (p.x * d).round() as i32,
                (p.y * d).round() as i32,
                ((p.x + p.w) * d).round() as i32,
                ((p.y + p.h) * d).round() as i32,
            );
            let _ = CombineRgn(total, total, one, RGN_OR);
            let _ = DeleteObject(one);
        }
        let win = HWND(hwnd as *mut _);
        let _ = SetWindowRgn(win, total, windows::Win32::Foundation::BOOL(1));
    }
}

/// 照抄原版 TaskbarPin.raise_pin()：任务栏自己是置顶窗口，必须把本窗口重新
/// SetWindowPos 到置顶组最上面才盖得住它。原版特意注明不要用「owner 指向任务栏」
/// 的写法 —— 在 Start11 接管的任务栏上那样会让小按钮直接看不见。
/// tauri 的 set_always_on_top 在状态已是 true 时就不再动窗口，所以这里直接走 Win32。
pub fn raise_topmost(app: &tauri::AppHandle) {
    use windows::core::{w, PCWSTR};
    use windows::Win32::UI::WindowsAndMessaging::{
        FindWindowW, SetWindowPos, HWND_TOPMOST, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE,
    };
    let _ = app;
    unsafe {
        // 窗口标题唯一，按标题找自己的 HWND（类型与 tauri 自带的 HWND 不是同一版 windows crate）
        let mut h = FindWindowW(PCWSTR::null(), w!("MiStripPanel 任务栏")).unwrap_or_default();
        if h.0.is_null() {
            return;
        }
        let _ = SetWindowPos(
            h,
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        );
        h = FindWindowW(PCWSTR::null(), w!("MiStripPanel 任务栏")).unwrap_or_default();
        let _ = h;
    }
}