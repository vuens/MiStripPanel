//! Windows 服务守护 + 开机自启（对齐 Python 版 `service.py`）。
//!
//! 服务以 LocalSystem 常驻，每 5 秒检查「当前登录用户的桌面里有没有本程序在跑」，
//! 没有就用 `WTSQueryUserToken` + `CreateProcessAsUserW` 拉回 `winsta0\default`。
//!
//! 与旧 Python 版的关系：本版是正式版，服务名与自启值名都沿用 `MiStripPanelService` /
//! `MiStripPanel` —— 旧版装过的会被这套接管（服务指向新 exe），不会出现两个守护互相拉起。
//! 1. 服务名 `MiStripPanelService`；
//! 2. 判活比对的是 exe **完整路径**（不是进程名，同名进程不会误判）；
//! 3. 自启值名 `MiStripPanel`（HKCU Run）。
//!
//! 共用约定：暂停标记 `.service_pause` 沿用旧格式 `{"boot": 开机时刻}`，
//! 托盘退出写它，服务看到就跳过，重新打开程序清掉。

use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicIsize, Ordering};
use std::sync::Mutex;

use windows::core::{HSTRING, PCWSTR, PWSTR};
use windows::Win32::Foundation::{CloseHandle, GetLastError, HANDLE, LUID};
use windows::Win32::Security::{
    AdjustTokenPrivileges, LookupPrivilegeValueW, LUID_AND_ATTRIBUTES, SE_PRIVILEGE_ENABLED,
    TOKEN_ADJUST_PRIVILEGES, TOKEN_PRIVILEGES, TOKEN_QUERY,
};
use windows::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W, TH32CS_SNAPPROCESS,
};
use windows::Win32::System::Environment::{CreateEnvironmentBlock, DestroyEnvironmentBlock};
use windows::Win32::System::RemoteDesktop::{
    ProcessIdToSessionId, WTSGetActiveConsoleSessionId, WTSQueryUserToken,
};
use windows::Win32::System::Services::{
    ChangeServiceConfigW, CloseServiceHandle, ControlService, CreateServiceW, DeleteService,
    OpenSCManagerW, OpenServiceW, QueryServiceStatus, RegisterServiceCtrlHandlerW,
    SetServiceStatus, StartServiceCtrlDispatcherW, StartServiceW, ENUM_SERVICE_TYPE,
    SERVICE_ACCEPT_SHUTDOWN, SERVICE_ACCEPT_STOP, SERVICE_ALL_ACCESS, SERVICE_AUTO_START,
    SERVICE_CONTROL_INTERROGATE, SERVICE_CONTROL_SHUTDOWN, SERVICE_CONTROL_STOP,
    SERVICE_ERROR_NORMAL, SERVICE_QUERY_STATUS, SERVICE_RUNNING, SERVICE_START_PENDING,
    SERVICE_STATUS, SERVICE_STATUS_HANDLE, SERVICE_STOP, SERVICE_STOPPED, SERVICE_STOP_PENDING,
    SERVICE_TABLE_ENTRYW, SERVICE_WIN32_OWN_PROCESS,
};
use windows::Win32::System::Threading::{
    CreateProcessAsUserW, GetCurrentProcess, OpenProcess, OpenProcessToken,
    QueryFullProcessImageNameW, CREATE_UNICODE_ENVIRONMENT, PROCESS_CREATION_FLAGS,
    PROCESS_INFORMATION, PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION, STARTUPINFOW,
};
use windows::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;

pub const SERVICE_NAME: &str = "MiStripPanelService";
pub const SERVICE_DISPLAY: &str = "Mi 显示器插排面板守护";
const POLL_SECONDS: u64 = 5;
const RUN_KEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";
const RUN_NAME: &str = "MiStripPanel";
const DELETE_ACCESS: u32 = 0x0001_0000;

static STOP: AtomicBool = AtomicBool::new(false);
static STATUS: AtomicIsize = AtomicIsize::new(0);
static LOG_LOCK: Mutex<()> = Mutex::new(());

/* ────────────────────────── 小工具 ────────────────────────── */

pub fn app_dir() -> PathBuf {
    let dir = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.to_path_buf()))
        .unwrap_or_else(|| PathBuf::from("."));
    // MISTRIP_HOME 优先（和服务/GUI 的取配置口径一致）
    if let Ok(home) = std::env::var("MISTRIP_HOME") {
        if !home.trim().is_empty() {
            return PathBuf::from(home);
        }
    }
    dir
}

fn log_text(msg: &str) {
    let _g = LOG_LOCK.lock();
    let dir = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.to_path_buf()))
        .unwrap_or_else(|| PathBuf::from("."));
    let path = dir.join("service.log");
    if let Ok(meta) = std::fs::metadata(&path) {
        if meta.len() > 512 * 1024 {
            let _ = std::fs::rename(&path, dir.join("service.old.log"));
        }
    }
    let now = now_text();
    if let Ok(mut f) = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(&path)
    {
        use std::io::Write;
        let _ = writeln!(f, "{now}  {msg}");
    }
}

pub fn log(msg: &str) {
    log_text(msg);
}

fn now_text() -> String {
    use windows::Win32::System::SystemInformation::GetLocalTime;
    unsafe {
        let t = GetLocalTime();
        format!(
            "{:04}-{:02}-{:02} {:02}:{:02}:{:02}",
            t.wYear, t.wMonth, t.wDay, t.wHour, t.wMinute, t.wSecond
        )
    }
}

/// epoch 秒 - 开机秒数（和 Python 版 `_boot_time()` 同口径，用于判断是不是同一次开机）。
fn boot_time() -> f64 {
    use windows::Win32::System::SystemInformation::GetTickCount64;
    let secs = unsafe { GetTickCount64() } as f64 / 1000.0;
    let epoch = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0);
    epoch - secs
}

fn pause_path() -> PathBuf {
    app_dir().join(".service_pause")
}

/// 用户主动退出面板时留记号：同一次开机内别拉起。
pub fn set_pause() {
    let body = format!("{{\"boot\": {:.1}}}", boot_time());
    let _ = std::fs::write(pause_path(), body);
    log_text("写入暂停标记（用户主动退出）");
}

pub fn clear_pause() {
    let p = pause_path();
    if p.exists() {
        let _ = std::fs::remove_file(&p);
    }
}

fn paused() -> bool {
    let Ok(text) = std::fs::read_to_string(pause_path()) else {
        return false;
    };
    let Ok(v) = serde_json::from_str::<serde_json::Value>(&text) else {
        return false;
    };
    let saved = v.get("boot").and_then(|x| x.as_f64()).unwrap_or(0.0);
    (saved - boot_time()).abs() < 120.0
}

/* ─────────────────────── 开机自启（HKCU） ─────────────────────── */

pub fn autostart_command() -> String {
    let exe = std::env::current_exe().unwrap_or_else(|_| PathBuf::from("MiStripPanel.exe"));
    format!("\"{}\"", exe.display())
}

pub fn autostart_enabled() -> bool {
    use windows::Win32::System::Registry::{
        RegCloseKey, RegOpenKeyExW, RegQueryValueExW, HKEY, HKEY_CURRENT_USER, KEY_READ,
    };
    unsafe {
        let mut key = HKEY::default();
        let sub = HSTRING::from(RUN_KEY);
        if RegOpenKeyExW(HKEY_CURRENT_USER, &sub, 0, KEY_READ, &mut key).0 != 0 {
            return false;
        }
        let name = HSTRING::from(RUN_NAME);
        let mut size: u32 = 0;
        let rc = RegQueryValueExW(key, &name, None, None, None, Some(&mut size));
        let _ = RegCloseKey(key);
        rc.0 == 0 && size > 0
    }
}

pub fn set_autostart(enabled: bool) -> Result<(), String> {
    use windows::Win32::System::Registry::{
        RegCloseKey, RegDeleteValueW, RegOpenKeyExW, RegSetValueExW, HKEY, HKEY_CURRENT_USER,
        KEY_SET_VALUE, REG_SZ,
    };
    unsafe {
        let mut key = HKEY::default();
        let sub = HSTRING::from(RUN_KEY);
        if RegOpenKeyExW(HKEY_CURRENT_USER, &sub, 0, KEY_SET_VALUE, &mut key).0 != 0 {
            return Err("打不开自启注册表项".into());
        }
        let name = HSTRING::from(RUN_NAME);
        let res = if enabled {
            let wide: Vec<u16> = autostart_command().encode_utf16().collect();
            let bytes =
                std::slice::from_raw_parts(wide.as_ptr() as *const u8, wide.len() * 2);
            let rc = RegSetValueExW(key, &name, 0, REG_SZ, Some(bytes));
            if rc.0 != 0 {
                Err(format!("写自启项失败（错误 {}）", rc.0))
            } else {
                Ok(())
            }
        } else {
            let _ = RegDeleteValueW(key, &name);
            Ok(())
        };
        let _ = RegCloseKey(key);
        res
    }
}

/* ───────────────────── 在用户会话里拉起 GUI ───────────────────── */

fn enable_privileges() {
    unsafe {
        let mut token = HANDLE::default();
        if OpenProcessToken(
            GetCurrentProcess(),
            TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY,
            &mut token,
        )
        .is_err()
        {
            return;
        }
        for name in ["SeAssignPrimaryTokenPrivilege", "SeIncreaseQuotaPrivilege"] {
            let mut luid = LUID::default();
            let wide = HSTRING::from(name);
            if LookupPrivilegeValueW(PCWSTR::null(), &wide, &mut luid).is_err() {
                continue;
            }
            let tp = TOKEN_PRIVILEGES {
                PrivilegeCount: 1,
                Privileges: [LUID_AND_ATTRIBUTES {
                    Luid: luid,
                    Attributes: SE_PRIVILEGE_ENABLED,
                }],
            };
            let _ = AdjustTokenPrivileges(token, false, Some(&tp), 0, None, None);
        }
        let _ = CloseHandle(token);
    }
}

/// 某个 pid 的可执行文件完整路径。
fn exe_path_of(pid: u32) -> Option<String> {
    unsafe {
        let h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid).ok()?;
        let mut buf = [0u16; 1024];
        let mut size = buf.len() as u32;
        let ok = QueryFullProcessImageNameW(h, PROCESS_NAME_WIN32, PWSTR(buf.as_mut_ptr()), &mut size);
        let _ = CloseHandle(h);
        if ok.is_err() {
            return None;
        }
        Some(String::from_utf16_lossy(&buf[..size as usize]))
    }
}

fn running_pids(exe_name: &str) -> Vec<u32> {
    let mut out = Vec::new();
    unsafe {
        let Ok(snap) = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) else {
            return out;
        };
        let mut entry = PROCESSENTRY32W::default();
        entry.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;
        if Process32FirstW(snap, &mut entry).is_ok() {
            loop {
                let len = entry
                    .szExeFile
                    .iter()
                    .position(|c| *c == 0)
                    .unwrap_or(entry.szExeFile.len());
                let name = String::from_utf16_lossy(&entry.szExeFile[..len]);
                if name.eq_ignore_ascii_case(exe_name) {
                    out.push(entry.th32ProcessID);
                }
                entry.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;
                if Process32NextW(snap, &mut entry).is_err() {
                    break;
                }
            }
        }
        let _ = CloseHandle(snap);
    }
    out
}

fn gui_running(session_id: u32, want_exe: &str) -> bool {
    let me = std::process::id();
    let name = PathBuf::from(want_exe)
        .file_name()
        .map(|s| s.to_string_lossy().to_string())
        .unwrap_or_default();
    for pid in running_pids(&name) {
        if pid == me {
            continue;
        }
        let mut sid = 0u32;
        if unsafe { ProcessIdToSessionId(pid, &mut sid) }.is_err() || sid != session_id {
            continue;
        }
        if let Some(p) = exe_path_of(pid) {
            if p.eq_ignore_ascii_case(want_exe) {
                return true;
            }
        }
    }
    false
}

fn launch_in_session(session_id: u32, want_exe: &str) -> Result<String, String> {
    unsafe {
        let mut token = HANDLE::default();
        if WTSQueryUserToken(session_id, &mut token).is_err() {
            return Err(format!("WTSQueryUserToken 失败（错误 {}）", GetLastError().0));
        }
        let mut env: *mut std::ffi::c_void = std::ptr::null_mut();
        let env_ok = CreateEnvironmentBlock(&mut env, token, false).is_ok();

        let desktop = HSTRING::from(r"winsta0\default");
        let si = STARTUPINFOW {
            cb: std::mem::size_of::<STARTUPINFOW>() as u32,
            lpDesktop: PWSTR(desktop.as_ptr() as *mut u16),
            ..Default::default()
        };
        let mut pi = PROCESS_INFORMATION::default();

        let exe_h = HSTRING::from(want_exe);
        let mut cmd: Vec<u16> = exe_h.as_wide().to_vec();
        cmd.push(0);
        let work: Vec<u16> = std::env::current_exe()
            .ok()
            .and_then(|p| p.parent().map(|d| d.to_path_buf()))
            .unwrap_or_else(|| PathBuf::from("."))
            .to_string_lossy()
            .encode_utf16()
            .chain(std::iter::once(0))
            .collect();

        let flags = if env_ok {
            CREATE_UNICODE_ENVIRONMENT
        } else {
            PROCESS_CREATION_FLAGS(0)
        };

        let res = CreateProcessAsUserW(
            token,
            PCWSTR(exe_h.as_ptr()),
            PWSTR(cmd.as_mut_ptr()),
            None,
            None,
            false,
            flags,
            if env_ok { Some(env) } else { None },
            PCWSTR(work.as_ptr()),
            &si,
            &mut pi,
        );
        let err = GetLastError().0;
        if env_ok {
            let _ = DestroyEnvironmentBlock(env);
        }
        let _ = CloseHandle(token);
        match res {
            Ok(()) => {
                let _ = CloseHandle(pi.hThread);
                let _ = CloseHandle(pi.hProcess);
                Ok(format!(
                    "pid={} env={}",
                    pi.dwProcessId,
                    if env_ok { "user" } else { "inherit" }
                ))
            }
            Err(_) => Err(format!("CreateProcessAsUser 失败（错误 {err}）")),
        }
    }
}

fn ensure_running() {
    if paused() {
        return;
    }
    let want = match std::env::current_exe() {
        Ok(p) => p.to_string_lossy().to_string(),
        Err(_) => return,
    };
    let sid = unsafe { WTSGetActiveConsoleSessionId() };
    if sid == 0xFFFF_FFFF {
        return;
    }
    if gui_running(sid, &want) {
        return;
    }
    match launch_in_session(sid, &want) {
        Ok(msg) => log_text(&format!("拉起 sid={sid} 成功 {msg}")),
        Err(e) => log_text(&format!("拉起 sid={sid} 失败 {e}")),
    }
}

/* ───────────────────────── 服务本体 ───────────────────────── */

fn report(state: windows::Win32::System::Services::SERVICE_STATUS_CURRENT_STATE, accept: u32) {
    let h = STATUS.load(Ordering::SeqCst);
    if h == 0 {
        return;
    }
    let st = SERVICE_STATUS {
        dwServiceType: SERVICE_WIN32_OWN_PROCESS,
        dwCurrentState: state,
        dwControlsAccepted: accept,
        dwWin32ExitCode: 0,
        dwServiceSpecificExitCode: 0,
        dwCheckPoint: 0,
        dwWaitHint: 3000,
    };
    unsafe {
        let _ = SetServiceStatus(SERVICE_STATUS_HANDLE(h as *mut std::ffi::c_void), &st);
    }
}

unsafe extern "system" fn ctrl_handler(ctrl: u32) {
    match ctrl {
        SERVICE_CONTROL_STOP | SERVICE_CONTROL_SHUTDOWN => {
            report(
                SERVICE_STOP_PENDING,
                SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN,
            );
            STOP.store(true, Ordering::SeqCst);
        }
        SERVICE_CONTROL_INTERROGATE => {
            report(SERVICE_RUNNING, SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN);
        }
        _ => {}
    }
}

unsafe extern "system" fn service_main(_argc: u32, _argv: *mut PWSTR) {
    let name = HSTRING::from(SERVICE_NAME);
    match RegisterServiceCtrlHandlerW(PCWSTR(name.as_ptr()), Some(ctrl_handler)) {
        Ok(handle) => STATUS.store(handle.0 as isize, Ordering::SeqCst),
        Err(e) => {
            log_text(&format!("RegisterServiceCtrlHandler 失败：{e}"));
            return;
        }
    }
    report(SERVICE_START_PENDING, 0);
    enable_privileges();
    report(SERVICE_RUNNING, SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN);
    let exe = std::env::current_exe()
        .map(|p| p.to_string_lossy().to_string())
        .unwrap_or_default();
    log_text(&format!("服务启动，守护目标 {exe}"));

    while !STOP.load(Ordering::SeqCst) {
        ensure_running();
        for _ in 0..(POLL_SECONDS * 10) {
            if STOP.load(Ordering::SeqCst) {
                break;
            }
            std::thread::sleep(std::time::Duration::from_millis(100));
        }
    }
    report(SERVICE_STOPPED, 0);
    log_text("服务已停止");
}

/// `--service-run` 入口：只有被 SCM 启动时才走得通。
pub fn run_service() -> i32 {
    let mut name: Vec<u16> = SERVICE_NAME.encode_utf16().chain(std::iter::once(0)).collect();
    let table = [
        SERVICE_TABLE_ENTRYW {
            lpServiceName: PWSTR(name.as_mut_ptr()),
            lpServiceProc: Some(service_main),
        },
        SERVICE_TABLE_ENTRYW {
            lpServiceName: PWSTR::null(),
            lpServiceProc: None,
        },
    ];
    if unsafe { StartServiceCtrlDispatcherW(table.as_ptr()) }.is_err() {
        return 1;
    }
    0
}

/* ─────────────────────── 安装 / 卸载 / 查状态 ─────────────────────── */

pub fn installed() -> bool {
    unsafe {
        let Ok(scm) = OpenSCManagerW(None, None, SERVICE_QUERY_STATUS) else {
            return false;
        };
        let name = HSTRING::from(SERVICE_NAME);
        let ok = OpenServiceW(scm, &name, SERVICE_QUERY_STATUS).is_ok();
        let _ = CloseServiceHandle(scm);
        ok
    }
}

pub fn install() -> Result<String, String> {
    let exe = std::env::current_exe().map_err(|e| format!("拿不到自己的路径：{e}"))?;
    let bin = format!("\"{}\" --service-run", exe.display());
    unsafe {
        let scm = OpenSCManagerW(None, None, SERVICE_ALL_ACCESS)
            .map_err(|e| format!("打开服务管理器失败（需要管理员权限）：{e}"))?;
        let name = HSTRING::from(SERVICE_NAME);
        let disp = HSTRING::from(SERVICE_DISPLAY);
        let binw = HSTRING::from(bin.clone());

        let existing = OpenServiceW(scm, &name, SERVICE_ALL_ACCESS);
        let (svc, created) = match existing {
            Ok(svc) => {
                let _ = ChangeServiceConfigW(
                    svc,
                    ENUM_SERVICE_TYPE(SERVICE_WIN32_OWN_PROCESS.0),
                    SERVICE_AUTO_START,
                    SERVICE_ERROR_NORMAL,
                    &binw,
                    PCWSTR::null(),
                    None,
                    PCWSTR::null(),
                    PCWSTR::null(),
                    PCWSTR::null(),
                    &disp,
                );
                (svc, false)
            }
            Err(_) => {
                let svc = CreateServiceW(
                    scm,
                    &name,
                    &disp,
                    SERVICE_ALL_ACCESS,
                    SERVICE_WIN32_OWN_PROCESS,
                    SERVICE_AUTO_START,
                    SERVICE_ERROR_NORMAL,
                    &binw,
                    PCWSTR::null(),
                    None,
                    PCWSTR::null(),
                    PCWSTR::null(),
                    PCWSTR::null(),
                )
                .map_err(|e| format!("建服务失败：{e}"))?;
                (svc, true)
            }
        };

        let started = StartServiceW(svc, None);
        let start_err = GetLastError().0;
        let _ = CloseServiceHandle(svc);
        let _ = CloseServiceHandle(scm);
        let verb = if created { "安装" } else { "更新" };
        if started.is_err() && start_err != 1056 {
            return Err(format!("服务已{verb}，但启动失败（错误 {start_err}）"));
        }
        Ok(format!("服务已{verb}并启动：{SERVICE_NAME}"))
    }
}

pub fn uninstall() -> Result<String, String> {
    unsafe {
        let scm = OpenSCManagerW(None, None, SERVICE_ALL_ACCESS)
            .map_err(|e| format!("打开服务管理器失败（需要管理员权限）：{e}"))?;
        let name = HSTRING::from(SERVICE_NAME);
        let svc = OpenServiceW(scm, &name, SERVICE_STOP | SERVICE_QUERY_STATUS | DELETE_ACCESS)
            .map_err(|e| format!("没找到服务 {SERVICE_NAME}：{e}"))?;
        let mut st = SERVICE_STATUS::default();
        let _ = ControlService(svc, SERVICE_CONTROL_STOP, &mut st);
        std::thread::sleep(std::time::Duration::from_millis(400));
        let res = DeleteService(svc);
        let _ = CloseServiceHandle(svc);
        let _ = CloseServiceHandle(scm);
        res.map_err(|e| format!("删除服务失败：{e}"))?;
        Ok(format!("服务已卸载：{SERVICE_NAME}"))
    }
}

pub fn state_text() -> String {
    unsafe {
        let Ok(scm) = OpenSCManagerW(None, None, SERVICE_QUERY_STATUS) else {
            return "打不开服务管理器".into();
        };
        let name = HSTRING::from(SERVICE_NAME);
        let svc = match OpenServiceW(scm, &name, SERVICE_QUERY_STATUS) {
            Ok(s) => s,
            Err(_) => {
                let _ = CloseServiceHandle(scm);
                return "未安装".into();
            }
        };
        let mut st = SERVICE_STATUS::default();
        let text = if QueryServiceStatus(svc, &mut st).is_ok() {
            let code = st.dwCurrentState.0;
            let name = match code {
                1 => "已停止",
                2 => "正在启动",
                3 => "正在停止",
                4 => "运行中",
                5 => "正在继续",
                6 => "正在暂停",
                7 => "已暂停",
                _ => "状态未知",
            };
            format!("{name}（{code}）")
        } else {
            "状态读不出来".to_string()
        };
        let _ = CloseServiceHandle(svc);
        let _ = CloseServiceHandle(scm);
        text
    }
}

#[allow(dead_code)]
fn _unused() {
    let _ = SW_SHOWNORMAL;
}

