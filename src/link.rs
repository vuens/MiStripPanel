//! 任务栏「快捷方式」条目（link:N）：取目标、取系统图标、开对话框挑目标、启动目标。
//!
//! 照 panel.py 的行为：
//! * 图标优先用用户自己指定的图片，否则按目标路径取系统图标；指向 .lnk/.url 时先解出真实
//!   目标再取图标（否则会带上系统那个小箭头）。
//! * 图标要能被前端直接 <img src>，所以统一编成 PNG 的 data URL（32×32，带 alpha）。

use std::collections::HashMap;
use std::sync::{Mutex, OnceLock};

use base64::Engine;
use windows::core::{HSTRING, Interface, PCWSTR, PWSTR};
use windows::Win32::Foundation::{HANDLE, HWND, LPARAM};
use windows::Win32::Graphics::Gdi::{
    CreateCompatibleDC, CreateDIBSection, DeleteDC, DeleteObject, SelectObject, BITMAPINFO,
    BITMAPINFOHEADER, DIB_RGB_COLORS, HGDIOBJ,
};
use windows::Win32::System::Com::{
    CoCreateInstance, CoInitializeEx, CoTaskMemFree, IPersistFile, STGM_READ, CLSCTX_INPROC_SERVER,
    COINIT_APARTMENTTHREADED,
};
use windows::Win32::UI::Controls::Dialogs::{
    GetOpenFileNameW, OPENFILENAMEW, OFN_EXPLORER, OFN_FILEMUSTEXIST, OFN_NOCHANGEDIR,
    OFN_PATHMUSTEXIST,
};
use windows::Win32::UI::Shell::{
    ExtractIconExW, IShellLinkW, SHBrowseForFolderW, SHGetFileInfoW, SHGetPathFromIDListW, ShellLink,
    ShellExecuteW, BROWSEINFOW, BIF_NEWDIALOGSTYLE, BIF_RETURNONLYFSDIRS, SHFILEINFOW, SHGFI_ICON,
    SHGFI_LARGEICON,
};
use windows::Win32::UI::WindowsAndMessaging::{DrawIconEx, SW_SHOWNORMAL, DI_NORMAL};

/* ───────── 名字 ───────── */

/// 任务栏上默认显示的名字：文件/程序取文件名（去掉扩展名），文件夹取目录名。
pub fn display_name(path: &str) -> String {
    let p = path.trim().trim_end_matches(['\\', '/']);
    if p.is_empty() {
        return "快捷方式".into();
    }
    let last = p.rsplit(['\\', '/']).next().unwrap_or(p);
    let stem = last.rsplit_once('.').map(|(a, _)| a).unwrap_or(last);
    if stem.is_empty() {
        last.to_string()
    } else {
        stem.to_string()
    }
}

/* ───────── .lnk / .url 解出真实目标 ───────── */

fn resolve_shortcut(path: &str) -> Option<String> {
    let ext = path.rsplit_once('.').map(|(_, e)| e.to_lowercase()).unwrap_or_default();
    if ext != "lnk" && ext != "url" {
        return None;
    }
    if ext == "url" {
        // .url 是纯文本 INI，找 URL= 那行
        if let Ok(text) = std::fs::read_to_string(path) {
            for line in text.lines() {
                if let Some(rest) = line.trim().strip_prefix("URL=") {
                    let v = rest.trim();
                    if !v.is_empty() {
                        return Some(v.to_string());
                    }
                }
            }
        }
        return None;
    }
    unsafe {
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
        let link: IShellLinkW = match CoCreateInstance(&ShellLink, None, CLSCTX_INPROC_SERVER) {
            Ok(v) => v,
            Err(_) => return None,
        };
        let pf: IPersistFile = match link.cast() {
            Ok(v) => v,
            Err(_) => return None,
        };
        if pf.Load(&HSTRING::from(path), STGM_READ).is_err() {
            return None;
        }
        let mut buf = [0u16; 1024];
        if link.GetPath(&mut buf, std::ptr::null_mut(), 0).is_err() {
            return None;
        }
        let end = buf.iter().position(|c| *c == 0).unwrap_or(0);
        if end == 0 {
            return None;
        }
        Some(String::from_utf16_lossy(&buf[..end]))
    }
}

/* ───────── 取图标 ───────── */

fn cache() -> &'static Mutex<HashMap<String, String>> {
    static C: OnceLock<Mutex<HashMap<String, String>>> = OnceLock::new();
    C.get_or_init(|| Mutex::new(HashMap::new()))
}

/// 取一颗按钮的图标，返回 `data:image/png;base64,…`。取不到就 None（前端画「＋」）。
pub fn icon_data_url(path: &str, custom: Option<&str>) -> Option<String> {
    let key = format!("{}\u{1}{}", path, custom.unwrap_or(""));
    if let Ok(map) = cache().lock() {
        if let Some(v) = map.get(&key) {
            return Some(v.clone());
        }
    }
    let url = build_icon(path, custom);
    if let Some(ref u) = url {
        if let Ok(mut map) = cache().lock() {
            if map.len() > 64 {
                map.clear();
            }
            map.insert(key, u.clone());
        }
    }
    url
}

/// 路径/图标变了（或用户点了「用默认图标」）就把缓存清掉。
pub fn forget(path: &str) {
    if let Ok(mut map) = cache().lock() {
        map.retain(|k, _| !k.starts_with(&format!("{path}\u{1}")));
    }
}

pub fn clear_cache() {
    if let Ok(mut map) = cache().lock() {
        map.clear();
    }
}

fn build_icon(path: &str, custom: Option<&str>) -> Option<String> {
    // Shell 取图标要 COM：Tauri 的 IPC 线程可能还没初始化，没初始化时 SHGetFileInfoW
    // 会拿不到目标图标（回退成"应用程序"图标），这里先补一次（已初始化时返回 S_FALSE，无害）。
    unsafe {
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
    }
    // 1. 用户自己指定了图片就用它
    if let Some(c) = custom {
        let c = c.trim();
        if !c.is_empty() && std::path::Path::new(c).exists() {
            if let Some(png) = image_file_to_png(c) {
                return Some(data_url(&png));
            }
        }
    }
    let target = resolve_shortcut(path).unwrap_or_else(|| path.to_string());
    if target.trim().is_empty() {
        return None;
    }
    // 2. .exe/.dll/.ico 直接从文件资源里取（最准），其它交给 shell
    if let Some(png) = extract_exe_icon_png(&target) {
        return Some(data_url(&png));
    }
    let png = shell_icon_png(&target)?;
    Some(data_url(&png))
}

/// 从可执行文件/图标文件里直接取第一颗大图标（32×32）。
fn extract_exe_icon_png(path: &str) -> Option<Vec<u8>> {
    let ext = path.rsplit_once('.').map(|(_, e)| e.to_lowercase()).unwrap_or_default();
    if !matches!(ext.as_str(), "exe" | "dll" | "ico" | "cpl" | "scr" | "ocx") {
        return None;
    }
    if !std::path::Path::new(path).exists() {
        return None;
    }
    unsafe {
        let mut large = windows::Win32::UI::WindowsAndMessaging::HICON::default();
        let n = ExtractIconExW(
            &HSTRING::from(path),
            0,
            Some(&mut large as *mut _),
            None,
            1,
        );
        if n == 0 || large.is_invalid() {
            return None;
        }
        let png = icon_handle_png(large);
        let _ = windows::Win32::UI::WindowsAndMessaging::DestroyIcon(large);
        png
    }
}

fn data_url(png: &[u8]) -> String {
    let b64 = base64::engine::general_purpose::STANDARD.encode(png);
    format!("data:image/png;base64,{b64}")
}

/// 自定义图标文件（.ico/.png/.bmp/.jpg）→ PNG。
/// 只有 .ico 走系统解码（ExtractIcon 那套不方便，这里直接用 SHGetFileInfo 的"图片文件"图标
/// 会失真，所以 .ico 走手动解析：挑最大的那帧）。
fn image_file_to_png(path: &str) -> Option<Vec<u8>> {
    let bytes = std::fs::read(path).ok()?;
    let ext = path.rsplit_once('.').map(|(_, e)| e.to_lowercase()).unwrap_or_default();
    if ext == "ico" {
        return ico_to_png(&bytes);
    }
    // png 原样用；其它格式退回系统图标（不常见，够用）
    if ext == "png" && bytes.len() > 8 && bytes[1..4] == [b'P', b'N', b'G'] {
        return Some(bytes);
    }
    shell_icon_png(path)
}

/// 从一个 .ico 里挑最大的一帧，转成 PNG。ico 里常见的 32bpp 帧就是 BMP（DIB）格式。
fn ico_to_png(bytes: &[u8]) -> Option<Vec<u8>> {
    if bytes.len() < 6 || bytes[0] != 0 || bytes[1] != 0 || bytes[2] != 1 || bytes[3] != 0 {
        return None;
    }
    let count = u16::from_le_bytes([bytes[4], bytes[5]]) as usize;
    if count == 0 || bytes.len() < 6 + count * 16 {
        return None;
    }
    let mut best: Option<(u32, u32, u32, usize, usize)> = None; // (w*h, w, h, offset, size)
    for i in 0..count {
        let off = 6 + i * 16;
        let w = bytes[off] as u32;
        let h = bytes[off + 1] as u32;
        let size = u32::from_le_bytes([bytes[off + 8], bytes[off + 9], bytes[off + 10], bytes[off + 11]]) as usize;
        let data_off = u32::from_le_bytes([bytes[off + 12], bytes[off + 13], bytes[off + 14], bytes[off + 15]]) as usize;
        let w = if w == 0 { 256 } else { w };
        let h = if h == 0 { 256 } else { h };
        if data_off + size > bytes.len() || size < 40 {
            continue;
        }
        let area = w * h;
        if best.map(|b| area > b.0).unwrap_or(true) {
            best = Some((area, w, h, data_off, size));
        }
    }
    let (_, w, h, off, _) = best?;
    let dib = &bytes[off..];
    if dib.len() < 40 {
        return None;
    }
    let header_size = u32::from_le_bytes([dib[0], dib[1], dib[2], dib[3]]) as usize;
    let bit_count = u16::from_le_bytes([dib[14], dib[15]]);
    if header_size < 40 || bit_count != 32 {
        // 低位深的 ico 交给系统图标兜底
        return None;
    }
    let pix_off = header_size;
    let need = (w * h * 4) as usize;
    if dib.len() < pix_off + need {
        return None;
    }
    let src = &dib[pix_off..pix_off + need];
    let mut rgba = vec![0u8; need];
    // DIB 是 BGRA 且自下而上
    for y in 0..h as usize {
        let sy = h as usize - 1 - y;
        for x in 0..w as usize {
            let s = (sy * w as usize + x) * 4;
            let d = (y * w as usize + x) * 4;
            let b = src[s] as u32;
            let g = src[s + 1] as u32;
            let r = src[s + 2] as u32;
            let a = src[s + 3] as u32;
            if a == 0 {
                // 全透明的像素在 ico 里常留着旧底色，直接清掉
                rgba[d] = 0;
                rgba[d + 1] = 0;
                rgba[d + 2] = 0;
                rgba[d + 3] = 0;
            } else if a < 255 {
                rgba[d] = ((r * 255 + a / 2) / a).min(255) as u8;
                rgba[d + 1] = ((g * 255 + a / 2) / a).min(255) as u8;
                rgba[d + 2] = ((b * 255 + a / 2) / a).min(255) as u8;
                rgba[d + 3] = a as u8;
            } else {
                rgba[d] = r as u8;
                rgba[d + 1] = g as u8;
                rgba[d + 2] = b as u8;
                rgba[d + 3] = 255;
            }
        }
    }
    Some(png_encode(w, h, &rgba))
}

/// 系统图标（32×32）→ PNG。
fn shell_icon_png(path: &str) -> Option<Vec<u8>> {
    unsafe {
        let mut info = SHFILEINFOW::default();
        let flags = SHGFI_ICON | SHGFI_LARGEICON;
        let ok = SHGetFileInfoW(
            &HSTRING::from(path),
            windows::Win32::Storage::FileSystem::FILE_FLAGS_AND_ATTRIBUTES(0),
            Some(&mut info),
            std::mem::size_of::<SHFILEINFOW>() as u32,
            flags,
        );
        if ok == 0 || info.hIcon.is_invalid() {
            return None;
        }
        let png = icon_handle_png(info.hIcon);
        let _ = windows::Win32::UI::WindowsAndMessaging::DestroyIcon(info.hIcon);
        png
    }
}

fn icon_handle_png(hicon: windows::Win32::UI::WindowsAndMessaging::HICON) -> Option<Vec<u8>> {
    // 不读 HICON 自己的位图（有些图标是单色 mask、没有 color bitmap，GetDIBits 会失败），
    // 而是画到一块 32×32 的 32bpp DIB 上再读像素 —— 对任何图标都成立。
    const SZ: i32 = 32;
    unsafe {
        let hdc = CreateCompatibleDC(None);
        if hdc.is_invalid() {
            return None;
        }
        let mut bmi = BITMAPINFO::default();
        bmi.bmiHeader = BITMAPINFOHEADER {
            biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
            biWidth: SZ,
            biHeight: -SZ,
            biPlanes: 1,
            biBitCount: 32,
            biCompression: 0, // BI_RGB
            ..Default::default()
        };
        let mut bits: *mut core::ffi::c_void = std::ptr::null_mut();
        let hbm = match CreateDIBSection(hdc, &bmi, DIB_RGB_COLORS, &mut bits, None, 0) {
            Ok(h) => h,
            Err(_) => {
                let _ = DeleteDC(hdc);
                return None;
            }
        };
        if hbm.is_invalid() || bits.is_null() {
            let _ = DeleteDC(hdc);
            if !hbm.is_invalid() {
                let _ = DeleteObject(HGDIOBJ(hbm.0));
            }
            return None;
        }
        let old = SelectObject(hdc, HGDIOBJ(hbm.0));
        let drawn = DrawIconEx(hdc, 0, 0, hicon, SZ, SZ, 0, None, DI_NORMAL);
        let _ = SelectObject(hdc, old);
        let _ = DeleteDC(hdc);
        let buf = std::slice::from_raw_parts(bits as *const u8, (SZ * SZ * 4) as usize);
        let rgba: Vec<u8> = {
            let mut v = Vec::with_capacity(buf.len());
            for px in buf.chunks_exact(4) {
                let b = px[0] as u32;
                let g = px[1] as u32;
                let r = px[2] as u32;
                let a = px[3] as u32;
                if a == 0 {
                    v.extend_from_slice(&[0, 0, 0, 0]);
                } else if a < 255 {
                    v.push(((r * 255 + a / 2) / a).min(255) as u8);
                    v.push(((g * 255 + a / 2) / a).min(255) as u8);
                    v.push(((b * 255 + a / 2) / a).min(255) as u8);
                    v.push(a as u8);
                } else {
                    v.extend_from_slice(&[r as u8, g as u8, b as u8, 255]);
                }
            }
            v
        };
        let _ = DeleteObject(HGDIOBJ(hbm.0));
        if drawn.is_err() {
            return None;
        }
        Some(png_encode(SZ as u32, SZ as u32, &rgba))
    }
}

/* ───────── 最小 PNG 编码（不压缩，够 32×32 用） ───────── */

fn crc_table() -> &'static [u32; 256] {
    static T: OnceLock<[u32; 256]> = OnceLock::new();
    T.get_or_init(|| {
        let mut table = [0u32; 256];
        for (i, slot) in table.iter_mut().enumerate() {
            let mut c = i as u32;
            for _ in 0..8 {
                c = if c & 1 != 0 { 0xEDB8_8320 ^ (c >> 1) } else { c >> 1 };
            }
            *slot = c;
        }
        table
    })
}

fn crc32(data: &[u8]) -> u32 {
    let table = crc_table();
    let mut c = 0xFFFF_FFFFu32;
    for b in data {
        c = table[((c ^ *b as u32) & 0xFF) as usize] ^ (c >> 8);
    }
    c ^ 0xFFFF_FFFF
}

fn adler32(data: &[u8]) -> u32 {
    let mut a: u32 = 1;
    let mut b: u32 = 0;
    for byte in data {
        a = (a + *byte as u32) % 65521;
        b = (b + a) % 65521;
    }
    (b << 16) | a
}

fn chunk(out: &mut Vec<u8>, kind: &[u8; 4], body: &[u8]) {
    out.extend_from_slice(&(body.len() as u32).to_be_bytes());
    let mut head = Vec::with_capacity(4 + body.len());
    head.extend_from_slice(kind);
    head.extend_from_slice(body);
    out.extend_from_slice(&head);
    out.extend_from_slice(&crc32(&head).to_be_bytes());
}

fn png_encode(w: u32, h: u32, rgba: &[u8]) -> Vec<u8> {
    // 每行前置一个 filter 字节（0 = None）
    let mut raw = Vec::with_capacity((w as usize * 4 + 1) * h as usize);
    for y in 0..h as usize {
        raw.push(0);
        let s = y * w as usize * 4;
        raw.extend_from_slice(&rgba[s..s + w as usize * 4]);
    }
    // zlib：若干 stored block（不压缩）
    let mut z = Vec::with_capacity(raw.len() + 16);
    z.extend_from_slice(&[0x78, 0x01]);
    let mut pos = 0usize;
    while pos < raw.len() {
        let take = (raw.len() - pos).min(65535);
        let last = if pos + take >= raw.len() { 1u8 } else { 0u8 };
        z.push(last);
        let len = take as u16;
        z.extend_from_slice(&len.to_le_bytes());
        z.extend_from_slice(&(!len).to_le_bytes());
        z.extend_from_slice(&raw[pos..pos + take]);
        pos += take;
    }
    z.extend_from_slice(&adler32(&raw).to_be_bytes());

    let mut out = Vec::with_capacity(z.len() + 64);
    out.extend_from_slice(&[0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A]);
    let mut ihdr = Vec::with_capacity(13);
    ihdr.extend_from_slice(&w.to_be_bytes());
    ihdr.extend_from_slice(&h.to_be_bytes());
    ihdr.extend_from_slice(&[8, 6, 0, 0, 0]);
    chunk(&mut out, b"IHDR", &ihdr);
    chunk(&mut out, b"IDAT", &z);
    chunk(&mut out, b"IEND", &[]);
    out
}

/* ───────── 启动目标 ───────── */

pub fn open_path(path: &str) -> Result<(), String> {
    let p = path.trim();
    if p.is_empty() {
        return Err("这颗还没设目标".into());
    }
    if !std::path::Path::new(p).exists() {
        return Err(format!("找不到：{p}"));
    }
    let ret = unsafe {
        ShellExecuteW(
            None,
            &HSTRING::from("open"),
            &HSTRING::from(p),
            None,
            None,
            SW_SHOWNORMAL,
        )
    };
    if (ret.0 as isize) > 32 {
        Ok(())
    } else {
        Err(format!("打不开：{p}"))
    }
}

/* ───────── 挑目标 ───────── */

fn with_com<F: FnOnce() -> Option<String>>(f: F) -> Option<String> {
    unsafe {
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
    }
    f()
}

pub fn pick_file(
    title: &str,
    filters: &[(&str, &str)],
    initial: Option<&str>,
    owner: Option<isize>,
) -> Option<String> {
    with_com(|| unsafe {
        let mut buf = vec![0u16; 2048];
        if let Some(dir) = initial {
            if !dir.trim().is_empty() {
                let dir16: Vec<u16> = dir.encode_utf16().collect();
                let n = dir16.len().min(buf.len() - 2);
                buf[..n].copy_from_slice(&dir16[..n]);
            }
        }
        let mut filter: Vec<u16> = Vec::new();
        for (label, pattern) in filters {
            filter.extend(label.encode_utf16());
            filter.push(0);
            filter.extend(pattern.encode_utf16());
            filter.push(0);
        }
        filter.push(0);
        let ttl: Vec<u16> = title.encode_utf16().chain(std::iter::once(0)).collect();
        let mut ofn = OPENFILENAMEW {
            lStructSize: std::mem::size_of::<OPENFILENAMEW>() as u32,
            hwndOwner: owner.map(|h| HWND(h as *mut core::ffi::c_void)).unwrap_or_default(),
            lpstrFilter: PCWSTR(filter.as_ptr()),
            lpstrFile: PWSTR(buf.as_mut_ptr()),
            nMaxFile: buf.len() as u32,
            lpstrTitle: PCWSTR(ttl.as_ptr()),
            Flags: OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_EXPLORER | OFN_NOCHANGEDIR,
            ..Default::default()
        };
        if !GetOpenFileNameW(&mut ofn).as_bool() {
            return None;
        }
        let end = buf.iter().position(|c| *c == 0).unwrap_or(buf.len());
        if end == 0 {
            return None;
        }
        Some(String::from_utf16_lossy(&buf[..end]))
    })
}

pub fn pick_dir(title: &str, owner: Option<isize>) -> Option<String> {
    with_com(|| unsafe {
        let ttl: Vec<u16> = title.encode_utf16().chain(std::iter::once(0)).collect();
        let mut shown = [0u16; 260];
        let bi = BROWSEINFOW {
            hwndOwner: owner.map(|h| HWND(h as *mut core::ffi::c_void)).unwrap_or_default(),
            pszDisplayName: PWSTR(shown.as_mut_ptr()),
            lpszTitle: PCWSTR(ttl.as_ptr()),
            ulFlags: BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE,
            ..Default::default()
        };
        let pidl = SHBrowseForFolderW(&bi);
        if pidl.is_null() {
            return None;
        }
        let mut path = [0u16; 260];
        let ok = SHGetPathFromIDListW(pidl, &mut path);
        // pidl 由 shell 分配，用 CoTaskMemFree 还回去
        CoTaskMemFree(Some(pidl as *const core::ffi::c_void));
        if !ok.as_bool() {
            return None;
        }
        let end = path.iter().position(|c| *c == 0).unwrap_or(0);
        if end == 0 {
            return None;
        }
        Some(String::from_utf16_lossy(&path[..end]))
    })
}

/* 让 unused 警告消失（HWND/LPARAM/HANDLE 是给将来的拖放留的入口） */
#[allow(dead_code)]
fn _keep(_h: HWND, _l: LPARAM, _a: HANDLE) {}
