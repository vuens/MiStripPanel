//! 全局热键：起一个只跑消息循环的线程，收到 WM_HOTKEY 就回调。
//!
//! 为什么不塞到主窗口的窗口过程里：面板窗口是 WebView 的，热键窗口用 message-only
//! 窗口更干净，关掉面板也不影响热键。

use std::sync::{Arc, Mutex};
use windows::core::w;
use windows::Win32::Foundation::{HINSTANCE, HWND, LPARAM, LRESULT, WPARAM};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::Input::KeyboardAndMouse::{RegisterHotKey, UnregisterHotKey, HOT_KEY_MODIFIERS};
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DestroyWindow, DispatchMessageW, GetMessageW, HWND_MESSAGE, MSG,
    PostMessageW, PostQuitMessage, TranslateMessage, WINDOW_EX_STYLE, WINDOW_STYLE, WM_APP, WM_HOTKEY,
    WNDCLASSW,
};

const HOTKEY_ID: i32 = 0x4D53; // 'MS'
/// 自己给自己发的「收摊」消息：在热键线程里注销并销毁窗口。
const WM_STOP: u32 = WM_APP + 1;

static CALLBACK: Mutex<Option<Arc<dyn Fn() + Send + Sync>>> = Mutex::new(None);
/// 热键窗口句柄，留着给 stop() 用（改热键要先注销旧的）。
static WND: Mutex<isize> = Mutex::new(0);

unsafe extern "system" fn wnd_proc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    if msg == WM_HOTKEY && wparam.0 == HOTKEY_ID as usize {
        let cb = CALLBACK.lock().ok().and_then(|g| g.clone());
        if let Some(f) = cb {
            f();
        }
        return LRESULT(0);
    }
    if msg == WM_STOP {
        let _ = UnregisterHotKey(hwnd, HOTKEY_ID);
        let _ = DestroyWindow(hwnd);
        PostQuitMessage(0);
        return LRESULT(0);
    }
    DefWindowProcW(hwnd, msg, wparam, lparam)
}

/// "Alt+Shift+Q" / "Ctrl+Alt+F9" / "Ctrl+Shift+1" 之类 → (modifiers, vk)
pub fn parse(spec: &str) -> Option<(u32, u32)> {
    let mut mods = 0u32;
    let mut key: Option<u32> = None;
    for part in spec.split('+') {
        let p = part.trim().to_uppercase();
        match p.as_str() {
            "ALT" => mods |= 0x0001,
            "CTRL" | "CONTROL" => mods |= 0x0002,
            "SHIFT" => mods |= 0x0004,
            "WIN" | "SUPER" => mods |= 0x0008,
            "" => {}
            other => {
                if let Some(rest) = other.strip_prefix('F') {
                    if let Ok(n) = rest.parse::<u32>() {
                        if (1..=24).contains(&n) {
                            key = Some(0x70 + n - 1);
                        }
                    }
                } else if other.chars().count() == 1 {
                    let c = other.chars().next().unwrap();
                    if c.is_ascii_alphanumeric() {
                        key = Some(c as u32);
                    }
                }
            }
        }
    }
    key.map(|k| (mods, k))
}

/// 注册热键。返回是否注册成功（被别的程序占用就会失败）。
/// 注册热键。Err 里带失败原因（拿不到窗口、被别的程序占用等）。
pub fn spawn(spec: &str, on_fire: impl Fn() + Send + Sync + 'static) -> Result<(), String> {
    let Some((mods, vk)) = parse(spec) else {
        return Err(format!("热键写法不认识：{spec}"));
    };
    if let Ok(mut g) = CALLBACK.lock() {
        *g = Some(Arc::new(on_fire));
    }
    let (tx, rx) = std::sync::mpsc::channel::<Result<(), String>>();
    std::thread::Builder::new()
        .name("mistrip-hotkey".into())
        .spawn(move || unsafe {
            let Ok(hmod) = GetModuleHandleW(None) else {
                let _ = tx.send(Err("拿不到模块句柄".into()));
                return;
            };
            let class_name = w!("MiStripPanelHotkeyWnd");
            let wc = WNDCLASSW {
                lpfnWndProc: Some(wnd_proc),
                hInstance: HINSTANCE(hmod.0),
                lpszClassName: class_name,
                ..Default::default()
            };
            let _ = windows::Win32::UI::WindowsAndMessaging::RegisterClassW(&wc);
            let hwnd = match CreateWindowExW(
                WINDOW_EX_STYLE(0),
                class_name,
                w!("MiStripPanelHotkey"),
                WINDOW_STYLE(0),
                0,
                0,
                0,
                0,
                HWND_MESSAGE,
                None,
                HINSTANCE(hmod.0),
                None,
            ) {
                Ok(h) => h,
                Err(e) => {
                    let _ = tx.send(Err(format!("建热键窗口失败：{e}")));
                    return;
                }
            };
            if RegisterHotKey(hwnd, HOTKEY_ID, HOT_KEY_MODIFIERS(mods), vk).is_err() {
                let code = windows::Win32::Foundation::GetLastError().0;
                let _ = DestroyWindow(hwnd);
                let _ = tx.send(Err(format!("注册热键失败（错误码 {code}，1409 表示已被别的程序占用）")));
                return;
            }
            if let Ok(mut g) = WND.lock() {
                *g = hwnd.0 as isize;
            }
            let _ = tx.send(Ok(()));
            let mut msg = MSG::default();
            while GetMessageW(&mut msg, hwnd, 0, 0).as_bool() {
                let _ = TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
        })
        .map_err(|e| format!("热键线程起不来：{e}"))?;
    rx.recv_timeout(std::time::Duration::from_millis(1500))
        .unwrap_or_else(|_| Err("热键线程没回话".into()))
}

/// 注销当前热键并让热键线程退出（改热键前必须先叫它，否则新热键大概率注册不上）。
pub fn stop() {
    let h = WND.lock().map(|g| *g).unwrap_or(0);
    if h != 0 {
        unsafe {
            let _ = PostMessageW(HWND(h as *mut std::ffi::c_void), WM_STOP, WPARAM(0), LPARAM(0));
        }
        if let Ok(mut g) = WND.lock() {
            *g = 0;
        }
    }
}
