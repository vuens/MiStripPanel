//! 14 套配色，按 Python 版 `_light_theme` / `_dark_theme` 的同一套公式算出来，
//! 输出成前端直接能用的 JSON（颜色一律 [r,g,b] 或 [r,g,b,a]）。

use serde_json::{json, Value};

type Rgb = (f64, f64, f64);

/// 两色插值，t=0 取 c1，t=1 取 c2（与 Python 的 _mix 一致）。
fn mix(c1: Rgb, c2: Rgb, t: f64) -> Rgb {
    (
        (c1.0 + (c2.0 - c1.0) * t).round(),
        (c1.1 + (c2.1 - c1.1) * t).round(),
        (c1.2 + (c2.2 - c1.2) * t).round(),
    )
}

fn hex(c: Rgb) -> String {
    format!("#{:02X}{:02X}{:02X}", c.0 as i32, c.1 as i32, c.2 as i32)
}

fn rgb(c: Rgb) -> Value {
    json!([c.0 as i32, c.1 as i32, c.2 as i32])
}

fn rgba(c: Rgb, a: i32) -> Value {
    json!([c.0 as i32, c.1 as i32, c.2 as i32, a])
}

fn stops(list: [Rgb; 3]) -> Value {
    json!([rgb(list[0]), rgb(list[1]), rgb(list[2])])
}

/// 亮色系：磨砂白卡片 + 高饱和彩色开关 + 柔和光晕。
fn light_theme(on: Rgb, radius: f64) -> Value {
    let white: Rgb = (255.0, 255.0, 255.0);
    let black: Rgb = (0.0, 0.0, 0.0);
    json!({
        "card_stops": stops([
            white,
            mix((250.0, 252.0, 255.0), on, 0.06),
            mix((238.0, 243.0, 251.0), on, 0.12),
        ]),
        "card_border": rgb(white),
        "card_border_alpha": 210,
        "card_radius": 20,
        "title": "#2F3A4D",
        "dot_idle": "#B9C4D4",
        "hint": "#8A96A8",
        "menu_bg": "#FFFFFF",
        "menu_fg": "#3A4453",
        "menu_border": "#E3EAF4",
        "menu_accent": hex(mix(on, black, 0.12)),
        "shadow": rgba(mix((64.0, 96.0, 150.0), on, 0.18), 70),
        "off_stops": stops([(249.0, 251.0, 254.0), (236.0, 241.0, 248.0), (219.0, 228.0, 240.0)]),
        "off_text": "#77849A",
        "off_light": rgba(white, 235),
        "off_dark": rgba((166.0, 180.0, 200.0), 120),
        "on_stops": stops([
            mix(on, white, 0.32),
            on,
            mix(on, black, 0.16),
        ]),
        "on_text": "#FFFFFF",
        "on_light": rgba(white, 150),
        "on_dark": rgba(mix(on, black, 0.55), 130),
        "glow": rgba(on, 70),
        "radius_factor": radius,
    })
}

/// 暗色系：深色面板 + 发光彩色开关。
fn dark_theme(on: Rgb, card: Rgb, off: Rgb, radius: f64) -> Value {
    let white: Rgb = (255.0, 255.0, 255.0);
    let black: Rgb = (0.0, 0.0, 0.0);
    json!({
        "card_stops": stops([
            mix(card, white, 0.08),
            card,
            mix(card, black, 0.22),
        ]),
        "card_border": rgb(white),
        "card_border_alpha": 26,
        "card_radius": 18,
        "title": "#E9EEF9",
        "dot_idle": "#5B6580",
        "hint": "#8B95AE",
        "menu_bg": hex(mix(card, black, 0.15)),
        "menu_fg": "#E4E9F5",
        "menu_border": hex(mix(card, white, 0.16)),
        "menu_accent": hex(mix(on, black, 0.10)),
        "shadow": [0, 0, 0, 160],
        "off_stops": stops([
            mix(off, white, 0.10),
            off,
            mix(off, black, 0.28),
        ]),
        "off_text": "#A7B1C8",
        "off_light": rgba(white, 52),
        "off_dark": [0, 0, 0, 160],
        "on_stops": stops([
            mix(on, white, 0.26),
            on,
            mix(on, black, 0.30),
        ]),
        "on_text": "#FFFFFF",
        "on_light": rgba(white, 120),
        "on_dark": rgba(mix(on, black, 0.60), 150),
        "glow": rgba(on, 85),
        "radius_factor": radius,
    })
}

/// 纯暗黑（noir）：近黑面板 + 纯白开关，开态白底黑字。
fn noir_theme() -> Value {
    let on: Rgb = (238.0, 238.0, 246.0);
    let card: Rgb = (9.0, 9.0, 11.0);
    let off: Rgb = (32.0, 32.0, 37.0);
    let white: Rgb = (255.0, 255.0, 255.0);
    let black: Rgb = (0.0, 0.0, 0.0);
    json!({
        "card_stops": stops([mix(card, white, 0.08), card, mix(card, black, 0.22)]),
        "card_border": rgb(white),
        "card_border_alpha": 26,
        "card_radius": 18,
        "title": "#E9EEF9",
        "dot_idle": "#5B6580",
        "hint": "#8B95AE",
        "menu_bg": hex(mix(card, black, 0.15)),
        "menu_fg": "#E4E9F5",
        "menu_border": hex(mix(card, white, 0.16)),
        "menu_accent": "#3A3A44",
        "shadow": [0, 0, 0, 160],
        "off_stops": stops([mix(off, white, 0.10), off, mix(off, black, 0.28)]),
        "off_text": "#A7B1C8",
        "off_light": rgba(white, 52),
        "off_dark": [0, 0, 0, 160],
        "on_stops": stops([mix(on, white, 0.26), on, mix(on, black, 0.30)]),
        "on_text": "#0C0C10",
        "on_light": rgba(white, 200),
        "on_dark": rgba(mix(on, black, 0.60), 150),
        "glow": rgba((228.0, 228.0, 240.0), 85),
        "radius_factor": 0.20,
    })
}

/// 手写的四套（数值直接抄 Python 版）。
fn ink_theme() -> Value {
    json!({
        "card_stops": [[17,17,19],[10,10,12],[4,4,5]],
        "card_border": [255,255,255],
        "card_border_alpha": 16,
        "card_radius": 18,
        "title": "#EDEDEF",
        "dot_idle": "#4A4A52",
        "hint": "#7A7A82",
        "menu_bg": "#0B0B0D",
        "menu_fg": "#E8E8EC",
        "menu_border": "#26262B",
        "menu_accent": "#4E4E58",
        "shadow": [0,0,0,225],
        "off_stops": [[30,30,33],[20,20,23],[12,12,14]],
        "off_text": "#6E6E76",
        "off_light": [255,255,255,24],
        "off_dark": [0,0,0,205],
        "on_stops": [[96,96,104],[64,64,72],[43,43,49]],
        "on_text": "#F7F7F9",
        "on_light": [255,255,255,155],
        "on_dark": [0,0,0,190],
        "glow": [255,255,255,26],
        "radius_factor": 0.22,
    })
}

fn paper_theme() -> Value {
    json!({
        "card_stops": [[255,255,255],[252,252,254],[246,246,249]],
        "card_border": [206,206,214],
        "card_border_alpha": 90,
        "card_radius": 20,
        "title": "#1F1F24",
        "dot_idle": "#C6C6CE",
        "hint": "#9A9AA2",
        "menu_bg": "#FFFFFF",
        "menu_fg": "#2A2A30",
        "menu_border": "#E4E4EA",
        "menu_accent": "#52525B",
        "shadow": [0,0,0,45],
        "off_stops": [[248,248,250],[240,240,244],[230,230,235]],
        "off_text": "#A6A6AE",
        "off_light": [255,255,255,235],
        "off_dark": [196,196,205,110],
        "on_stops": [[255,255,255],[252,252,254],[243,243,247]],
        "on_text": "#25252B",
        "on_light": [255,255,255,255],
        "on_dark": [150,150,162,165],
        "glow": [0,0,0,22],
        "radius_factor": 0.26,
    })
}

fn platinum_theme() -> Value {
    json!({
        "card_stops": [[255,255,255],[252,250,245],[240,236,226]],
        "card_border": [255,255,255],
        "card_border_alpha": 220,
        "card_radius": 20,
        "title": "#3E3728",
        "dot_idle": "#C8C1B0",
        "hint": "#8C8577",
        "menu_bg": "#FFFDF8",
        "menu_fg": "#403A2E",
        "menu_border": "#E9E3D5",
        "menu_accent": "#A8842F",
        "shadow": [150,130,90,70],
        "off_stops": [[250,249,245],[238,236,229],[223,220,210]],
        "off_text": "#847E6D",
        "off_light": [255,255,255,240],
        "off_dark": [168,160,140,120],
        "on_stops": [[251,231,182],[219,180,94],[167,127,43]],
        "on_text": "#43310A",
        "on_light": [255,252,238,175],
        "on_dark": [106,76,16,135],
        "glow": [223,184,100,80],
        "radius_factor": 0.24,
    })
}

fn steel_theme() -> Value {
    json!({
        "card_stops": [[47,50,55],[30,33,37],[19,21,24]],
        "card_border": [198,208,222],
        "card_border_alpha": 36,
        "card_radius": 12,
        "title": "#D9DFE9",
        "dot_idle": "#5B6270",
        "hint": "#8B93A1",
        "menu_bg": "#23262C",
        "menu_fg": "#DFE3E9",
        "menu_border": "#3A3F49",
        "menu_accent": "#2F7CF6",
        "shadow": [0,0,0,150],
        "off_stops": [[68,72,78],[46,49,54],[24,26,29]],
        "off_text": "#8E96A2",
        "off_light": [255,255,255,46],
        "off_dark": [0,0,0,178],
        "on_stops": [[140,162,190],[84,108,138],[26,40,56]],
        "on_text": "#F2F6FB",
        "on_light": [226,240,255,130],
        "on_dark": [4,12,22,175],
        "glow": null,
        "radius_factor": 0.13,
    })
}

/// 顺序与名字，给设置页的下拉用。
pub const THEME_ORDER: [(&str, &str); 14] = [
    ("fresh", "薄荷青绿"),
    ("sky", "晴空蓝"),
    ("grape", "葡萄紫"),
    ("peach", "蜜桃橙"),
    ("rose", "樱花粉"),
    ("ocean", "深海青"),
    ("mint", "青柠绿"),
    ("ink", "纯黑（墨黑）"),
    ("paper", "纯白（素白）"),
    ("midnight", "深空蓝紫"),
    ("midnight_teal", "暗夜青"),
    ("noir", "纯暗黑"),
    ("platinum", "纯白金"),
    ("steel", "深色金属（拟物）"),
];

pub fn palette(name: &str) -> Value {
    match name.to_lowercase().as_str() {
        "sky" => light_theme((72.0, 152.0, 255.0), 0.26),
        "grape" => light_theme((146.0, 110.0, 250.0), 0.26),
        "peach" => light_theme((255.0, 132.0, 92.0), 0.26),
        "rose" => light_theme((234.0, 92.0, 152.0), 0.26),
        "ocean" => light_theme((0.0, 176.0, 196.0), 0.26),
        "mint" => light_theme((96.0, 190.0, 120.0), 0.26),
        "ink" => ink_theme(),
        "paper" => paper_theme(),
        "midnight" => dark_theme((124.0, 140.0, 255.0), (30.0, 34.0, 50.0), (56.0, 62.0, 82.0), 0.22),
        "midnight_teal" => dark_theme((52.0, 206.0, 190.0), (26.0, 38.0, 44.0), (50.0, 62.0, 68.0), 0.22),
        "noir" => noir_theme(),
        "platinum" => platinum_theme(),
        "steel" => steel_theme(),
        _ => light_theme((58.0, 200.0, 180.0), 0.26), // fresh
    }
}

pub fn is_known(name: &str) -> bool {
    THEME_ORDER.iter().any(|(k, _)| *k == name.to_lowercase())
}
