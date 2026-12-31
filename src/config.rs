//! config.json 读写：与 Python 版完全同一份格式，保留未知字段。
//!
//! 规矩（沿用 Python 版踩过的坑）：
//! * 先写 .tmp 再原子替换，替换前把旧文件留成 .bak；
//! * 解析失败退回 .bak；
//! * 老配置里 tiles 没有 note 的，把 name 抄进 note（按钮名默认=备注）。

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use std::fs;
use std::path::PathBuf;

pub const CONFIG_NAME: &str = "config.json";
pub const CACHE_NAME: &str = "cloud_cache.json";

/// 程序目录：打包后是 exe 所在目录；开发期可用 MISTRIP_HOME 指到别处，避免动线上配置。
pub fn app_dir() -> PathBuf {
    if let Ok(p) = std::env::var("MISTRIP_HOME") {
        let t = p.trim();
        if !t.is_empty() {
            return PathBuf::from(t);
        }
    }
    std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.to_path_buf()))
        .unwrap_or_else(|| PathBuf::from("."))
}

pub fn config_path() -> PathBuf {
    app_dir().join(CONFIG_NAME)
}

pub fn cache_path() -> PathBuf {
    app_dir().join(CACHE_NAME)
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Grid {
    #[serde(default = "d_cols")]
    pub cols: u32,
    #[serde(default = "d_rows")]
    pub rows: u32,
    #[serde(default = "d_cell_w")]
    pub cell_width: u32,
    #[serde(default = "d_cell_h")]
    pub cell_height: u32,
    #[serde(default = "d_gap")]
    pub gap: u32,
}

fn d_cols() -> u32 { 3 }
fn d_rows() -> u32 { 2 }
fn d_cell_w() -> u32 { 76 }
fn d_cell_h() -> u32 { 46 }
fn d_gap() -> u32 { 5 }

impl Default for Grid {
    fn default() -> Self {
        Self { cols: d_cols(), rows: d_rows(), cell_width: d_cell_w(), cell_height: d_cell_h(), gap: d_gap() }
    }
}

/// 面板上的一颗。字段名与 Python 版一致，改一个都会让老配置读不出来。
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Tile {
    pub siid: i64,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub note: String,
    #[serde(default)]
    pub x: f64,
    #[serde(default)]
    pub y: f64,
    #[serde(default = "d_shape")]
    pub shape: String,
    #[serde(default)]
    pub custom_ratio: Option<String>,
    #[serde(default = "d_scale")]
    pub scale: f64,
    #[serde(default)]
    pub text_dir: Option<String>,
    #[serde(default)]
    pub font_size: Option<f64>,
    #[serde(default)]
    pub font_color: Option<String>,
    #[serde(default)]
    pub hidden: Option<bool>,
    #[serde(flatten)]
    pub extra: Map<String, Value>,
}

fn d_shape() -> String { "square".into() }
fn d_scale() -> f64 { 1.0 }

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TaskbarItem {
    pub key: String,
    #[serde(default = "d_true")]
    pub show: bool,
    #[serde(default = "d_scale")]
    pub size: f64,
    #[serde(default = "d_shape")]
    pub shape: String,
    #[serde(default = "d_row")]
    pub row: u32,
    #[serde(default)]
    pub label: String,
    #[serde(default = "d_span")]
    pub span: String,
    #[serde(default)]
    pub path: Option<String>,
    #[serde(flatten)]
    pub extra: Map<String, Value>,
}

fn d_true() -> bool { true }
fn d_row() -> u32 { 1 }
fn d_span() -> String { "queue".into() }

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Taskbar {
    #[serde(default)]
    pub items: Vec<TaskbarItem>,
    #[serde(default = "d_taskbar_theme")]
    pub theme: String,
    #[serde(default = "d_taskbar_rows")]
    pub rows: u32,
    #[serde(default = "d_font_px")]
    pub font_px: u32,
    #[serde(flatten)]
    pub extra: Map<String, Value>,
}

fn d_taskbar_theme() -> String { "fresh".into() }
fn d_taskbar_rows() -> u32 { 2 }
fn d_font_px() -> u32 { 10 }

impl Default for Taskbar {
    fn default() -> Self {
        Self { items: Vec::new(), theme: d_taskbar_theme(), rows: d_taskbar_rows(), font_px: d_font_px(), extra: Map::new() }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Config {
    #[serde(default = "d_title")]
    pub title: String,
    #[serde(default)]
    pub user_id: String,
    #[serde(default)]
    pub pass_token: String,
    #[serde(default)]
    pub did: String,
    #[serde(default = "d_refresh")]
    pub refresh_interval: u64,
    #[serde(default)]
    pub always_on_top: bool,
    #[serde(default)]
    pub panel_hidden: bool,
    #[serde(default)]
    pub locked: bool,
    #[serde(default)]
    pub grid: Grid,
    #[serde(default)]
    pub tiles: Vec<Tile>,
    #[serde(default = "d_scale")]
    pub scale: f64,
    #[serde(default = "d_shape")]
    pub shape: String,
    #[serde(default = "d_font_size")]
    pub font_size: f64,
    #[serde(default = "d_theme")]
    pub theme: String,
    #[serde(default = "d_true")]
    pub show_header: bool,
    #[serde(default = "d_hotkey")]
    pub hotkey: String,
    #[serde(default = "d_true")]
    pub hover_activate: bool,
    #[serde(default)]
    pub pos: Option<(i32, i32)>,
    #[serde(default = "d_true")]
    pub taskbar_button: bool,
    #[serde(default)]
    pub taskbar: Taskbar,
    #[serde(default = "d_bg_opacity")]
    pub background_opacity: f64,
    #[serde(default = "d_btn_opacity")]
    pub button_opacity: f64,
    #[serde(default)]
    pub link_dir: Option<String>,
    #[serde(flatten)]
    pub extra: Map<String, Value>,
}

fn d_title() -> String { "显示器电源".into() }
fn d_refresh() -> u64 { 5 }
fn d_font_size() -> f64 { 10.0 }
fn d_theme() -> String { "fresh".into() }
fn d_hotkey() -> String { "Ctrl+Alt+F9".into() }
fn d_bg_opacity() -> f64 { 0.95 }
fn d_btn_opacity() -> f64 { 1.0 }

impl Default for Config {
    fn default() -> Self {
        Self {
            title: d_title(),
            user_id: String::new(),
            pass_token: String::new(),
            did: String::new(),
            refresh_interval: d_refresh(),
            always_on_top: true,
            panel_hidden: false,
            locked: false,
            grid: Grid::default(),
            tiles: Vec::new(),
            scale: 1.0,
            shape: d_shape(),
            font_size: d_font_size(),
            theme: d_theme(),
            show_header: true,
            hotkey: d_hotkey(),
            hover_activate: true,
            pos: None,
            taskbar_button: true,
            taskbar: Taskbar::default(),
            background_opacity: d_bg_opacity(),
            button_opacity: d_btn_opacity(),
            link_dir: None,
            extra: Map::new(),
        }
    }
}

/// 老配置迁移：tiles 里没有 note 的，把 name 抄进 note。
/// 返回是否改过（改过就顺手存盘，跟 Python 版行为一致）。
fn migrate(cfg: &mut Config) -> bool {
    let mut changed = false;
    for t in cfg.tiles.iter_mut() {
        if !t.extra.contains_key("note") && t.note.is_empty() {
            t.note = t.name.clone();
            changed = true;
        }
    }
    changed
}

pub fn parse(text: &str) -> Option<Config> {
    serde_json::from_str::<Config>(text).ok()
}

pub fn load() -> Config {
    let p = config_path();
    let mut cfg: Option<Config> = None;
    if p.exists() {
        if let Ok(text) = fs::read_to_string(&p) {
            cfg = parse(&text);
        }
    }
    if cfg.is_none() {
        let bak = app_dir().join(format!("{CONFIG_NAME}.bak"));
        if bak.exists() {
            if let Ok(text) = fs::read_to_string(&bak) {
                cfg = parse(&text);
            }
        }
    }
    let mut cfg = cfg.unwrap_or_default();
    if migrate(&mut cfg) {
        let _ = save(&cfg);
    }
    cfg
}

pub fn save(cfg: &Config) -> std::io::Result<()> {
    let p = config_path();
    let text = serde_json::to_string_pretty(cfg)
        .map_err(|e| std::io::Error::new(std::io::ErrorKind::Other, e))?;
    let tmp = p.with_file_name(format!("{CONFIG_NAME}.tmp"));
    let bak = p.with_file_name(format!("{CONFIG_NAME}.bak"));
    fs::write(&tmp, text)?;
    if p.exists() {
        let _ = fs::copy(&p, &bak);
    }
    fs::rename(&tmp, &p)?;
    Ok(())
}
