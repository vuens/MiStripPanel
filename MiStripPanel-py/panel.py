# -*- coding: utf-8 -*-
"""
显示器电源 · 桌面悬浮面板（小米云直连版）

不经过 Home Assistant，直接用账号凭据调小米云：

    passToken -> ssecurity + serviceToken -> api.io.mi.com miotspec 读写

用法：
    python panel.py                启动面板
    python panel.py --list         打印每一路的当前状态
    python panel.py --probe        逐路断电 4 秒再恢复，用来认出哪一路是哪台显示器
    python panel.py --screenshot 图.png   渲染一张截图（自检用）

面板操作：
    左键点方块       开关那一路
    右键方块         重命名 / 改插孔号 / 上下左右移动 / 刷新 / 退出
    拖动标题或空白   移动整个面板
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

try:
    import winreg
except ImportError:  # 非 Windows 平台
    winreg = None

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "MiStripPanel"

# 版本号：改完东西就把这里 +1（打包脚本 build.ps1 会读它，自动写进 exe 属性、
# 发布目录名和 zip 名），别再靠手写发布包名字来区分版本
APP_NAME = "显示器电源面板"
APP_VERSION = "1.1.1"
APP_DATE = "2026-12-28"

APP_DIR = Path(__file__).resolve().parent
CONFIG_NAME = "config.json"

def _mix(c1, c2, t):
    """两色插值，t=0 取 c1，t=1 取 c2。"""
    return tuple(int(round(a + (b - a) * t)) for a, b in zip(c1, c2))


def _hex(c):
    return "#%02X%02X%02X" % (c[0], c[1], c[2])


def _shortcut_target(path):
    """把 .lnk / .url 解成它真正指向的东西，解不出来返回空串。

    为啥要解：系统给快捷方式图标加的那个小箭头是烧在图标里的，
    只有拿到真实目标的图标，任务栏上才干净。
    """
    p = str(path or "").strip().strip('"')
    ext = os.path.splitext(p)[1].lower()
    if ext == ".url":
        try:
            from urllib.parse import unquote, urlparse

            with open(p, "r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if not line.strip().lower().startswith("url="):
                        continue
                    val = line.split("=", 1)[1].strip()
                    if not val.lower().startswith("file:"):
                        return ""
                    cand = unquote(urlparse(val).path or "")
                    if os.name == "nt":
                        cand = cand.lstrip("/").replace("/", "\\")
                    return cand if os.path.exists(cand) else ""
        except Exception:
            return ""
        return ""
    if ext != ".lnk" or os.name != "nt":
        return ""
    try:
        with open(p, "rb") as fh:
            data = fh.read(65536)
    except Exception:
        return ""
    try:
        if len(data) < 0x4C or data[:4] != b"L\x00\x00\x00":
            return ""
        flags = int.from_bytes(data[0x14:0x18], "little")
        pos = 0x4C
        if flags & 0x01:  # 有目标 IDList：跳过
            if pos + 2 > len(data):
                return ""
            pos += 2 + int.from_bytes(data[pos:pos + 2], "little")
        if not flags & 0x02 or pos + 0x1C > len(data):
            return ""
        li = pos
        head = int.from_bytes(data[li + 4:li + 8], "little")
        info_flags = int.from_bytes(data[li + 8:li + 12], "little")
        if not info_flags & 0x01:  # 只认本机绝对路径，网络/相对路径不管
            return ""

        def _utf16(offset):
            if not offset:
                return ""
            start = li + offset
            chunk = data[start:start + 1040]
            text = chunk.decode("utf-16-le", "ignore")
            return text.split("\x00", 1)[0]

        def _ansi(offset):
            if not offset:
                return ""
            start = li + offset
            chunk = data[start:start + 520]
            text = chunk.split(b"\x00", 1)[0].decode("mbcs", "ignore")
            return text

        base = ""
        suffix = ""
        if head >= 0x24:
            base = _utf16(int.from_bytes(data[li + 28:li + 32], "little"))
            suffix = _utf16(int.from_bytes(data[li + 32:li + 36], "little"))
        if not base:
            base = _ansi(int.from_bytes(data[li + 16:li + 20], "little"))
            suffix = _ansi(int.from_bytes(data[li + 24:li + 28], "little"))
        cand = (base + suffix).strip()
        cand = cand.replace("\\\\?\\", "") if cand.startswith("\\\\?\\") else cand
        return cand if cand and os.path.exists(cand) else ""
    except Exception:
        return ""


def _clean_label(text, max_lines=3, per_line=6):
    """任务栏按钮上那几行字：最多 3 行、每行 6 个字，行内空格保留。

    多行是给用户自己在改名窗口里敲的，画到按钮上是居中排的。
    """
    lines = []
    for raw in str(text or "").replace("\r", "").split("\n"):
        line = raw.strip()[:per_line]
        if line:
            lines.append(line)
    return "\n".join(lines[:max_lines])


def _light_theme(on_rgb, radius=0.26):
    """亮色系一套：磨砂白卡片 + 高饱和彩色开关 + 柔和光晕。"""
    return {
        "card_stops": [
            (255, 255, 255),
            _mix((250, 252, 255), on_rgb, 0.06),
            _mix((238, 243, 251), on_rgb, 0.12),
        ],
        "card_border": (255, 255, 255),
        "card_border_alpha": 210,
        "card_radius": 20,
        "title": "#2F3A4D",
        "dot_idle": "#B9C4D4",
        "hint": "#8A96A8",
        "menu_bg": "#FFFFFF",
        "menu_fg": "#3A4453",
        "menu_border": "#E3EAF4",
        "menu_accent": _hex(_mix(on_rgb, (0, 0, 0), 0.12)),
        "shadow": _mix((64, 96, 150), on_rgb, 0.18) + (70,),
        "off_stops": [(249, 251, 254), (236, 241, 248), (219, 228, 240)],
        "off_text": "#77849A",
        "off_light": (255, 255, 255, 235),
        "off_dark": (166, 180, 200, 120),
        "on_stops": [
            _mix(on_rgb, (255, 255, 255), 0.32),
            on_rgb,
            _mix(on_rgb, (0, 0, 0), 0.16),
        ],
        "on_text": "#FFFFFF",
        "on_light": (255, 255, 255, 150),
        "on_dark": _mix(on_rgb, (0, 0, 0), 0.55) + (130,),
        "glow": on_rgb + (70,),
        "radius_factor": radius,
    }


def _dark_theme(on_rgb, card_rgb, off_rgb, radius=0.22, on_text="#FFFFFF",
                on_light=(255, 255, 255, 120), glow=None, accent=None):
    """暗色系一套：深色面板 + 发光彩色开关，现代但不拟物。"""
    return {
        "card_stops": [
            _mix(card_rgb, (255, 255, 255), 0.08),
            card_rgb,
            _mix(card_rgb, (0, 0, 0), 0.22),
        ],
        "card_border": (255, 255, 255),
        "card_border_alpha": 26,
        "card_radius": 18,
        "title": "#E9EEF9",
        "dot_idle": "#5B6580",
        "hint": "#8B95AE",
        "menu_bg": _hex(_mix(card_rgb, (0, 0, 0), 0.15)),
        "menu_fg": "#E4E9F5",
        "menu_border": _hex(_mix(card_rgb, (255, 255, 255), 0.16)),
        "menu_accent": accent or _hex(_mix(on_rgb, (0, 0, 0), 0.10)),
        "shadow": (0, 0, 0, 160),
        "off_stops": [
            _mix(off_rgb, (255, 255, 255), 0.10),
            off_rgb,
            _mix(off_rgb, (0, 0, 0), 0.28),
        ],
        "off_text": "#A7B1C8",
        "off_light": (255, 255, 255, 52),
        "off_dark": (0, 0, 0, 160),
        "on_stops": [
            _mix(on_rgb, (255, 255, 255), 0.26),
            on_rgb,
            _mix(on_rgb, (0, 0, 0), 0.30),
        ],
        "on_text": on_text,
        "on_light": on_light,
        "on_dark": _mix(on_rgb, (0, 0, 0), 0.60) + (150,),
        "glow": (glow or on_rgb) + (85,),
        "radius_factor": radius,
    }


THEMES = {
    "fresh": _light_theme((58, 200, 180)),                      # 薄荷青绿
    "sky": _light_theme((72, 152, 255)),                        # 晴空蓝
    "grape": _light_theme((146, 110, 250)),                     # 葡萄紫
    "peach": _light_theme((255, 132, 92)),                      # 蜜桃橙
    "rose": _light_theme((234, 92, 152)),                       # 樱花粉
    "ocean": _light_theme((0, 176, 196)),                       # 深海青
    "mint": _light_theme((96, 190, 120)),                       # 青柠绿
    "midnight": _dark_theme((124, 140, 255), (30, 34, 50), (56, 62, 82)),   # 深空蓝紫
    "midnight_teal": _dark_theme((52, 206, 190), (26, 38, 44), (50, 62, 68)),  # 暗夜青
    # 纯黑：全墨黑，开=抬起来的石墨黑，关=沉下去的深黑
    "ink": {
        "card_stops": [(17, 17, 19), (10, 10, 12), (4, 4, 5)],
        "card_border": (255, 255, 255),
        "card_border_alpha": 16,
        "card_radius": 18,
        "title": "#EDEDEF",
        "dot_idle": "#4A4A52",
        "hint": "#7A7A82",
        "menu_bg": "#0B0B0D",
        "menu_fg": "#E8E8EC",
        "menu_border": "#26262B",
        "menu_accent": "#4E4E58",
        "shadow": (0, 0, 0, 225),
        "off_stops": [(30, 30, 33), (20, 20, 23), (12, 12, 14)],
        "off_text": "#6E6E76",
        "off_light": (255, 255, 255, 24),
        "off_dark": (0, 0, 0, 205),
        "on_stops": [(96, 96, 104), (64, 64, 72), (43, 43, 49)],
        "on_text": "#F7F7F9",
        "on_light": (255, 255, 255, 155),
        "on_dark": (0, 0, 0, 190),
        "glow": (255, 255, 255, 26),
        "radius_factor": 0.22,
    },
    # 纯白：全素白，开=纯正白并浮起，关=退到浅灰白
    "paper": {
        "card_stops": [(255, 255, 255), (252, 252, 254), (246, 246, 249)],
        "card_border": (206, 206, 214),
        "card_border_alpha": 90,
        "card_radius": 20,
        "title": "#1F1F24",
        "dot_idle": "#C6C6CE",
        "hint": "#9A9AA2",
        "menu_bg": "#FFFFFF",
        "menu_fg": "#2A2A30",
        "menu_border": "#E4E4EA",
        "menu_accent": "#52525B",
        "shadow": (0, 0, 0, 45),
        "off_stops": [(248, 248, 250), (240, 240, 244), (230, 230, 235)],
        "off_text": "#A6A6AE",
        "off_light": (255, 255, 255, 235),
        "off_dark": (196, 196, 205, 110),
        "on_stops": [(255, 255, 255), (252, 252, 254), (243, 243, 247)],
        "on_text": "#25252B",
        "on_light": (255, 255, 255, 255),
        "on_dark": (150, 150, 162, 165),
        "glow": (0, 0, 0, 22),
        "radius_factor": 0.26,
    },
    # 纯暗黑：近黑面板 + 纯白开关，开态用白底黑字，对比拉满
    "noir": _dark_theme(
        (238, 238, 246),
        (9, 9, 11),
        (32, 32, 37),
        radius=0.20,
        on_text="#0C0C10",
        on_light=(255, 255, 255, 200),
        glow=(228, 228, 240),
        accent="#3A3A44",
    ),
    # 纯白金：白卡片 + 香槟金开关，金面配深棕字
    "platinum": {
        "card_stops": [(255, 255, 255), (252, 250, 245), (240, 236, 226)],
        "card_border": (255, 255, 255),
        "card_border_alpha": 220,
        "card_radius": 20,
        "title": "#3E3728",
        "dot_idle": "#C8C1B0",
        "hint": "#8C8577",
        "menu_bg": "#FFFDF8",
        "menu_fg": "#403A2E",
        "menu_border": "#E9E3D5",
        "menu_accent": "#A8842F",
        "shadow": (150, 130, 90, 70),
        "off_stops": [(250, 249, 245), (238, 236, 229), (223, 220, 210)],
        "off_text": "#847E6D",
        "off_light": (255, 255, 255, 240),
        "off_dark": (168, 160, 140, 120),
        "on_stops": [(251, 231, 182), (219, 180, 94), (167, 127, 43)],
        "on_text": "#43310A",
        "on_light": (255, 252, 238, 175),
        "on_dark": (106, 76, 16, 135),
        "glow": (223, 184, 100, 80),
        "radius_factor": 0.24,
    },
    # 深色金属：最早的硬朗拟物风
    "steel": {
        "card_stops": [(47, 50, 55), (30, 33, 37), (19, 21, 24)],
        "card_border": (198, 208, 222),
        "card_border_alpha": 36,
        "card_radius": 12,
        "title": "#D9DFE9",
        "dot_idle": "#5B6270",
        "hint": "#8B93A1",
        "menu_bg": "#23262C",
        "menu_fg": "#DFE3E9",
        "menu_border": "#3A3F49",
        "menu_accent": "#2F7CF6",
        "shadow": (0, 0, 0, 150),
        "off_stops": [(68, 72, 78), (46, 49, 54), (24, 26, 29)],
        "off_text": "#8E96A2",
        "off_light": (255, 255, 255, 46),
        "off_dark": (0, 0, 0, 178),
        "on_stops": [(140, 162, 190), (84, 108, 138), (26, 40, 56)],
        "on_text": "#F2F6FB",
        "on_light": (226, 240, 255, 130),
        "on_dark": (4, 12, 22, 175),
        "glow": None,
        "radius_factor": 0.13,
    },
}

THEME_ORDER = [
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
]

DEFAULT_CONFIG = {
    "title": "显示器电源",
    "user_id": "",
    "pass_token": "",
    "did": "",
    "refresh_interval": 5,
    "background_opacity": 0.95,
    "button_opacity": 1.0,
    "always_on_top": True,
    "taskbar_button": True,
    "hotkey": "Ctrl+Alt+F9",
    "hover_activate": True,
    "scale": 1.0,
    "theme": "fresh",
    "grid": {"cols": 3, "cell_width": 76, "cell_height": 46, "gap": 5},
    "tiles": [],
}


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return APP_DIR


def config_path() -> Path:
    return app_dir() / CONFIG_NAME


# ---------------------------------------------------------------- 配置

def load_config(create: bool = True) -> dict:
    path = config_path()
    cfg = {}
    if path.exists():
        try:
            cfg = json.loads(path.read_text("utf-8"))
        except Exception as exc:
            print(f"配置文件解析失败：{exc}", file=sys.stderr)
            cfg = {}
            # 主配置坏了就退回上次成功保存时的备份，别把记住的全都忘了
            backup = path.with_name(path.name + ".bak")
            if backup.exists():
                try:
                    cfg = json.loads(backup.read_text("utf-8"))
                except Exception:
                    cfg = {}
    else:
        cfg = dict(DEFAULT_CONFIG)
        if create:
            save_config(cfg)
    for key, value in DEFAULT_CONFIG.items():
        cfg.setdefault(key, value)
    # 老配置里只存过按钮上的字，那当初填的就是「这个孔接的啥」。
    # 按钮名默认=备注，所以这里把按钮名原样抄进备注；之后按钮字能另改。
    tiles = cfg.get("tiles")
    if isinstance(tiles, list):
        copied = False
        for item in tiles:
            if isinstance(item, dict) and "note" not in item:
                item["note"] = str(item.get("name") or "")
                copied = True
        if copied:
            save_config(cfg)
    return cfg


def save_config(cfg: dict) -> None:
    # 先写临时文件再整体替换：万一写到一半被打断（或者两个进程同时写），
    # 也不会留下半截 JSON 把记住的位置、隐藏状态全丢掉
    path = config_path()
    text = json.dumps(cfg, ensure_ascii=False, indent=2)
    tmp = path.with_name(path.name + ".tmp")
    backup = path.with_name(path.name + ".bak")
    try:
        tmp.write_text(text, encoding="utf-8")
        if path.exists():
            try:
                backup.write_text(path.read_text("utf-8"), encoding="utf-8")
            except Exception:
                pass
        os.replace(tmp, path)
    except Exception:
        try:
            path.write_text(text, encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            print(f"配置保存失败：{exc}", file=sys.stderr)


def open_in_explorer(path: Path) -> None:
    try:
        if sys.platform.startswith("win"):
            subprocess.Popen(["explorer", str(path)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception as exc:
        print(f"打开失败：{exc}", file=sys.stderr)


def make_client(cfg: dict):
    from cloud import MiCloudClient

    missing = [k for k in ("user_id", "pass_token", "did") if not cfg.get(k)]
    if missing:
        raise SystemExit(
            "配置里缺少 " + "、".join(missing) + "，请先补全 config.json"
        )
    return MiCloudClient(cfg["user_id"], cfg["pass_token"], cfg["did"])


# ---------------------------------------------------------------- 开机自启

def autostart_command() -> str:
    """返回写进注册表要执行的命令。"""
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}"'
    exe = Path(sys.executable)
    target = exe.with_name("pythonw.exe")
    if not target.exists():
        target = exe
    return f'"{target}" "{Path(__file__).resolve()}"'


def autostart_enabled() -> bool:
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, RUN_NAME)
            return bool(value)
    except OSError:
        return False


def set_autostart(enabled: bool) -> None:
    if winreg is None:
        raise RuntimeError("只有 Windows 支持开机自启")
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
    ) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


# ---------------------------------------------------------------- 系统服务

def service_module():
    """守护服务模块；拿不到就当没这功能，界面别崩。"""
    try:
        import service as _service

        return _service
    except Exception as exc:
        print(f"服务模块加载失败：{exc}", file=sys.stderr)
        return None


def service_installed() -> bool:
    mod = service_module()
    try:
        return bool(mod and mod.installed())
    except Exception:
        return False


# ---------------------------------------------------------------- 命令行

def cmd_list() -> int:
    cfg = load_config()
    tiles = [t for t in cfg.get("tiles", []) if isinstance(t, dict) and t.get("siid")]
    siids = [int(t["siid"]) for t in tiles]
    if not siids:
        print("配置里还没有任何插孔。")
        return 1
    client = make_client(cfg)
    try:
        states = client.get_props(siids)
        online = client.device_online()
    except Exception as exc:
        print(f"读取失败：{exc}")
        return 1
    print(f"设备在线：{'是' if online else '否'}\n")
    for tile in tiles:
        siid = int(tile["siid"])
        state = states.get(siid)
        label = "开" if state else ("关" if state is False else "未知")
        print(f"  第 {siid} 路  {tile.get('name', ''):<8} {label}")
    return 0


def cmd_probe() -> int:
    """逐路断电几秒再恢复，肉眼确认映射。"""
    cfg = load_config()
    tiles = [t for t in cfg.get("tiles", []) if isinstance(t, dict) and t.get("siid")]
    if not tiles:
        print("配置里还没有任何插孔。")
        return 1
    client = make_client(cfg)
    siids = [int(t["siid"]) for t in tiles]
    try:
        before = client.get_props(siids)
    except Exception as exc:
        print(f"读取失败：{exc}")
        return 1
    print("即将逐路断电 4 秒，请盯住显示器，记下是哪一台黑掉。\n")
    for tile in tiles:
        siid = int(tile["siid"])
        if before.get(siid) is False:
            print(f"  第 {siid} 路本来就是关的，跳过")
            continue
        print(f"  >>> 现在断开第 {siid} 路 …", end="", flush=True)
        try:
            client.set_prop(siid, False)
            import time as _t

            _t.sleep(4)
            client.set_prop(siid, True)
            print(" 已恢复")
        except Exception as exc:
            print(f" 失败：{exc}")
    print("\n映射记好后，右键对应方块 →「改插孔号」即可对上。")
    return 0


# ---------------------------------------------------------------- 图形界面

_UI_WATCHDOG_KEEP = []


def tile_combo_label(item: dict) -> str:
    """设置页下拉里这一路的写法：按钮名；有备注就写成「按钮名（备注）」。

    备注（note）和按钮名（name）是两件事：备注只记这个孔接了什么，
    按钮上显示的字另外改。两个不一样的时候把备注也带上，才认得出来。
    """
    siid = item.get("siid")
    name = str(item.get("name") or f"siid {siid}").strip()
    note = str(item.get("note") or "").strip()
    if note and note != name:
        return f"{name}（{note}）"
    return name


def _install_ui_watchdog(limit: float = 25.0) -> None:
    """界面线程卡死来自救：超过 limit 秒没心跳就落栈、退出，让守护服务重开面板。

    以前卡了只能自己去任务管理器结束任务，桌面上还留一块残影。
    这里用心跳判断：主线程的 QTimer 每 0.5 秒跳一次，后台线程发现跳不动了
    就把所有线程的栈写进 hang_stack.log（下次一眼能看出卡在哪），然后退出码 97
    结束进程——服务 5 秒内会拉起一个干净的面板。
    """
    try:
        from PyQt6.QtCore import QTimer as _QTimer
    except Exception:
        return
    import threading as _th

    beat = [0]
    timer = _QTimer()
    timer.setInterval(500)
    timer.timeout.connect(lambda: beat.__setitem__(0, beat[0] + 1))
    timer.start()
    _UI_WATCHDOG_KEEP.append(timer)

    def _watch():
        last = beat[0]
        still_since = time.time()
        while True:
            time.sleep(1.0)
            if beat[0] != last:
                last = beat[0]
                still_since = time.time()
                continue
            stuck = time.time() - still_since
            if stuck < limit:
                continue
            try:
                import faulthandler

                path = app_dir() / "hang_stack.log"
                if path.exists() and path.stat().st_size > 512 * 1024:
                    try:
                        path.unlink()
                    except OSError:
                        pass
                with open(path, "a", encoding="utf-8") as fh:
                    fh.write(
                        "\n===== %s 界面线程卡住 %.0f 秒 =====\n"
                        % (time.strftime("%Y-%m-%d %H:%M:%S"), stuck)
                    )
                    faulthandler.dump_traceback(file=fh, all_threads=True)
            except Exception:
                pass
            os._exit(97)

    _th.Thread(target=_watch, name="ui-watchdog", daemon=True).start()


def _single_instance():
    """同一登录会话里只允许一个面板。

    守护服务、HKCU 开机自启、手动双击三者会撞车：多开的实例互相覆盖
    config.json、托盘出现两个图标。用 Local 命名空间的互斥量当闸门——
    拿到返回句柄（不关，进程退出时系统自动释放），已有实例返回 False，
    出错返回 None（宁可多开，也别起不来）。
    """
    if os.name != "nt":
        return None
    try:
        import ctypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        h = k32.CreateMutexW(None, False, "Local\\MiStripPanel.SingleInstance")
        if not h:
            return None
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            k32.CloseHandle(h)
            return False
        return h
    except Exception:
        return None


def run_gui() -> int:
    from PyQt6.QtCore import (
        QAbstractNativeEventFilter,
        QEvent,
        QFileInfo,
        QPoint,
        QPointF,
        QRect,
        QRectF,
        QSettings,
        Qt,
        QThread,
        QTimer,
        pyqtSignal,
    )
    from PyQt6.QtGui import (
        QBrush,
        QColor,
        QCursor,
        QFont,
        QFontMetrics,
        QGuiApplication,
        QIcon,
        QLinearGradient,
        QPainter,
        QPainterPath,
        QPen,
        QPixmap,
    )
    from PyQt6.QtWidgets import (
        QApplication,
        QFileIconProvider,
        QFrame,
        QGraphicsDropShadowEffect,
        QHBoxLayout,
        QInputDialog,
        QLabel,
        QLineEdit,
        QMenu,
        QPushButton,
        QScrollArea,
        QStackedWidget,
        QSystemTrayIcon,
        QVBoxLayout,
        QWidget,
    )

    cfg = load_config()
    if not os.environ.get("MISTRIP_MULTI") and _single_instance() is False:
        return 0
    tiles = [t for t in cfg.get("tiles", []) if isinstance(t, dict) and t.get("siid")]

    def repolish(widget):
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()

    def _tile_label(name, shape):
        """按钮文字：默认原名，字太大放不下时按空格折行。"""
        return str(name)

    def make_tray_icon() -> "QIcon":
        # 优先用打包进来的真图标，找不到才退回程序画的方块
        roots = [app_dir()]
        bundle = getattr(sys, "_MEIPASS", None)
        if bundle:
            roots.append(Path(bundle))
        for root in roots:
            # ico 里带 16/24/32/48… 多档尺寸，托盘小图比缩放 PNG 更清晰
            for name in ("app.ico", "app_icon_256.png"):
                path = root / name
                if path.exists():
                    icon = QIcon(str(path))
                    if not icon.isNull():
                        return icon
        pixmap = QPixmap(64, 64)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#2f7cf6"))
        painter.drawRoundedRect(6, 6, 52, 52, 14, 14)
        painter.setBrush(QColor("#ffffff"))
        painter.drawRoundedRect(21, 21, 22, 22, 6, 6)
        painter.end()
        return QIcon(pixmap)

    class Poller(QThread):
        states_ready = pyqtSignal(dict)
        failed = pyqtSignal(str)

        def __init__(self, client, siids, interval, parent=None):
            super().__init__(parent)
            self.client = client
            self.siids = list(siids)
            self.interval = max(3.0, float(interval))
            self._alive = True
            self.request_now = False

        def stop(self):
            self._alive = False

        def run(self):
            while self._alive:
                try:
                    snapshot = self.client.get_props(self.siids)
                    if self._alive:
                        self.states_ready.emit(snapshot)
                except Exception as exc:
                    if self._alive:
                        self.failed.emit(str(exc))
                waited = 0.0
                while self._alive and waited < self.interval:
                    if self.request_now:
                        self.request_now = False
                        break
                    self.msleep(120)
                    waited += 0.12

    class _AccountProbe(QThread):
        """拿账号去读一次设备清单，放到线程里，设置窗不跟着卡。"""

        done = pyqtSignal(object, str)

        def __init__(self, user_id, pass_token, parent=None):
            super().__init__(parent)
            self.user_id = str(user_id or "").strip()
            self.pass_token = str(pass_token or "").strip()

        def run(self):
            try:
                from cloud import MiCloudClient

                client = MiCloudClient(self.user_id, self.pass_token, "")
                items = client.device_list()
                self.done.emit(items, "")
            except Exception as exc:
                self.done.emit([], f"{exc.__class__.__name__}: {exc}")

    class _PollTest(QThread):
        """轮询测试：一路接一路地断/通，用眼睛认哪根线插在哪个孔上。

        每个口都做一次「反向脉冲」：原来是开的就断 2 秒再恢复，
        原来是关的就通 2 秒再断回去。所以不管现在什么状态，都看得到变化。
        """

        progress = pyqtSignal(int, int, str)  # 第几个 / 共几个 / 这路的名字
        done = pyqtSignal(str)  # 结束语或者错误

        def __init__(self, client, targets, states, dwell=2.0, parent=None):
            super().__init__(parent)
            self.client = client
            self.targets = [(int(s), str(n)) for s, n in targets]
            self.states = {int(k): bool(v) for k, v in (states or {}).items()}
            self.dwell = max(0.6, float(dwell))
            self._alive = True

        def stop(self):
            self._alive = False

        def _hold(self, seconds):
            waited = 0.0
            while self._alive and waited < seconds:
                self.msleep(100)
                waited += 0.1
            return self._alive

        def run(self):
            total = len(self.targets)
            try:
                for index, (siid, name) in enumerate(self.targets, start=1):
                    if not self._alive:
                        self.done.emit("已停止")
                        return
                    self.progress.emit(index, total, name)
                    was_on = bool(self.states.get(siid, True))
                    self.client.set_prop(siid, not was_on)
                    if not self._hold(self.dwell):
                        self.done.emit("已停止")
                        return
                    self.client.set_prop(siid, was_on)
                    if not self._hold(max(0.8, self.dwell * 0.6)):
                        self.done.emit("已停止")
                        return
                self.done.emit("轮询结束")
            except Exception as exc:
                self.done.emit(f"{exc.__class__.__name__}: {exc}")

    class _ChannelProbe(QThread):
        """问云端这台设备到底有几路开关：逐个 siid 读 piid 1，值是真布尔才算一路。"""

        done = pyqtSignal(object, str)

        def __init__(self, client, limit=20, parent=None):
            super().__init__(parent)
            self.client = client
            self.limit = max(1, int(limit))

        def run(self):
            try:
                found = self.client.probe_switch_channels(self.limit)
                self.done.emit(list(found), "")
            except Exception as exc:
                self.done.emit([], f"{exc.__class__.__name__}: {exc}")

    def _parse_ratio(text, default=(3.0, 1.0)):
        """把 "16:9" / "3*1" / "3x1" / "3/1" 读成（宽, 高）。"""
        raw = str(text or "").strip().lower().replace("：", ":")
        for sep in (":", "*", "x", "/", "×"):
            if sep in raw:
                left, _, right = raw.partition(sep)
                try:
                    a = float(left.strip())
                    b = float(right.strip())
                except ValueError:
                    return default
                if a > 0 and b > 0:
                    return (min(a, 40.0), min(b, 40.0))
                return default
        try:
            a = float(raw)
            if a > 0:
                return (min(a, 40.0), 1.0)
        except ValueError:
            pass
        return default

    def _key_name(key):
        """单个键的可读名字，如 F9 / M / 1。"""
        try:
            from PyQt6.QtGui import QKeySequence as _KS

            return _KS(int(key)).toString(_KS.SequenceFormat.PortableText)
        except Exception:
            return ""

    class _GrabKeys(QLineEdit):
        """收组合键的输入框：自己记着按住了哪几个修饰键，三键、四键组合都能录进去。"""

        _MOD_BITS = (
            ("Ctrl", "ControlModifier"),
            ("Alt", "AltModifier"),
            ("Shift", "ShiftModifier"),
            ("Win", "MetaModifier"),
        )

        def __init__(self, text=""):
            super().__init__(text)
            self.setReadOnly(True)
            self.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.setPlaceholderText("在这里按组合键")
            self._held = Qt.KeyboardModifier.NoModifier

        def _combo(self, mods, key):
            parts = []
            for label, attr in self._MOD_BITS:
                if mods & getattr(Qt.KeyboardModifier, attr):
                    parts.append(label)
            name = _key_name(key)
            if name:
                parts.append(name)
            return "+".join(parts)

        def keyPressEvent(self, event):
            key = event.key()
            mods = event.modifiers()
            if key == Qt.Key.Key_Escape:
                win = self.window()
                if win is not None and hasattr(win, "reject"):
                    win.reject()
                event.accept()
                return
            if key in (
                Qt.Key.Key_Control,
                Qt.Key.Key_Shift,
                Qt.Key.Key_Alt,
                Qt.Key.Key_AltGr,
                Qt.Key.Key_Meta,
                Qt.Key.Key_unknown,
            ):
                # 只是按住修饰键，先记住，等真正的那个键按下来
                self._held = mods | self._held
                text = self._combo(self._held, 0)
                self.setText(f"{text} + …" if text else "按住 Ctrl / Alt / Shift / Win，再按一个键")
                event.accept()
                return
            allmods = mods | self._held
            if not (
                allmods
                & (
                    Qt.KeyboardModifier.ControlModifier
                    | Qt.KeyboardModifier.AltModifier
                    | Qt.KeyboardModifier.ShiftModifier
                    | Qt.KeyboardModifier.MetaModifier
                )
            ):
                # 单键会被面板全局吃掉，装了面板之后别的程序就按不出这个键
                self.setText("要带 Ctrl / Alt / Shift / Win 中的至少一个")
                event.accept()
                return
            self.setText(self._combo(allmods, key))
            event.accept()

        def keyReleaseEvent(self, event):
            key = event.key()
            mods = event.modifiers()
            flags = {
                Qt.Key.Key_Control: Qt.KeyboardModifier.ControlModifier,
                Qt.Key.Key_Shift: Qt.KeyboardModifier.ShiftModifier,
                Qt.Key.Key_Alt: Qt.KeyboardModifier.AltModifier,
                Qt.Key.Key_AltGr: Qt.KeyboardModifier.AltModifier,
                Qt.Key.Key_Meta: Qt.KeyboardModifier.MetaModifier,
            }
            flag = flags.get(key)
            self._held = (mods & ~flag) if flag is not None else mods
            event.accept()

    def _hk_log(text):
        """快捷键和钩子的运行记录，出问题时有据可查。"""
        try:
            path = app_dir() / "hotkey.log"
            if path.exists() and path.stat().st_size > 200 * 1024:
                path.write_text("", encoding="utf-8")
            line = "%s %s\n" % (time.strftime("%m-%d %H:%M:%S"), text)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line)
        except Exception:
            pass

    def _parse_hotkey(spec):
        """把 "Ctrl+Alt+M" 拆成 RegisterHotKey 要的 (修饰键, 虚拟键码)。"""
        mods = 0
        key = ""
        # 旧版可能存成了 "Ctrl+Alt+F9, Ctrl+Alt+F9" 这种多段序列，只认第一段
        spec = str(spec or "").split(",")[0]
        for part in spec.replace("+", " ").split():
            low = part.strip().lower()
            if not low:
                continue
            if low in ("ctrl", "control"):
                mods |= 0x0002
            elif low in ("alt", "option"):
                mods |= 0x0001
            elif low == "shift":
                mods |= 0x0004
            elif low in ("win", "meta", "super", "cmd"):
                mods |= 0x0008
            else:
                key = low
        if not key:
            return 0, 0
        if len(key) == 1 and key.isalnum():
            return mods, ord(key.upper())
        if key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
            return mods, 0x70 + int(key[1:]) - 1
        named = {
            "space": 0x20, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
            "enter": 0x0D, "return": 0x0D, "backspace": 0x08,
            "insert": 0x2D, "ins": 0x2D, "delete": 0x2E, "del": 0x2E,
            "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
            "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
            "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD,
            "\\": 0xDC, ";": 0xBA, "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF,
        }
        return mods, named.get(key, 0)

    class _HotkeyFilter(QAbstractNativeEventFilter):
        """WM_HOTKEY 只发给注册时的那个窗口，别的消息一概放行。"""

        def __init__(self, on_hit, hwnd):
            super().__init__()
            self.on_hit = on_hit
            self.hwnd = int(hwnd or 0)

        def nativeEventFilter(self, event_type, message):
            try:
                name = bytes(event_type).decode("utf-8", "ignore")
            except Exception:
                name = str(event_type)
            if name in ("windows_generic_MSG", "windows_dispatcher_MSG"):
                try:
                    import ctypes
                    from ctypes import wintypes

                    msg = ctypes.cast(int(message), ctypes.POINTER(wintypes.MSG)).contents
                    if msg.message == 0x0312 and int(msg.hwnd or 0) == self.hwnd:
                        self.on_hit()
                        return True, 0
                except Exception:
                    pass
            return False, 0

    _TILE_MOVES = {
        Qt.Key.Key_Left: (-1, 0),
        Qt.Key.Key_Right: (1, 0),
        Qt.Key.Key_Up: (0, -1),
        Qt.Key.Key_Down: (0, 1),
    }

    class Tile(QPushButton):
        """等大方块：拖得动，松手吸附到格子；没拖动才算点击开关。"""

        activated = pyqtSignal(int)
        dropped = pyqtSignal(int, object)

        def __init__(self, siid, text, parent=None):
            super().__init__(text, parent)
            self.siid = siid
            self._press_global = None
            self._origin = None
            self._dragging = False
            self.setObjectName("tile")
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setProperty("on", "false")
            self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            self._radius = 8
            self._down = False
            # 单按钮文字样式：0 / "" 表示跟随全局
            self._font_px = 0
            self._font_family = ""
            self._font_color = ""
            self._vertical = False
            self._own = 1.0

        def set_own_scale(self, ratio: float):
            """这个按钮自己的倍率，字号也跟着一起变。"""
            try:
                self._own = max(0.4, min(2.5, float(ratio)))
            except (TypeError, ValueError):
                self._own = 1.0
            self.update()

        def set_vertical(self, vertical: bool):
            """竖向长方形时文字也一个字一行。"""
            self._vertical = bool(vertical)
            self.update()

        def set_radius(self, radius: int):
            """圆角半径由面板按这个按钮的形状算好塞进来。"""
            self._radius = max(2, int(radius))
            self.update()

        def set_text_style(self, size=None, family=None, color=None):
            """单个按钮的文字：字号 / 字体 / 颜色，空值表示跟随主题。"""
            try:
                self._font_px = max(0, int(size or 0))
            except (TypeError, ValueError):
                self._font_px = 0
            self._font_family = str(family or "")
            self._font_color = str(color or "")
            self.update()

        def _alpha(self) -> float:
            cfg = getattr(self.window(), "cfg", {}) or {}
            try:
                value = float(cfg.get("button_opacity", 1.0))
            except (TypeError, ValueError):
                value = 1.0
            if not self.isEnabled():
                value *= 0.5
            return max(0.0, min(1.0, value))

        def paintEvent(self, event):
            """自己画：现代感的柔和渐变 + 细高光，圆角/圆形都跟着形状走。"""
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            alpha = self._alpha()
            on = str(self.property("on")).lower() == "true"
            down = self._down
            hover = self.underMouse() and not down
            cfg = getattr(self.window(), "cfg", {}) or {}
            theme = str(cfg.get("theme") or "fresh").lower()
            pal = THEMES.get(theme, THEMES["fresh"])
            fresh = theme != "steel"

            inset = 2.0 if not fresh else 1.5
            rect = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
            if down:
                # 现代风的按压反馈是"轻微缩小"，不是整块沉下去
                rect = rect.adjusted(1.0, 1.0, -1.0, -1.0)
            radius = min(self._radius, rect.width() / 2, rect.height() / 2)
            path = QPainterPath()
            path.addRoundedRect(rect, radius, radius)

            if on:
                stops = [(0.0, pal["on_stops"][0]), (0.55, pal["on_stops"][1]), (1.0, pal["on_stops"][2])]
            else:
                stops = [(0.0, pal["off_stops"][0]), (0.55, pal["off_stops"][1]), (1.0, pal["off_stops"][2])]
            light = pal["on_light"] if on else pal["off_light"]
            dark = pal["on_dark"] if on else pal["off_dark"]

            if hover:
                stops = [
                    (pos, tuple(min(255, channel + (14 if on else 8)) for channel in rgb))
                    for pos, rgb in stops
                ]
            if down:
                stops = [
                    (pos, tuple(int(channel * 0.94) for channel in rgb)) for pos, rgb in stops
                ]

            # 通电时先垫一圈柔和光晕，青春感的来源之一
            glow = pal.get("glow")
            if on and glow:
                painter.save()
                painter.setPen(QPen(QColor(glow[0], glow[1], glow[2], int(glow[3] * alpha)), 6))
                painter.drawPath(path)
                painter.restore()

            grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
            for pos, (red, green, blue) in stops:
                grad.setColorAt(pos, QColor(red, green, blue, int(255 * alpha)))
            painter.fillPath(path, QBrush(grad))

            # 上亮下暗的细边：用裁剪把整圈描边切成两半，圆角永远跟着形状走
            top_half = rect.adjusted(0, 0, 0, -rect.height() / 2)
            bottom_half = rect.adjusted(0, rect.height() / 2, 0, 0)
            if down:
                top_half, bottom_half = bottom_half, top_half
            pen_width = 2 if not fresh else 1.6
            painter.save()
            painter.setClipPath(path)
            painter.setClipRect(top_half, Qt.ClipOperation.IntersectClip)
            painter.setPen(QPen(QColor(light[0], light[1], light[2], int(light[3] * alpha)), pen_width))
            painter.drawPath(path)
            painter.restore()
            painter.save()
            painter.setClipPath(path)
            painter.setClipRect(bottom_half, Qt.ClipOperation.IntersectClip)
            painter.setPen(QPen(QColor(dark[0], dark[1], dark[2], int(dark[3] * alpha)), pen_width))
            painter.drawPath(path)
            painter.restore()

            # 单个按钮可以指定文字颜色，没指定就跟着主题走
            if self._font_color:
                custom = QColor(self._font_color)
                color = custom if custom.isValid() else QColor(pal["on_text"] if on else pal["off_text"])
            elif on:
                color = QColor(pal["on_text"])
            else:
                color = QColor(pal["off_text"])
            if not self.isEnabled():
                color = QColor(pal["off_text"])
                color.setAlpha(int(color.alpha() * 0.6))
            color.setAlpha(int(color.alpha() * alpha))
            painter.setPen(color)
            # 字号太大时按按钮实际尺寸收一点，避免文字溢出边缘
            if self._font_family:
                font = QFont(self._font_family)
            else:
                font = QFont(self.font())
            if self._font_px > 0:
                # 自定义字号以面板缩放为基准，再乘按钮自己的倍率
                panel_scale = max(0.2, min(2.5, float(getattr(self.window(), "scale", 1.0))))
                px = max(5, int(round(self._font_px * panel_scale * self._own)))
                font.setPixelSize(px)
            else:
                px = font.pixelSize() if font.pixelSize() > 0 else max(6, int(font.pointSizeF()))
                px = max(5, int(round(px * self._own)))
            text_rect = QRectF(self.rect())

            if self._vertical:
                # 竖排：一个字一行，放不下就整体缩字号
                chars = [ch for ch in self.text() if not ch.isspace()]
                if not chars:
                    return
                px = min(px, int(rect.width()) - 6)
                px = max(6, px)
                font.setPixelSize(px)
                metrics = QFontMetrics(font)
                total = metrics.height() * len(chars)
                room = int(rect.height()) - 8
                if total > room > 10:
                    px = max(5, int(px * room / total))
                    font.setPixelSize(px)
                    metrics = QFontMetrics(font)
                    total = metrics.height() * len(chars)
                painter.setFont(font)
                top = text_rect.top() + (text_rect.height() - total) / 2
                step = float(metrics.height())
                for index, ch in enumerate(chars):
                    box = QRectF(
                        text_rect.left(), top + index * step, text_rect.width(), step
                    )
                    painter.drawText(box, Qt.AlignmentFlag.AlignCenter, ch)
                return

            px = min(px, int(rect.height()) - 4)
            if px > 0:
                font.setPixelSize(px)
            metrics = QFontMetrics(font)
            avail = int(rect.width()) - 10
            text_width = metrics.horizontalAdvance(self.text())
            if text_width > avail > 8:
                font.setPixelSize(max(5, int(px * avail / text_width)))
            painter.setFont(font)
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, self.text())

        def enterEvent(self, event):
            self.update()
            # 记下自己占的屏幕矩形，钩子线程据此确认鼠标真的压在按钮上
            win = self.window()
            if win is not None:
                cfg_now = getattr(win, "cfg", {}) or {}
                locked = bool(getattr(win, "_locked", False))
                if not locked and cfg_now.get("hover_activate", True) and not win.isActiveWindow():
                    win.activateWindow()
                win._hover_tile = self
                tl = self.mapToGlobal(self.rect().topLeft())
                win._hover_rect = (tl.x(), tl.y(), self.width(), self.height())
                # 固定位置时不挂键盘钩子，也不抢焦点
                win._hook_wanted = (not locked) and bool(cfg_now.get("hover_activate", True))
                win._hover_time = time.monotonic()
                if not locked:
                    win.setFocus(Qt.FocusReason.OtherFocusReason)
            super().enterEvent(event)

        def leaveEvent(self, event):
            self.update()
            win = self.window()
            if win is not None and getattr(win, "_hover_tile", None) is self:
                win._hover_tile = None
                win._hover_rect = None
                win._hook_wanted = False
            super().leaveEvent(event)

        def keyPressEvent(self, event):
            move = _TILE_MOVES.get(event.key())
            if move is not None:
                host = self.window()
                step = 10 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
                nudge = getattr(host, "nudge_tile", None)
                if nudge is not None and nudge(self.siid, move[0], move[1], step):
                    event.accept()
                    return
            super().keyPressEvent(event)

        def mousePressEvent(self, event):
            if event.button() == Qt.MouseButton.LeftButton:
                self._press_global = event.globalPosition().toPoint()
                self._origin = self.pos()
                self._dragging = False
                self._down = True
                # 锁定位置后按钮也不许挪，但点击仍然要能开关
                self._may_drag = not bool(getattr(self.window(), "_locked", False))
                self.update()
                self.raise_()
                event.accept()
                return
            super().mousePressEvent(event)

        def mouseMoveEvent(self, event):
            if self._press_global is None:
                super().mouseMoveEvent(event)
                return
            if not getattr(self, "_may_drag", True):
                event.accept()
                return
            delta = event.globalPosition().toPoint() - self._press_global
            if not self._dragging and delta.manhattanLength() > 5:
                self._dragging = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            if self._dragging:
                host = self.parentWidget()
                if host is not None:
                    target = self._origin + delta
                    target.setX(max(0, min(target.x(), host.width() - self.width())))
                    target.setY(max(0, min(target.y(), host.height() - self.height())))
                    self.move(target)
            event.accept()

        def mouseReleaseEvent(self, event):
            if self._press_global is not None and event.button() == Qt.MouseButton.LeftButton:
                was_dragging = self._dragging
                self._press_global = None
                self._dragging = False
                self._down = False
                self.update()
                self.setCursor(Qt.CursorShape.PointingHandCursor)
                if was_dragging:
                    self.dropped.emit(self.siid, self.pos())
                else:
                    self.activated.emit(self.siid)
                event.accept()
                return
            super().mouseReleaseEvent(event)

        def wheelEvent(self, event):
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                panel = self.window()
                if hasattr(panel, "zoom_by"):
                    panel.zoom_by(1 if event.angleDelta().y() > 0 else -1)
                event.accept()
                return
            super().wheelEvent(event)

    class _GridLines(QWidget):
        """拖动增减格子时铺在按钮上面的一层虚拟格子，松手就消失。"""

        def __init__(self, parent=None):
            super().__init__(parent)
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.cols = 3
            self.rows = 3
            self.cw = 60
            self.ch = 60
            self.gap = 6
            self.dark = True

        def update_grid(self, cols, rows, cw, ch, gap, dark=True):
            self.cols, self.rows = max(1, cols), max(1, rows)
            self.cw, self.ch, self.gap = max(4, cw), max(4, ch), max(0, gap)
            self.dark = bool(dark)
            self.update()

        def paintEvent(self, event):
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            if self.dark:
                line = QColor(255, 255, 255, 105)
                fill = QColor(255, 255, 255, 12)
            else:
                line = QColor(40, 52, 74, 105)
                fill = QColor(40, 52, 74, 10)
            pen = QPen(line, 1, Qt.PenStyle.DashLine)
            pen.setDashPattern([3, 3])
            painter.setPen(pen)
            painter.setBrush(QBrush(fill))
            step_x = self.cw + self.gap
            step_y = self.ch + self.gap
            for row in range(self.rows):
                for col in range(self.cols):
                    x = col * step_x
                    y = row * step_y
                    painter.drawRoundedRect(
                        QRectF(x + 0.5, y + 0.5, self.cw - 1, self.ch - 1), 8, 8
                    )

    class _Grip(QWidget):
        """右下角的三道斜纹，纯视觉提示：这里能拉着缩放。"""

        def paintEvent(self, event):
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QPen(QColor(172, 184, 200, 125), 1))
            right = self.width() - 3
            bottom = self.height() - 3
            for index in range(3):
                offset = 4 + index * 4
                painter.drawLine(right - offset, bottom, right, bottom - offset)

    from PyQt6.QtCore import QObject as _QObject

    class FileDropTarget(_QObject):
        """给任意控件挂上「把文件/程序/文件夹拖进来」的能力：拖入时描边高亮，松手交出路径。

        注意：回调里真正的改动要再抛一拍（QTimer.singleShot(0, ...)）去做。
        因为改完会重建设置页，正在处理拖放事件的控件一旦被拆掉就会崩。
        """

        @staticmethod
        def paths_from(mime):
            if mime is None or not mime.hasUrls():
                return []
            out = []
            for url in mime.urls():
                try:
                    if url.isLocalFile():
                        path = url.toLocalFile()
                        if path:
                            out.append(path)
                except Exception:  # noqa: BLE001
                    continue
            return out

        def __init__(self, widget, on_paths, hot_qss=""):
            super().__init__(widget)
            self.w = widget
            self.on_paths = on_paths
            self._hot_qss = hot_qss
            self._base_qss = widget.styleSheet()
            self._hot = False
            widget.setAcceptDrops(True)
            widget.installEventFilter(self)

        def _paint(self, hot):
            if hot == self._hot:
                return
            self._hot = hot
            try:
                sheet = self._base_qss
                if hot and self._hot_qss:
                    sheet = sheet + "\n" + self._hot_qss
                self.w.setStyleSheet(sheet)
            except RuntimeError:
                pass

        def eventFilter(self, obj, ev):
            if obj is not self.w:
                return False
            kind = ev.type()
            if kind == QEvent.Type.DragEnter:
                if self.paths_from(ev.mimeData()):
                    ev.setDropAction(Qt.DropAction.CopyAction)
                    ev.accept()
                    self._paint(True)
                else:
                    ev.ignore()
                return True
            if kind == QEvent.Type.DragMove:
                if self._hot:
                    ev.setDropAction(Qt.DropAction.CopyAction)
                    ev.accept()
                    return True
                return False
            if kind == QEvent.Type.DragLeave:
                self._paint(False)
                return True
            if kind == QEvent.Type.Drop:
                paths = self.paths_from(ev.mimeData())
                self._paint(False)
                if os.environ.get("MISTRIP_DEBUG"):
                    print("drop: paths=%r" % (paths,), flush=True)
                if paths:
                    ev.setDropAction(Qt.DropAction.CopyAction)
                    ev.accept()
                    try:
                        self.on_paths(paths)
                    except Exception:  # noqa: BLE001
                        pass
                return True
            return False

    class TaskbarPin(QWidget):
        """任务栏上的小按钮：key="panel" 是面板开关，其余 key 是某一路插孔的 siid。

        形状、倍率、顺序都由配置文件决定；点击行为和面板里的按钮一致。
        """

        SHAPE_RATIO = {
            "square": (1.0, 1.0),
            "round": (1.0, 1.0),
            "wide": (1.42, 1.0),
            "tall": (1.0, 1.34),
        }

        def __init__(
            self,
            panel,
            key,
            label,
            size_mul=1.0,
            shape="square",
            text="",
            row=1,
            span="queue",
            path="",
            side="right",
            icon="",
        ):
            super().__init__(None)
            self.panel = panel
            self.key = str(key)
            # key 只有三种：panel（面板入口）、link:N（自定义程序/文件夹快捷方式）、某一路的 siid
            self._kind = "panel" if self.key == "panel" else (
                "link" if self.key.startswith("link:") else "switch"
            )
            self.siid = int(self.key) if self._kind == "switch" else None
            # 快捷方式指向哪：程序、文档、文件夹都行
            self._path = str(path or "").strip()
            # 自己指定的图标（.ico/.png…），留空就用目标的系统图标
            self._icon_path = str(icon or "").strip()
            self._link_icon = None
            self._label = str(label or self.key)
            # 用户自己起的短标签，留空就按名字自动取一个字/数字
            self._text = str(text or "").strip()
            # 双行排布时这一颗摆在第几行
            self._row = 2 if int(row or 1) == 2 else 1
            # single = 自己站一整颗、贴在队尾；queue = 并进按钮那一排
            self._span = span if span in ("single", "queue") else "queue"
            # 快捷方式站插座按钮们的左边还是右边
            self._side = side if side in ("left", "right") else "right"
            self._hover = False
            self._pinned = True  # 只对 panel 这一项有意义：False = 面板被压到后面了
            self._on = False  # 只对插孔项有意义：这一路通没通电
            self._size_mul = max(0.6, min(1.6, float(size_mul or 1.0)))
            self._shape = shape if shape in self.SHAPE_RATIO else "square"
            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.Tool
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.WindowDoesNotAcceptFocus
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            if self._kind == "link":
                # 快捷方式这颗可以直接接收拖进来的程序/文件夹，拖上去就换目标
                self.setAcceptDrops(True)
            self.setToolTip(f"{self._label}（左键开关，右键设置）")
            self._pix = None
            roots = [Path(app_dir())]
            bundle = getattr(sys, "_MEIPASS", None)
            if bundle:
                roots.append(Path(bundle))
            for root in roots:
                for name in ("app_icon_256.png", "app.ico"):
                    path = root / name
                    if not path.exists():
                        continue
                    pix = QPixmap(str(path))
                    if not pix.isNull():
                        self._pix = pix
                        break
                if self._pix is not None:
                    break
            if self._kind == "link":
                self._load_link_icon()
                self.setToolTip(self._link_tip())
            self.resize(34, 34)

        def _load_link_icon(self):
            """取图标：自己指定的图片优先，否则按目标路径取系统图标。

            指向 .lnk/.url 时先解出真实目标再取图标，这样不会带系统那个小箭头。
            """
            self._link_icon = None
            custom = str(getattr(self, "_icon_path", "") or "").strip()
            if custom:
                try:
                    if os.path.exists(custom):
                        pm = QPixmap(custom)
                        if not pm.isNull():
                            self._link_icon = QIcon(pm)
                            return
                except Exception:
                    pass
            if not self._path:
                return
            target = self._path
            if os.path.splitext(target)[1].lower() in (".lnk", ".url"):
                resolved = _shortcut_target(target)
                if resolved:
                    target = resolved
            try:
                info = QFileInfo(target)
                icon = QFileIconProvider().icon(info)
                if icon is not None and not icon.isNull():
                    self._link_icon = icon
            except Exception:
                self._link_icon = None

        def _link_tip(self):
            if not self._path:
                return "还没选程序或文件夹：右键进设置，点「程序…」或「文件夹…」挑一个"
            if not os.path.exists(self._path):
                return f"{self._label}\n{self._path}\n（这个路径现在找不到了）"
            return f"{self._label}\n{self._path}\n左键打开，右键设置"

        def set_link_path(self, path):
            """设置里换了目标：立刻换图标、换提示，不用整颗重建。"""
            self._path = str(path or "").strip()
            self._load_link_icon()
            self.setToolTip(self._link_tip())
            self.update()

        def dragEnterEvent(self, event):
            if self._kind == "link" and FileDropTarget.paths_from(event.mimeData()):
                event.setDropAction(Qt.DropAction.CopyAction)
                event.accept()
                self._hover = True
                self.update()
            else:
                event.ignore()

        def dragLeaveEvent(self, event):
            self._hover = False
            self.update()

        def dropEvent(self, event):
            paths = FileDropTarget.paths_from(event.mimeData())
            self._hover = False
            self.update()
            if self._kind != "link" or not paths:
                event.ignore()
                return
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            key, path = self.key, paths[0]
            # 存盘会重建整排按钮，别在事件里当场把这一颗拆掉
            QTimer.singleShot(0, lambda: self.panel._set_link_path(key, path))

        def _short_label(self):
            if self._text:
                return self._text
            digits = "".join(ch for ch in self._label if ch.isdigit())
            if digits:
                return digits[:2]
            # 没编号的取一个字，任务栏上的位置就这么点
            if "总" in self._label:
                return "总"
            if "灯" in self._label:
                return "灯"
            return self._label[:2]

        def _label_lines(self, width=999.0):
            """名字拆成行：最多 3 行；窄按钮上单字只留一个字。"""
            label = self._short_label()
            lines = [ln.strip() for ln in str(label).replace("\r", "").split("\n")]
            lines = [ln for ln in lines if ln] or [str(label)]
            if len(lines) > 3:
                lines = lines[:3]
            if width < 46 and len(lines) == 1 and len(lines[0]) > 1:
                lines = [lines[0][0]]
            return lines

        def _draw_lines(self, painter, rect, px, color):
            """把名字按行居中画进 rect：字号先按行数压，再按最长一行压宽，绝不截字。"""
            lines = self._label_lines(rect.width())
            font = painter.font()
            font.setBold(True)
            font.setPixelSize(max(5, int(px)))
            if len(lines) > 1:
                font.setPixelSize(
                    max(5, min(int(px), int(rect.height() / (len(lines) * 0.98))))
                )
            fm = QFontMetrics(font)
            widest = max(fm.horizontalAdvance(ln) for ln in lines)
            avail = max(1, int(rect.width()) - 1)
            if widest > avail:
                font.setPixelSize(max(5, int(font.pixelSize() * avail / float(widest))))
                fm = QFontMetrics(font)
            painter.setFont(font)
            painter.setPen(QColor(color))
            line_h = float(fm.height())
            top = rect.center().y() - line_h * len(lines) / 2.0
            for idx, ln in enumerate(lines):
                painter.drawText(
                    QRectF(rect.left(), top + idx * line_h, rect.width(), line_h),
                    Qt.AlignmentFlag.AlignCenter,
                    ln,
                )

        def set_state(self, on):
            on = bool(on)
            if on != self._on:
                self._on = on
                self.update()

        def set_pinned(self, value):
            value = bool(value)
            if value != self._pinned:
                self._pinned = value
                self.update()

        def raise_pin(self):
            """任务栏自己是置顶窗口，得把自己顶到置顶组最上面才盖得住它。

            注意别改成「owner 指向任务栏」的写法：在 Start11 这类被接管的
            任务栏上，那样做会让小按钮直接看不见。要防止盖住全屏视频，
            由面板的 _foreground_fullscreen() 统一收起来。
            """
            if os.name != "nt":
                return
            try:
                import ctypes

                user32 = ctypes.WinDLL("user32")
                user32.SetWindowPos(
                    ctypes.c_void_p(int(self.winId())),
                    ctypes.c_void_p(-1),
                    0, 0, 0, 0,
                    0x0001 | 0x0002 | 0x0010,
                )
            except Exception:
                pass

        def paintEvent(self, event):
            # 一个任务栏小按钮画崩了，不该把整个程序带走
            try:
                self._paint(event)
            except Exception as exc:  # noqa: BLE001
                try:
                    import traceback

                    path = os.path.join(str(app_dir()), "taskbar_paint_err.txt")
                    with open(path, "a", encoding="utf-8") as fh:
                        fh.write(repr(exc) + "\n" + traceback.format_exc() + "\n")
                except Exception:
                    pass

        def _paint(self, event):
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            w, h = self.width(), self.height()
            if w <= 2 or h <= 2:
                return
            if self._hover:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, 46))
                painter.drawRoundedRect(0, 0, w, h, min(w, h) * 0.3, min(w, h) * 0.3)

            if self._kind == "link":
                # 自定义快捷方式：有目标就画目标的系统图标，没目标画一个「＋」等你来设
                tb = self.panel.cfg.get("taskbar") or {}
                theme_key = str(tb.get("theme") or "").strip() or self.panel._theme()
                pal = THEMES.get(theme_key, THEMES["fresh"])
                accent = pal.get("glow") or (58, 200, 180, 230)
                if self._link_icon is not None:
                    # 自己起过名字就「图标在上、名字在下」，名字按行居中
                    has_text = bool(self._text) and min(w, h) >= 36
                    side = max(10, int(min(w, h) * (0.50 if has_text else 0.84)))
                    dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
                    pix = self._link_icon.pixmap(
                        int(round(side * dpr)), int(round(side * dpr))
                    )
                    if not pix.isNull():
                        if has_text:
                            top = max(1, int(h * 0.04))
                            painter.drawPixmap((w - side) // 2, top, side, side, pix)
                            text_px = max(5, int(min(w, h) * 0.26))
                            self._draw_lines(
                                painter,
                                QRectF(
                                    0.5,
                                    top + side,
                                    float(w) - 1.0,
                                    float(max(6, h - top - side - 1)),
                                ),
                                text_px,
                                pal.get("on_text" if self._on else "off_text")
                                or "#FFFFFF",
                            )
                        else:
                            painter.drawPixmap(
                                (w - side) // 2, (h - side) // 2, side, side, pix
                            )
                        return
                side = max(12, int(min(w, h) * 0.72))
                x = (w - side) // 2
                y = (h - side) // 2
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(
                    QColor(accent[0], accent[1], accent[2], 70 if self._hover else 46)
                )
                painter.drawRoundedRect(x, y, side, side, side * 0.28, side * 0.28)
                painter.setPen(
                    QPen(
                        QColor(accent[0], accent[1], accent[2], 235),
                        max(1.4, side * 0.09),
                    )
                )
                half = side * 0.26
                cx, cy = x + side / 2.0, y + side / 2.0
                painter.drawLine(QPointF(cx - half, cy), QPointF(cx + half, cy))
                painter.drawLine(QPointF(cx, cy - half), QPointF(cx, cy + half))
                return

            if self.siid is None:
                # 「面板」这一项画程序图标，面板沉底时压暗
                side = max(10, int(min(w, h) * 0.8))
                x = (w - side) // 2
                y = (h - side) // 2
                if self._pix is not None:
                    scaled = self._pix.scaled(
                        side,
                        side,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    painter.setOpacity(1.0 if self._pinned else 0.42)
                    painter.drawPixmap(x, y, scaled)
                    painter.setOpacity(1.0)
                else:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(47, 124, 246, 255 if self._pinned else 110))
                    painter.drawRoundedRect(x, y, side, side, side * 0.24, side * 0.24)
                if not self._pinned:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(158, 166, 178, 230))
                    painter.drawEllipse(w - 8, h - 8, 4, 4)
                return

            tb = self.panel.cfg.get("taskbar") or {}
            theme_key = str(tb.get("theme") or "").strip() or self.panel._theme()
            pal = THEMES.get(theme_key, THEMES["fresh"])
            # 主题里给的是三段渐变（on_stops / off_stops），小按钮取中间那一档的实色
            stops = pal.get("on_stops" if self._on else "off_stops") or [(120, 130, 145)]
            fill = stops[min(1, len(stops) - 1)]
            text = pal.get("on_text" if self._on else "off_text") or "#FFFFFF"
            border = pal.get("card_border") or (200, 205, 215)
            margin = 2.5
            box = QRectF(margin, margin, w - margin * 2, h - margin * 2)
            radius = box.height() / 2 if self._shape == "round" else min(box.width(), box.height()) * 0.28
            # 通电时描一圈主题色亮边，断电是普通细边：深色主题下也能一眼看出状态
            edge = QColor(border[0], border[1], border[2], 150)
            edge_w = 1.0
            glow = pal.get("glow")
            if self._on and glow:
                edge = QColor(glow[0], glow[1], glow[2], 235)
                edge_w = 2.0
            try:
                alpha = int(tb.get("opacity", 100) or 100)
            except Exception:
                alpha = 100
            alpha = max(20, min(100, alpha))
            painter.setOpacity(alpha / 100.0)
            painter.setBrush(QColor(*fill))
            painter.setPen(QPen(edge, edge_w))
            painter.drawRoundedRect(box, radius, radius)

            try:
                base_px = float(tb.get("font_px") or 0)
            except Exception:
                base_px = 0.0
            if base_px > 0:
                scale = min(box.width(), box.height()) / 35.0
                px = int(round(base_px * max(0.6, scale)))
            else:
                px = int(min(box.width(), box.height()) * 0.46)
            px = max(6, min(px, int(box.height())))
            # 多行字按行居中、自动缩放，末尾不截字
            self._draw_lines(painter, box, px, text)
            painter.setOpacity(1.0)

        def enterEvent(self, event):
            self._hover = True
            self.update()
            super().enterEvent(event)

        def leaveEvent(self, event):
            self._hover = False
            self.update()
            super().leaveEvent(event)

        def mousePressEvent(self, event):
            if event.button() == Qt.MouseButton.LeftButton:
                if self._kind == "link":
                    self.panel._open_link(self.key)
                elif self.siid is None:
                    self.panel._hotkey_fired()
                else:
                    # 和面板里的按钮共用一条下发链路：乐观置位、忙碌锁、失败回滚
                    self.panel._toggle(int(self.siid))
                    QTimer.singleShot(600, self.panel._sync_taskbar)
                self.update()
                event.accept()
                return
            if event.button() == Qt.MouseButton.RightButton:
                if self._kind == "link":
                    self.panel._link_menu(self.key)
                else:
                    self.panel.open_settings()
                event.accept()
                return
            super().mousePressEvent(event)

    class Panel(QWidget):
        toggle_done = pyqtSignal(int, bool, bool, str)
        relogin_done = pyqtSignal(bool, str)
        hotkey_hit = pyqtSignal()
        nudge_hit = pyqtSignal(int, int, int)

        def __init__(self, config):
            super().__init__()
            self.cfg = config
            self._input_log = None
            if "--input-log" in sys.argv:
                _index = sys.argv.index("--input-log")
                if _index + 1 < len(sys.argv):
                    self._input_log = sys.argv[_index + 1]
            self.tile_list = [
                item
                for item in config.get("tiles", [])
                if isinstance(item, dict) and item.get("siid")
            ]
            # 自检进程用独立的名字，免得把自己挪动的临时位置写进用户真正的记录
            settings_name = (
                "MiStripPanel-selftest" if os.environ.get("MISTRIP_MULTI") else "MiStripPanel"
            )
            self.settings = QSettings("Doubao", settings_name)
            self._locked = str(
                config.get("locked", self.settings.value("locked", "false"))
            ).lower() in ("true", "1", "yes")
            # 位置变化后 400ms 落一次盘，别每挪一个像素就写文件
            self._pos_timer = QTimer(self)
            self._pos_timer.setSingleShot(True)
            self._pos_timer.setInterval(400)
            self._pos_timer.timeout.connect(self._flush_position)
            self.scale = float(config.get("scale", 1.0) or 1.0)
            self.client = make_client(config)
            self.state_map: dict[int, bool] = {}
            self.buttons: dict[int, QPushButton] = {}
            self._hover_tile = None
            self._hover_rect = None
            self._hover_time = 0.0
            self._hook_wanted = False
            self._hover_hook_ok = False
            self._hotkey_ok = False
            self._hk_stage = 0  # 0 隐藏 / 1 最上层 / 2 已取消置顶
            self.busy: set[int] = set()
            self._slots: dict[int, tuple[int, int]] = {}
            self._cols = 3
            self._drag_offset = None
            self._resize_edge = None
            self._resize_origin = None
            self._resize_base_scale = 1.0
            self._resize_base_size = None
            self._resize_base_cols = 3
            self._resize_base_rows = 3
            self._resize_unit_w = 60
            self._resize_unit_h = 60
            self._resize_applied = None
            self._poller = None
            self._moved = False
            self.toggle_done.connect(self._on_toggle_done)
            self.relogin_done.connect(self._on_relogin_done)
            self._build()
            self._setup_hotkey()
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            # 自己盯着鼠标在哪，不靠 Qt 的 enter/leave（那两个在置顶/激活时会抖）
            self._hover_timer = QTimer(self)
            self._hover_timer.setInterval(120)
            self._hover_timer.timeout.connect(self._hover_tick)
            self._hover_timer.start()
            # 任务栏按钮：贴在开始按钮右侧，任务栏一重建/移动就重新对位
            self._taskbar_pins = []
            self._geo_miss = 0
            self._taskbar_timer = QTimer(self)
            # 150ms 一次：点一下任务栏，任务栏会把自己顶到最上层把我们盖住，
            # 下一拍就把它顶回去，看起来不会「消失一会儿」
            self._taskbar_timer.setInterval(150)
            self._taskbar_timer.timeout.connect(self._sync_taskbar)
            self._taskbar_timer.start()
            # 兜底巡逻：偶尔有控件莫名成了顶层窗口（Windows 会给它套一条标题栏），
            # 在设置页上面一闪一闪；隔一会儿扫一遍，不是正经窗口就藏起来
            self._stray_timer = QTimer(self)
            self._stray_timer.setInterval(600)
            self._stray_timer.timeout.connect(self._stray_sweep)
            self._stray_timer.start()
            QTimer.singleShot(700, self._rebuild_taskbar)

        # ---------------- 界面构建
        def _title_px(self) -> int:
            """标题字号跟着画布实际宽度走：面板变窄标题立刻变小，不会显得突兀。"""
            host = getattr(self, "grid_host", None)
            width = host.width() if host is not None and host.width() > 40 else 0
            if not width:
                cols, cw, _ch, gap = self._metrics()
                width = max(40, cols * (cw + gap) - gap)
            return max(9, min(18, int(round(width / 22.0))))

        def _theme(self) -> str:
            name = str(self.cfg.get("theme") or "fresh").lower()
            return name if name in THEMES else "fresh"

        def _qss(self) -> str:
            """背景和按钮的透明度各自独立，文字保持清晰不跟着变淡。"""
            bg = int(round(255 * max(0.0, min(1.0, float(self.cfg.get("background_opacity", 0.95))))))
            base_font = float(self.cfg.get("font_size", 11) or 11)
            tile_font = max(5, int(round(base_font * float(self.scale))))
            title_font = self._title_px()
            pal = THEMES[self._theme()]
            c1, c2, c3 = pal["card_stops"]
            border_alpha = min(pal["card_border_alpha"], bg)
            menu_bg = pal["menu_bg"]
            menu_fg = pal["menu_fg"]
            menu_border = pal["menu_border"]
            accent = pal["menu_accent"]
            return f"""
    #card {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 rgba({c1[0]}, {c1[1]}, {c1[2]}, {bg}),
            stop:0.55 rgba({c2[0]}, {c2[1]}, {c2[2]}, {bg}),
            stop:1 rgba({c3[0]}, {c3[1]}, {c3[2]}, {bg}));
        border: 1px solid rgba({pal["card_border"][0]}, {pal["card_border"][1]}, {pal["card_border"][2]}, {border_alpha});
        border-radius: {pal["card_radius"]}px;
    }}
    #title {{ color: {pal["title"]}; font-size: {title_font}px; font-weight: 700; }}
    #dot {{ color: {pal["dot_idle"]}; font-size: 15px; }}
    #dot[online="true"] {{ color: #22c55e; }}
    #dot[online="false"] {{ color: #ef4444; }}
    #hint {{ color: {pal["hint"]}; font-size: 11px; }}
    QPushButton#tile {{
        background: transparent;
        border: none;
        font-size: {tile_font}px;
        font-weight: 700;
        padding: 1px;
    }}
    QMenu {{
        background: {menu_bg}; color: {menu_fg};
        border: 1px solid {menu_border}; border-radius: 10px;
        padding: 6px; font-size: 12px;
    }}
    QMenu::item {{ padding: 7px 24px; border-radius: 7px; }}
    QMenu::item:selected {{ background: {accent}; color: #ffffff; }}
    QMenu::separator {{ height: 1px; background: {menu_border}; margin: 4px 8px; }}
    """

        def _build(self):
            flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
            if self.cfg.get("always_on_top", True):
                flags |= Qt.WindowType.WindowStaysOnTopHint
            self.setWindowFlags(flags)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            # 不在按键状态也要收到 mouseMove，才能在边缘变出可拉伸的光标
            self.setMouseTracking(True)
            self.setWindowOpacity(1.0)
            self.setStyleSheet(self._qss())

            outer = QVBoxLayout(self)
            outer.setContentsMargins(14, 14, 14, 14)

            card = QFrame()
            card.setObjectName("card")
            outer.addWidget(card)

            shadow = QGraphicsDropShadowEffect(self)
            shadow.setBlurRadius(26)
            _sr, _sg, _sb, _sa = THEMES[self._theme()]["shadow"]
            shadow.setColor(QColor(_sr, _sg, _sb, _sa))
            shadow.setOffset(0, 6)
            card.setGraphicsEffect(shadow)
            self._shadow = shadow
            self._card = card
            card.setMouseTracking(True)
            card.installEventFilter(self)

            # 右下角握把，提示这里能拉着缩放
            grip = _Grip(card)
            grip.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            grip.resize(14, 14)
            grip.setVisible(not self._locked)
            self._grip = grip

            box = QVBoxLayout(card)
            box.setContentsMargins(14, 12, 14, 12)
            box.setSpacing(8)

            header_bar = QWidget()
            header_bar.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            header = QHBoxLayout(header_bar)
            header.setContentsMargins(0, 0, 0, 0)
            header.setSpacing(6)
            self._header_bar = header_bar
            self.title_label = QLabel(str(self.cfg.get("title") or "显示器电源"))
            self.title_label.setObjectName("title")
            self.dot = QLabel("●")
            self.dot.setObjectName("dot")
            self.dot.setProperty("online", "false")
            self.dot.setToolTip("未连接")
            header.addWidget(self.title_label)
            header.addStretch(1)
            header.addWidget(self.dot)
            box.addWidget(header_bar)

            line = QFrame()
            line.setFixedHeight(1)
            line.setStyleSheet("background: rgba(255,255,255,18); border: none;")
            box.addWidget(line)
            self._sep_line = line
            self._apply_header_visibility()

            if not self.tile_list:
                hint = QLabel(
                    "还没有配置插孔。\n"
                    "右键 → 打开配置目录，编辑 config.json 里的 tiles。"
                )
                hint.setObjectName("hint")
                hint.setWordWrap(True)
                box.addWidget(hint)
            else:
                self.grid_host = QWidget()
                self.grid_host.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
                self.grid_host.setMouseTracking(True)
                self.grid_host.installEventFilter(self)
                box.addWidget(self.grid_host)
                # 拖动增减格子时铺在按钮上面的一层虚拟格线
                self._grid_lines = _GridLines(self.grid_host)
                self._grid_lines.hide()
                self._layout_tiles()

            self._update_title_hint()
            self.setCursor(
                Qt.CursorShape.ArrowCursor
                if self._locked
                else Qt.CursorShape.SizeAllCursor
            )
            self.adjustSize()

        # ---------------- 瓦片布局
        def _metrics(self):
            """当前缩放下的 列数 / 格宽 / 格高 / 间距。"""
            grid = self.cfg.get("grid") or {}
            cols = max(1, int(grid.get("cols", 3) or 3))
            base_w = max(40, int(grid.get("cell_width", 76) or 76))
            base_h = max(28, int(grid.get("cell_height", 46) or 46))
            base_gap = max(0, int(grid.get("gap", 5) or 5))
            # 形状决定格子比例：方/圆是 1:1，长方形是 2:1（横向宽是高的两倍）
            shape = str(self.cfg.get("shape") or "square").lower()
            if shape == "rect":
                base_w = base_h * 2
            elif shape == "rect_v":
                base_w = max(28, base_h // 2)
            elif shape == "circle":
                base_h = base_w
            elif shape == "custom":
                base_w, base_h = self._custom_base()
            scale = max(0.2, min(2.5, float(self.scale)))
            cw = max(12, int(round(base_w * scale)))
            ch = max(10, int(round(base_h * scale)))
            gap = int(round(base_gap * scale)) if base_gap else 0
            return cols, cw, ch, gap

        SHAPE_BASE = {
            "square": (60, 60),
            "circle": (60, 60),
            "rect": (88, 44),
            "rect_v": (44, 88),
        }

        def _custom_base(self, ratio=None):
            """自定义 a:b 的基准尺寸：高度照 44，宽度按填的比例算。

            ratio 给某个按钮自己的比例，不给就用整体的。
            """
            a, b = _parse_ratio(ratio or self.cfg.get("custom_ratio") or "3:1")
            height = 44
            width = int(round(height * a / b))
            return max(18, min(420, width)), height

        def _cell_px(self, item):
            """按形状和这个按钮自己的倍率算出像素宽高和圆角。"""
            shape = str(
                (item.get("shape") if isinstance(item, dict) else None)
                or self.cfg.get("shape")
                or "square"
            ).lower()
            if shape == "custom":
                own_ratio = item.get("custom_ratio") if isinstance(item, dict) else None
                base_w, base_h = self._custom_base(own_ratio or self.cfg.get("custom_ratio"))
            else:
                base_w, base_h = self.SHAPE_BASE.get(shape, (60, 60))
            own = 1.0
            if isinstance(item, dict):
                try:
                    own = float(item.get("scale", 1.0) or 1.0)
                except (TypeError, ValueError):
                    own = 1.0
            own = max(0.4, min(2.5, own))
            scale = max(0.2, min(2.5, float(self.scale))) * own
            width = max(12, int(round(base_w * scale)))
            height = max(10, int(round(base_h * scale)))
            if shape == "circle":
                radius = width // 2
            else:
                factor = float(THEMES[self._theme()].get("radius_factor", 0.13))
                radius = max(5, int(round(min(width, height) * factor)))
            return width, height, radius

        @staticmethod
        def _size_of(item):
            try:
                width = max(1, int(item.get("w", 1)))
            except (TypeError, ValueError):
                width = 1
            try:
                height = max(1, int(item.get("h", 1)))
            except (TypeError, ValueError):
                height = 1
            return width, height

        @staticmethod
        def _cells(row, col, width, height):
            return [
                (r, c)
                for r in range(row, row + height)
                for c in range(col, col + width)
            ]

        def _visible_tiles(self):
            return [item for item in self.tile_list if not item.get("hidden")]

        def _assign_slots(self, cols):
            used = set()
            slots = {}
            pending = []
            for item in self._visible_tiles():
                key = int(item["siid"])
                row, col = item.get("row"), item.get("col")
                width, height = self._size_of(item)
                if (
                    isinstance(row, int)
                    and isinstance(col, int)
                    and row >= 0
                    and 0 <= col <= cols - width
                ):
                    cells = self._cells(row, col, width, height)
                    if all(cell not in used for cell in cells):
                        used.update(cells)
                        slots[key] = (row, col)
                        continue
                pending.append(item)

            for item in pending:
                key = int(item["siid"])
                width, height = self._size_of(item)
                placed = False
                for row in range(0, 60):
                    for col in range(0, cols - width + 1):
                        cells = self._cells(row, col, width, height)
                        if all(cell not in used for cell in cells):
                            used.update(cells)
                            slots[key] = (row, col)
                            placed = True
                            break
                    if placed:
                        break
            return slots

        def _layout_tiles(self):
            for button in self.buttons.values():
                button.setParent(None)
                button.deleteLater()
            self.buttons.clear()

            grid = self.cfg.get("grid") or {}
            cols, cw, ch, gap = self._metrics()
            self._cols = cols
            rows = max(1, int(grid.get("rows", 3) or 3))
            self._rows = rows
            # 画布大小只由"几乘几"决定，按钮在里面随便放
            canvas_w = cols * (cw + gap) - gap
            canvas_h = rows * (ch + gap) - gap
            unit = max(0.2, min(2.5, float(self.scale)))
            visible = self._visible_tiles()

            placed = {}
            for item in visible:
                key = int(item["siid"])
                width, height, radius = self._cell_px(item)
                wx, wy = item.get("x"), item.get("y")
                if isinstance(wx, (int, float)) and isinstance(wy, (int, float)):
                    px = int(round(float(wx) * unit))
                    py = int(round(float(wy) * unit))
                else:
                    # 老配置只有 row/col，第一次按格子换算成自由坐标
                    try:
                        row = int(item.get("row", 0))
                        col = int(item.get("col", 0))
                    except (TypeError, ValueError):
                        row, col = 0, 0
                    px, py = col * (cw + gap), row * (ch + gap)
                    item["x"] = round(px / unit, 2)
                    item["y"] = round(py / unit, 2)
                px = max(0, int(px))
                py = max(0, int(py))
                canvas_w = max(canvas_w, px + width)
                canvas_h = max(canvas_h, py + height)
                placed[key] = (px, py, width, height, radius)

            self.grid_host.setFixedSize(canvas_w, canvas_h)

            for item in visible:
                key = int(item["siid"])
                px, py, width, height, radius = placed[key]
                own_shape = str(item.get("shape") or self.cfg.get("shape") or "square").lower()
                tile = Tile(key, str(item.get("name") or f"第 {key} 路"))
                tile.setParent(self.grid_host)
                tile.setGeometry(px, py, width, height)
                tile.set_radius(radius)
                # 文字方向：单独设过就用设的，没设过就跟着形状（竖向长方形才竖排）
                direction = str(item.get("text_dir") or "").lower()
                if direction == "v":
                    tile.set_vertical(True)
                elif direction == "h":
                    tile.set_vertical(False)
                else:
                    tile.set_vertical(own_shape == "rect_v")
                tile.set_own_scale(float(item.get("scale", 1.0) or 1.0))
                tile.set_text_style(
                    item.get("font_size"), item.get("font_family"), item.get("font_color")
                )
                tile.activated.connect(self._toggle)
                tile.dropped.connect(self._on_drop)
                tile.customContextMenuRequested.connect(
                    lambda pos, k=key: self._tile_menu(k, pos)
                )
                # 面板已经显示时重建，新子控件默认是隐藏的，必须显式 show
                tile.show()
                self.buttons[key] = tile

            for siid, state in self.state_map.items():
                if siid in self.buttons:
                    self._paint(siid, state)
            self.adjustSize()
            self._place_grip()
            self._ensure_title_fit()

        def _find(self, siid):
            for item in self.tile_list:
                if int(item["siid"]) == siid:
                    return item
            return None

        def _auto_add_siids(self, siids):
            """把新认出来的路补成按钮，挑空位放下；格子不够就自动加行。

            按钮位置是自由坐标（x/y 按 unit 存），所以这里直接按像素矩形避让，
            比按行列取整更靠谱：用户自己拖过位、改过大小也不会撞在一起。
            """
            existing = {int(item["siid"]) for item in self.tile_list}
            need = [int(s) for s in siids if int(s) not in existing and int(s) > 0]
            if not need:
                return []
            tiles = self.cfg.setdefault("tiles", [])
            added = []
            for siid in need:
                # 新按钮的备注和按钮字先给成一样的（按钮名默认=备注），
                # 之后谁想单独改按钮字，改的只是 name，备注留在 note 里
                seed = f"第 {siid} 路"
                item = {"siid": siid, "note": seed, "name": seed}
                tiles.append(item)
                self.tile_list.append(item)  # 两边都是同一批 dict，界面立刻认得
                added.append(item)

            grid = self.cfg.setdefault("grid", {})
            cols, cw, ch, gap = self._metrics()
            unit = max(0.2, min(2.5, float(self.scale)))
            step_x = max(1, cw + gap)
            step_y = max(1, ch + gap)
            rows = max(1, int(grid.get("rows", 3) or 3))

            def rect_of(item, px, py):
                try:
                    width, height, _radius = self._cell_px(item)
                except Exception:
                    width, height = 1, 1
                return (px, py, max(1, int(width)), max(1, int(height)))

            taken = []
            for item in self.tile_list:
                if item in added:
                    continue
                x, y = item.get("x"), item.get("y")
                if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                    taken.append(rect_of(item, int(round(float(x) * unit)),
                                         int(round(float(y) * unit))))
                else:
                    row = int(item.get("row", 0) or 0)
                    col = int(item.get("col", 0) or 0)
                    taken.append(rect_of(item, col * step_x, row * step_y))

            def clash(box, other):
                bx, by, bw, bh = box
                ox, oy, ow, oh = other
                return (
                    bx < ox + ow - 1
                    and ox < bx + bw - 1
                    and by < oy + oh - 1
                    and oy < by + bh - 1
                )

            for item in added:
                spot = None
                for row in range(0, max(rows, 1) + 40):
                    for col in range(0, cols):
                        box = rect_of(item, col * step_x, row * step_y)
                        if not any(clash(box, other) for other in taken):
                            spot = box
                            break
                    if spot is not None:
                        break
                if spot is None:
                    row = max(rows, 1) + 1
                    spot = rect_of(item, 0, row * step_y)
                taken.append(spot)
                item["x"] = round(spot[0] / unit, 2)
                item["y"] = round(spot[1] / unit, 2)
                item.pop("row", None)
                item.pop("col", None)
                # 放到了第几行之外就把格子往长里加，别让按钮压在画布外面
                need_rows = (spot[1] + spot[3] + step_y - 1) // step_y
                if need_rows > rows:
                    rows = need_rows
                    grid["rows"] = rows
            save_config(self.cfg)
            self._layout_tiles()
            self._ensure_visible()
            # 设置页那个「选择按钮」下拉里也得立刻出现新加的一路
            cb = getattr(self, "_refresh_one_combo", None)
            if callable(cb):
                try:
                    cb()
                except Exception:
                    pass
            return [int(item["siid"]) for item in added]

        def _tile_menu(self, siid, pos):
            # 固定位置之后按钮上不再弹菜单：布局已经定稿，右键只保留误触的可能
            if self._locked:
                return
            menu = QMenu(self)
            menu.addAction("重命名…", lambda k=siid: self._rename(k))
            menu.addAction("改插孔号…", lambda k=siid: self._change_siid(k))
            menu.addAction("闪烁识别（断电 3 秒）", lambda k=siid: self._blink(k))
            menu.addAction("隐藏此按钮", lambda k=siid: self._hide_tile(k))

            # 单个按钮的形状 / 大小 / 文字，全部收进一个窗口
            menu.addAction("按钮样式", lambda k=siid: self._tile_text_dialog(k))
            menu.addAction("恢复默认样式", lambda k=siid: self._reset_tile_style(k))

            menu.addSeparator()
            for label, (dr, dc) in (
                ("上移", (-1, 0)),
                ("下移", (1, 0)),
                ("左移", (0, -1)),
                ("右移", (0, 1)),
            ):
                act = menu.addAction(label)
                act.triggered.connect(lambda _=False, k=siid, a=dr, b=dc: self._move(k, a, b))
            menu.addSeparator()
            menu.addAction("立即刷新", self._refresh_now)
            menu.addAction("退出", self._quit)
            button = self.buttons.get(siid)
            origin = button.mapToGlobal(pos) if button is not None else self.mapToGlobal(pos)
            self._popup_menu(menu, origin)

        def _rename(self, siid):
            item = self._find(siid)
            if item is None:
                return
            text, ok = self._ask_text("重命名", "按钮名称：", str(item.get("name") or ""))
            if not ok:
                return
            text = text.strip() or str(item.get("name") or f"第 {siid} 路")
            item["name"] = text
            save_config(self.cfg)
            button = self.buttons.get(siid)
            if button is not None:
                button.setText(text)
            cb = getattr(self, "_refresh_one_combo", None)
            if callable(cb):
                try:
                    cb()
                except Exception:
                    pass

        def _apply_remarks(self, pairs):
            """写备注：备注是「这个孔接的啥」，按钮上的字默认跟着备注走。

            只有单独改过按钮名的（按钮字已经和旧备注不一样）才各走各的：
            备注只存备注，按钮字不动。返回（改了几条, 几个按钮跟着改了字）。
            """
            changed = 0
            followed = 0
            for siid_now, raw in (pairs or {}).items():
                try:
                    siid_now = int(siid_now)
                except (TypeError, ValueError):
                    continue
                item = self._find(siid_now)
                if item is None:
                    continue
                text = str(raw or "").strip()
                old = str(item.get("note") or "")
                if text == old:
                    continue
                if text:
                    item["note"] = text
                else:
                    item.pop("note", None)
                name_now = str(item.get("name") or "")
                if name_now == "" or name_now == old:
                    if text:
                        item["name"] = text
                        followed += 1
                    else:
                        item["name"] = f"第 {siid_now} 路"
                changed += 1
            if changed:
                save_config(self.cfg)
                for siid_now in (pairs or {}):
                    try:
                        siid_now = int(siid_now)
                    except (TypeError, ValueError):
                        continue
                    item = self._find(siid_now)
                    button = self.buttons.get(siid_now)
                    if item is None or button is None:
                        continue
                    want = str(item.get("name") or f"第 {siid_now} 路")
                    if button.text() != want:
                        button.setText(want)
                if followed:
                    try:
                        self._ensure_title_fit()
                    except Exception:
                        pass
                cb = getattr(self, "_refresh_one_combo", None)
                if callable(cb):
                    try:
                        cb()
                    except Exception:
                        pass
                # 任务栏页每张卡后面的小字用的是备注，改完备注要跟着换
                refresh = getattr(self, "_taskbar_page_refresh", None)
                if callable(refresh):
                    try:
                        refresh()
                    except RuntimeError:
                        # 设置窗口已经关掉了，刷新回调成了野指针
                        self._taskbar_page_refresh = None
            return changed, followed

        def _hide_tile(self, siid):
            item = self._find(siid)
            if item is None:
                return
            item["hidden"] = True
            save_config(self.cfg)
            self._layout_tiles()
            self._refresh_visibility_ui()

        def _show_all_tiles(self):
            changed = False
            for item in self.tile_list:
                if item.get("hidden"):
                    item["hidden"] = False
                    changed = True
            if changed:
                save_config(self.cfg)
                self._layout_tiles()
                self._refresh_visibility_ui()

        def _refresh_visibility_ui(self):
            """显示/隐藏改完之后：任务栏、设置页下拉、任务栏页的行一起刷一遍。"""
            try:
                self._rebuild_taskbar()
            except Exception:
                pass
            for name in ("_refresh_one_combo", "_taskbar_page_refresh"):
                cb = getattr(self, name, None)
                if callable(cb):
                    try:
                        cb()
                    except Exception:
                        pass

        def _set_tile_listed(self, siid, listed):
            """设置页里列不列这一路：只管列表，不动面板上的按钮。"""
            item = self._find(siid)
            if item is None:
                return
            if listed:
                if not item.get("setting_hidden"):
                    return
                item.pop("setting_hidden", None)
            else:
                if item.get("setting_hidden"):
                    return
                item["setting_hidden"] = True
            save_config(self.cfg)
            for name in ("_refresh_one_combo", "_taskbar_page_refresh"):
                cb = getattr(self, name, None)
                if callable(cb):
                    try:
                        cb()
                    except Exception:
                        pass

        def _set_tile_visible(self, siid, visible):
            """显示/隐藏是整个程序的设置：面板、任务栏、设置页下拉一起跟着改。"""
            item = self._find(siid)
            if item is None:
                return
            if visible:
                if not item.get("hidden"):
                    return
                item.pop("hidden", None)
            else:
                if item.get("hidden"):
                    return
                item["hidden"] = True
            save_config(self.cfg)
            self._layout_tiles()
            self._ensure_visible()
            self._refresh_visibility_ui()

        def _change_siid(self, siid):
            item = self._find(siid)
            if item is None:
                return
            value, ok = self._ask_int(
                "改插孔号", "这一路对应插排的第几路（siid）：", int(item["siid"]), 1, 20
            )
            if not ok or value == int(item["siid"]):
                return
            used = {int(t["siid"]) for t in self.tile_list if t is not item}
            if value in used:
                print(f"第 {value} 路已经被别的按钮占用", file=sys.stderr)
                return
            item["siid"] = value
            save_config(self.cfg)
            self._rebuild()

        def _move(self, siid, drow, dcol):
            """方向键式的微调，一次挪一个格子，位置仍然存自由坐标。"""
            item = self._find(siid)
            if item is None:
                return
            _, cw, ch, gap = self._metrics()
            unit = max(0.2, min(2.5, float(self.scale)))
            step_x = (cw + gap) / unit
            step_y = (ch + gap) / unit
            x = float(item.get("x", 0) or 0) + dcol * step_x
            y = float(item.get("y", 0) or 0) + drow * step_y
            item["x"] = round(max(0.0, x), 2)
            item["y"] = round(max(0.0, y), 2)
            save_config(self.cfg)
            self._layout_tiles()

        def _on_drop(self, siid, pos):
            """拖到哪儿就放哪儿，随便摆在面板里任何位置。"""
            item = self._find(siid)
            if item is None:
                return
            unit = max(0.2, min(2.5, float(self.scale)))
            button = self.buttons.get(siid)
            width = button.width() if button is not None else int(60 * unit)
            height = button.height() if button is not None else int(60 * unit)
            host = self.grid_host
            x = max(0, min(int(pos.x()), max(0, host.width() - width)))
            y = max(0, min(int(pos.y()), max(0, host.height() - height)))
            item["x"] = round(x / unit, 2)
            item["y"] = round(y / unit, 2)
            # 顺手记一个近似的行列，方便看配置文件
            _, cw, ch, gap = self._metrics()
            item["row"] = int(y // max(1, ch + gap))
            item["col"] = int(x // max(1, cw + gap))
            save_config(self.cfg)
            self._layout_tiles()

        def nudge_tile(self, siid, dx, dy, step=1) -> bool:
            """方向键像素级微调；锁定位置之后一律不给动。"""
            if self._locked:
                return False
            item = self._find(siid)
            button = self.buttons.get(siid)
            host = getattr(self, "grid_host", None)
            if item is None or button is None or host is None:
                return False
            nx = max(
                0, min(button.x() + int(dx) * int(step), max(0, host.width() - button.width()))
            )
            ny = max(
                0, min(button.y() + int(dy) * int(step), max(0, host.height() - button.height()))
            )
            if (nx, ny) == (button.x(), button.y()):
                return True
            button.move(nx, ny)
            unit = max(0.2, min(2.5, float(self.scale)))
            item["x"] = round(nx / unit, 2)
            item["y"] = round(ny / unit, 2)
            _, cw, ch, gap = self._metrics()
            item["row"] = int(ny // max(1, ch + gap))
            item["col"] = int(nx // max(1, cw + gap))
            # 长按连发时不必每按一次都写盘，停手 400ms 再存
            timer = getattr(self, "_nudge_timer", None)
            if timer is None:
                timer = QTimer(self)
                timer.setSingleShot(True)
                timer.timeout.connect(lambda: save_config(self.cfg))
                self._nudge_timer = timer
            timer.start(400)
            return True

        def _rebuild(self):
            """先起新进程再退出，避免单文件 exe 解包目录被自己占住卡死。"""
            self._save_position()
            self._stop_poller()
            exe = sys.executable
            if getattr(sys, "frozen", False):
                cmd = [exe]
            else:
                cmd = [exe, str(Path(__file__).resolve())]
            try:
                subprocess.Popen(cmd, close_fds=True, cwd=str(app_dir()))
            except Exception as exc:
                self.dot.setToolTip(f"重启失败：{exc}")
                return
            from PyQt6.QtWidgets import QApplication as _App

            _App.quit()

        # ---------------- 数据
        def start(self):
            # 上次是从菜单里「隐藏面板」关掉的，重启后就别再自己跳出来
            self._restore_position()
            if not bool(self.cfg.get("panel_hidden")):
                self.show()
            if not self.tile_list:
                return
            self._poller = Poller(
                self.client,
                [int(item["siid"]) for item in self.tile_list],
                self.cfg.get("refresh_interval", 15),
                self,
            )
            self._poller.states_ready.connect(self._on_states)
            self._poller.failed.connect(self._on_failed)
            self._poller.start()

        def _stop_poller(self):
            if self._poller is not None:
                self._poller.stop()
                self._poller.wait(1500)
                self._poller = None

        def _on_states(self, snapshot):
            self._set_online(True)
            self.state_map.update({int(k): bool(v) for k, v in snapshot.items()})
            for siid, state in self.state_map.items():
                self._paint(siid, state)

        def _on_failed(self, message):
            self._set_online(False)
            self.dot.setToolTip(message[:300])
            # 同一条错误一分钟内只记一行，日志超过 256 KB 就翻页，别长成几十兆
            now = time.time()
            if message == getattr(self, "_last_err", "") and now - getattr(self, "_last_err_at", 0) < 60:
                return
            self._last_err = message
            self._last_err_at = now
            try:
                path = app_dir() / "panel_error.log"
                if path.exists() and path.stat().st_size > 256 * 1024:
                    old = app_dir() / "panel_error.old.log"
                    try:
                        if old.exists():
                            old.unlink()
                        path.rename(old)
                    except OSError:
                        pass
                with open(path, "a", encoding="utf-8") as fh:
                    fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {message}\n")
            except Exception:
                pass

        def _set_online(self, online: bool):
            self.dot.setProperty("online", "true" if online else "false")
            self.dot.setToolTip("已连接" if online else "连接失败")
            repolish(self.dot)

        def _paint(self, siid, on: bool):
            button = self.buttons.get(siid)
            if button is None:
                return
            button.setProperty("on", "true" if on else "false")
            repolish(button)

        def _toggle(self, siid):
            if siid in self.busy:
                return
            current = self.state_map.get(siid)
            target = not bool(current)
            self.busy.add(siid)
            button = self.buttons.get(siid)
            if button is not None:
                button.setEnabled(False)

            def work():
                ok, msg = True, ""
                try:
                    self.client.set_prop(siid, target)
                except Exception as exc:
                    ok, msg = False, str(exc)
                self.toggle_done.emit(siid, target, ok, msg)

            self._arm_busy_watchdog(siid)
            threading.Thread(target=work, daemon=True).start()

        def _arm_busy_watchdog(self, siid, timeout_ms=None):
            """按钮置灰是在等云端回话，但网络可能永远不回。

            超时就把这一路解锁、按回真值，别让一排按钮全哑掉只能重启。
            """
            from PyQt6.QtCore import QTimer as _Timer

            delay = int(timeout_ms or 15000)
            _Timer.singleShot(delay, lambda: self._busy_timeout(siid))

        def _busy_timeout(self, siid):
            if siid not in self.busy:
                return
            self.busy.discard(siid)
            button = self.buttons.get(siid)
            if button is not None:
                button.setEnabled(True)
            self._paint(siid, bool(self.state_map.get(siid)))
            self._set_online(False)
            self.dot.setToolTip("云端长时间无响应，按钮已自动解锁")

        def _blink(self, siid):
            """断电 3 秒再通电，用来肉眼确认这一路接的是哪台设备。"""
            if siid in self.busy:
                return
            import time as _time

            self.busy.add(siid)
            button = self.buttons.get(siid)
            if button is not None:
                button.setEnabled(False)
            self._paint(siid, False)

            def work():
                ok = True
                msg = ""
                try:
                    self.client.set_prop(siid, False)
                    _time.sleep(3.0)
                    self.client.set_prop(siid, True)
                except Exception as exc:
                    ok = False
                    msg = str(exc)
                self.toggle_done.emit(siid, True, ok, msg)

            self._arm_busy_watchdog(siid, 30000)
            threading.Thread(target=work, daemon=True).start()

        def _on_toggle_done(self, siid, target_on, ok, message):
            self.busy.discard(siid)
            button = self.buttons.get(siid)
            if button is not None:
                button.setEnabled(True)
            if ok:
                self.state_map[siid] = target_on
                self._paint(siid, target_on)
                self._set_online(True)
                # 云端下发到设备生效有延迟，过一会儿再拉一次真值校准
                from PyQt6.QtCore import QTimer as _Timer

                _Timer.singleShot(1200, self._refresh_now)
            else:
                self._paint(siid, bool(self.state_map.get(siid)))
                self._set_online(False)
                self.dot.setToolTip(message[:300])

        # ---------------- 位置
        @staticmethod
        def _on_any_screen(point) -> bool:
            for screen in QGuiApplication.screens():
                if screen.availableGeometry().contains(point):
                    return True
            return False

        def snap_bottom_right(self):
            """摆到主显示器右下角，留一点边距。"""
            screen = QGuiApplication.primaryScreen()
            if screen is None:
                return
            area = screen.availableGeometry()
            x = area.x() + area.width() - self.width() - 24
            y = area.y() + area.height() - self.height() - 40
            self.move(max(area.x(), x), max(area.y(), y))
            self._save_position()

        def _ensure_visible(self):
            """窗口被缩放或换显示器后，别让它整块跑到屏幕外面去。

            只要还有一块看得见（40×40 以上）就保持原坐标不动 ——
            用户摆好的位置不能被我们擅自往里挪几像素，否则每次升级都像"位置变了"。
            """
            geo = self.frameGeometry()
            for screen in QGuiApplication.screens():
                area = screen.availableGeometry()
                hit = area.intersected(geo)
                if hit.width() >= 40 and hit.height() >= 40:
                    return
            self.snap_bottom_right()

        # ---------------- 任务栏按钮
        def _taskbar_geom(self):
            """任务栏上「开始按钮右侧」那块地方的逻辑坐标；探测不到就返回 None。"""
            if os.name != "nt":
                return None
            try:
                import ctypes
                from ctypes import wintypes
            except Exception:
                return None
            try:
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
                user32.FindWindowW.restype = wintypes.HWND
                user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
                user32.GetWindowRect.restype = wintypes.BOOL
                user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
                user32.GetClassNameW.restype = ctypes.c_int

                tray = user32.FindWindowW("Shell_TrayWnd", None)
                if not tray:
                    return None
                rect = wintypes.RECT()
                if not user32.GetWindowRect(tray, ctypes.byref(rect)):
                    return None
                bar_w = rect.right - rect.left
                bar_h = rect.bottom - rect.top
                if bar_h < 24 or bar_w < 160:
                    return None  # 任务栏正在隐藏或重建，这一轮先不摆

                start_right = []
                squares = []

                def _cb(hwnd, _lp):
                    name = ctypes.create_unicode_buffer(80)
                    user32.GetClassNameW(hwnd, name, 80)
                    box = wintypes.RECT()
                    if not user32.GetWindowRect(hwnd, ctypes.byref(box)):
                        return True
                    cw, ch = box.right - box.left, box.bottom - box.top
                    if name.value in ("Start", "StartMenu", "Start11"):
                        start_right.append(box.right)
                    # 第三方开始菜单接管时类名不认识，就按「接近方形且靠最左」认
                    if ch >= bar_h * 0.7 and abs(cw - ch) <= max(14, int(ch * 0.6)):
                        squares.append((box.left, box.right))
                    return True

                CALLBACK = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
                user32.EnumChildWindows.argtypes = [wintypes.HWND, CALLBACK, wintypes.LPARAM]
                user32.EnumChildWindows(tray, CALLBACK(_cb), 0)

                if start_right:
                    right_px = max(start_right)
                elif squares:
                    right_px = min(squares, key=lambda item: item[0])[1]
                else:
                    right_px = rect.left + bar_h  # 最坏情况按一个方形按钮宽估

                dpr = 1.0
                scr = QGuiApplication.primaryScreen()
                if scr is not None:
                    dpr = float(scr.devicePixelRatio() or 1.0)
                side_px = max(18, bar_h - max(10, int(round(bar_h * 0.26))))
                gap_px = max(4, int(round(bar_h * 0.08)))
                x_start = int(round((right_px + gap_px) / dpr))
                y_top = int(round(rect.top / dpr))
                bar_log = max(20, int(round(bar_h / dpr)))
                side = max(16, int(round(side_px / dpr)))
                gap = max(3, int(round(gap_px / dpr)))
                return x_start, y_top, bar_log, side, gap
            except Exception:
                return None

        def _taskbar_candidates(self):
            """能摆到任务栏上的按钮：先是各路的开关，然后是面板入口。

            自定义快捷方式（link:N）是用户自己加的，不在候选里，见 _next_link_key()。
            """
            keys = []
            for item in self.tile_list:
                try:
                    keys.append(str(int(item.get("siid"))))
                except Exception:
                    continue
            keys.append("panel")
            return keys

        def _siid_item_hidden(self, key):
            """这一路在面板上被隐藏了吗？隐藏是全局设置，任务栏一起跟着。"""
            try:
                siid = int(str(key))
            except Exception:
                return False
            item = self._find(siid)
            return bool(item and item.get("hidden"))

        def _siid_setting_hidden(self, key):
            """这一路在设置页里被「不勾」了吗？

            只管设置里的列表（下拉、任务栏页），面板上的按钮照样显示。
            """
            try:
                siid = int(str(key))
            except Exception:
                return False
            item = self._find(siid)
            return bool(item and item.get("setting_hidden"))

        def _siid_gone(self, key):
            """面板上压根没有这一路了（比如识别错加进来的 siid 4）。"""
            try:
                siid = int(str(key))
            except Exception:
                return False
            return self._find(siid) is None

        @staticmethod
        def _is_link_key(key):
            return str(key).startswith("link:")

        def _next_link_key(self, items=None):
            """给新加快捷方式挑一个没被占用的 link:N。"""
            used = set()
            for raw in items if items is not None else self._taskbar_items():
                key = str(raw.get("key") or "")
                if not self._is_link_key(key):
                    continue
                try:
                    used.add(int(key.split(":", 1)[1]))
                except Exception:
                    continue
            n = 1
            while n in used:
                n += 1
            return "link:%d" % n

        def _link_raw(self, key):
            key = str(key)
            for raw in self._taskbar_items():
                if str(raw.get("key")) == key:
                    return raw
            return None

        def _link_show(self, key):
            """快捷方式设好目标就自动摆上任务栏，用户不用再回去勾一下。"""
            raw = self._link_raw(key)
            if raw is None:
                return
            raw["show"] = True
            self._taskbar_changed()

        def _taskbar_items(self):
            """任务栏按钮清单：顺序就是任务栏上从左到右的顺序。"""
            data = self.cfg.get("taskbar")
            if not isinstance(data, dict):
                data = {}
                self.cfg["taskbar"] = data
            raw_items = data.get("items")
            if not isinstance(raw_items, list):
                raw_items = []

            # 老配置里那顆「书桌」按钮改成第一颗自定义快捷方式，位置/大小/排布原样留着
            legacy_side = str(data.get("desk_side") or "right").strip().lower()
            if legacy_side not in ("left", "right"):
                legacy_side = "right"
            used_links = set()
            for raw in raw_items:
                if isinstance(raw, dict):
                    key = str(raw.get("key") or "")
                    if self._is_link_key(key):
                        try:
                            used_links.add(int(key.split(":", 1)[1]))
                        except Exception:
                            continue
            migrated = False
            for raw in raw_items:
                if not isinstance(raw, dict):
                    continue
                if str(raw.get("key")) != "desk":
                    continue
                n = 1
                while n in used_links:
                    n += 1
                used_links.add(n)
                raw["key"] = "link:%d" % n
                raw["path"] = str(raw.get("path") or "").strip()
                raw["side"] = legacy_side
                raw.pop("label", None)  # 原来叫「书桌」，现在按目标文件名走
                migrated = True
            if migrated:
                data.pop("desk_side", None)

            items = []
            seen = set()
            for raw in raw_items:
                if not isinstance(raw, dict):
                    continue
                key = str(raw.get("key") or "").strip()
                if not key or key in seen:
                    continue
                raw["key"] = key
                raw["show"] = bool(raw.get("show", True))
                try:
                    raw["size"] = max(0.6, min(1.6, float(raw.get("size") or 1.0)))
                except Exception:
                    raw["size"] = 1.0
                if raw.get("shape") not in ("square", "round", "wide", "tall"):
                    raw["shape"] = "square"
                try:
                    raw["row"] = 2 if int(raw.get("row") or 1) == 2 else 1
                except Exception:
                    raw["row"] = 1
                # 「单行 / 双行」：单行 = 自己站一整颗，双行 = 并进某一排排队
                raw["span"] = "single" if str(raw.get("span")) == "single" else "queue"
                # 快捷方式：记着它指向谁、站左边还是右边
                if self._is_link_key(key):
                    raw["path"] = str(raw.get("path") or "").strip()
                    raw["side"] = "left" if str(raw.get("side")) == "left" else "right"
                    # 自己换过的图标：文件还在就留着，删了就当没设过
                    icon_file = str(raw.get("icon") or "").strip()
                    if icon_file and os.path.exists(icon_file):
                        raw["icon"] = icon_file
                    else:
                        raw.pop("icon", None)
                # 自定义名字：留空就用面板上原来的名字；可以敲多行（最多 3 行）
                custom = str(raw.get("label") or "").strip()
                if custom:
                    cleaned = _clean_label(custom)
                    if cleaned:
                        raw["label"] = cleaned
                    else:
                        raw.pop("label", None)
                else:
                    raw.pop("label", None)
                    # 任务栏这颗上的字和面板按钮是两套：第一次给个一样的起点存下来，
                    # 之后面板上改名（重命名/备注）都不再动任务栏这颗
                    if key.isdigit():
                        seed = ""
                        for tile in self.tile_list:
                            try:
                                if int(tile.get("siid") or 0) == int(key):
                                    seed = str(tile.get("name") or "").strip()
                                    break
                            except Exception:
                                continue
                        if seed:
                            raw["label"] = _clean_label(seed) or seed
                            migrated = True
                seen.add(key)
                items.append(raw)

            # 面板上已经没有这一路了（识别错加进来的 siid 4 之类）：清单里也别留着
            items = [it for it in items if not self._siid_gone(it.get("key"))]
            candidates = self._taskbar_candidates()
            if not items:
                # 第一次用：先只摆「总开关」，免得一下占满开始按钮右边；其余在设置里自己勾
                default_key = "2" if "2" in candidates else (candidates[0] if candidates else "panel")
                for key in candidates:
                    items.append(
                        {
                            "key": key,
                            "show": key == default_key,
                            "size": 1.0,
                            "shape": "square",
                        }
                    )
            else:
                # 新加进来的一路：列出来但默认不上任务栏
                for key in candidates:
                    if key not in seen:
                        items.append(
                            {
                                "key": key,
                                "show": False,
                                "size": 1.0,
                                "shape": "square",
                                "row": 1,
                            }
                        )
            data["items"] = items
            if migrated:
                # 迁移只做一次：立刻落盘，别等下次改设置才写
                try:
                    save_config(self.cfg)
                except Exception:
                    pass
            return items

        def _taskbar_label(self, key):
            """任务栏按钮上用的名字：用户改过就用改过的，没改就用面板里的名字。"""
            key = str(key)
            for raw in (self.cfg.get("taskbar") or {}).get("items") or []:
                if not isinstance(raw, dict):
                    continue
                if str(raw.get("key")) == key:
                    custom = str(raw.get("label") or "").strip()
                    if custom:
                        return custom
                    break
            return self._taskbar_base_label(key)

        def _taskbar_base_label(self, key):
            if str(key) == "panel":
                return "面板入口"
            if self._is_link_key(key):
                raw = self._link_raw(key)
                path = str((raw or {}).get("path") or "").strip()
                if path:
                    name = os.path.basename(path.rstrip("\\/")) or path
                    stem = os.path.splitext(name)[0]
                    return stem or name
                return "快捷方式"
            try:
                siid = int(key)
            except Exception:
                return str(key)
            for item in self.tile_list:
                try:
                    if int(item.get("siid") or 0) == siid:
                        name = str(item.get("name") or "").strip()
                        if name:
                            return name
                except Exception:
                    continue
            return f"插孔 {siid}"

        def _rebuild_taskbar(self):
            """按配置重建任务栏上的小按钮：显示哪些、什么顺序、多大、什么形状。"""
            for pin in getattr(self, "_taskbar_pins", []) or []:
                try:
                    pin.hide()
                    pin.deleteLater()
                except Exception:
                    pass
            self._taskbar_pins = []
            want = str(self.cfg.get("taskbar_button", True)).lower() not in ("false", "0", "no")
            if want:
                for raw in self._taskbar_items():
                    if not bool(raw.get("show", True)):
                        continue
                    key = str(raw.get("key"))
                    # 面板上显示/隐藏是面板自己的事：任务栏照样按用户的勾选摆
                    try:
                        pin = TaskbarPin(
                            self,
                            key,
                            self._taskbar_label(key),
                            raw.get("size", 1.0),
                            raw.get("shape", "square"),
                            raw.get("label") or "",
                            raw.get("row", 1),
                            raw.get("span", "queue"),
                            raw.get("path") or "",
                            raw.get("side") or "right",
                            raw.get("icon") or "",
                        )
                    except Exception as exc:  # noqa: BLE001
                        print("taskbar pin fail %s: %r" % (key, exc), flush=True)
                        continue
                    self._taskbar_pins.append(pin)
            self._sync_taskbar()

        def _stray_sweep(self):
            """把意外变成顶层窗口的普通控件藏起来：它们会带一条系统标题栏，
            浮在设置页上面一闪一闪，看着像「有个小窗在疯狂闪烁」。"""
            from PyQt6.QtWidgets import (
                QApplication,
                QDialog,
                QFrame,
                QLabel,
                QMenu,
                QWidget,
            )

            allow = set()
            for obj in (
                self,
                getattr(self, "_settings_win", None),
                getattr(self, "_title_bar", None),
            ):
                if obj is not None:
                    allow.add(id(obj))
            for pin in getattr(self, "_taskbar_pins", []) or []:
                allow.add(id(pin))
            try:
                windows = list(QApplication.topLevelWidgets())
            except Exception:  # noqa: BLE001
                return
            for win in windows:
                try:
                    if id(win) in allow or not win.isVisible():
                        continue
                    if isinstance(win, (QDialog, QMenu)):
                        continue
                    kind = win.windowType()
                    if kind in (
                        Qt.WindowType.ToolTip,
                        Qt.WindowType.Popup,
                        Qt.WindowType.Tool,
                    ):
                        continue
                    if win.windowTitle():
                        continue
                    if isinstance(win, (QWidget, QFrame, QLabel)):
                        win.hide()
                except RuntimeError:
                    continue
                except Exception:  # noqa: BLE001
                    continue

        def _repaint_taskbar(self):
            for pin in getattr(self, "_taskbar_pins", []) or []:
                try:
                    pin.update()
                except RuntimeError:
                    pass

        def _taskbar_apply_labels(self):
            """名字改了：存盘、按新名字重做任务栏按钮，不碰设置页里的控件树。"""
            try:
                self.cfg.setdefault("taskbar", {})["items"] = self._taskbar_items()
                save_config(self.cfg)
                self._rebuild_taskbar()
                self._sync_pin_state()
            except Exception as exc:  # noqa: BLE001
                try:
                    with open(
                        os.path.join(str(app_dir()), "taskbar_name_err.txt"),
                        "a",
                        encoding="utf-8",
                    ) as fh:
                        fh.write(time.strftime("%Y-%m-%d %H:%M:%S") + "  " + repr(exc) + "\n")
                except Exception:
                    pass

        def _rename_dialog(self, key):
            """改名小窗：可以敲多行（最多 3 行、每行 6 个字），任务栏按钮上多行居中排。"""
            from PyQt6.QtGui import QTextCursor, QTextOption
            from PyQt6.QtWidgets import (
                QDialog,
                QHBoxLayout,
                QLabel,
                QPushButton,
                QTextEdit,
                QVBoxLayout,
            )

            key = str(key)
            raw = None
            for item in self._taskbar_items():
                if str(item.get("key")) == key:
                    raw = item
                    break
            if raw is None:
                return
            base_name = self._taskbar_base_label(key)
            cur = str(raw.get("label") or "")

            parent = getattr(self, "_settings_win", None)
            dlg = QDialog(parent)
            dlg.setWindowTitle("改名 · %s" % base_name)
            # 先设模态再设窗口标志，顺序反了置顶会被抹掉
            dlg.setWindowModality(Qt.WindowModality.ApplicationModal)
            dlg.setWindowFlags(
                Qt.WindowType.Dialog
                | Qt.WindowType.WindowTitleHint
                | Qt.WindowType.WindowCloseButtonHint
                | Qt.WindowType.WindowStaysOnTopHint
            )
            dlg.setStyleSheet(
                "QDialog{background:#1E2330;}"
                "QLabel{color:#98A2B6; font-size:11px; background:transparent;}"
                "QTextEdit{background:#2A3140; color:#E8ECF2;"
                "border:1px solid #3B4658; border-radius:8px;"
                "font-size:15px; padding:6px;"
                "selection-background-color:#2F7CF6; selection-color:#FFFFFF;}"
                "QPushButton{background:#2B3342; color:#DCE3EF;"
                "border:1px solid #3B4658; border-radius:6px;"
                "padding:5px 14px; font-size:12px;}"
                "QPushButton:hover{background:#354055;}"
                "QPushButton:default{background:#2F7CF6; border-color:#2F7CF6; color:#FFFFFF;}"
                "QPushButton:default:hover{background:#3C88F8;}"
            )
            lay = QVBoxLayout(dlg)
            lay.setContentsMargins(14, 12, 14, 12)
            lay.setSpacing(8)
            hint = QLabel(
                "最多 3 行、每行 6 个字，回车换行；任务栏按钮上会自动缩放并居中排", dlg
            )
            hint.setWordWrap(True)
            lay.addWidget(hint)

            edit = QTextEdit(dlg)
            edit.setAcceptRichText(False)
            edit.setPlainText(cur)
            edit.setPlaceholderText(base_name)
            edit.setFixedHeight(104)
            # 整块文本默认居中，敲进去就是居中的样子
            opt = edit.document().defaultTextOption()
            opt.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            edit.document().setDefaultTextOption(opt)
            lay.addWidget(edit)

            row = QHBoxLayout()
            clear_btn = QPushButton("用默认名字", dlg)
            cancel_btn = QPushButton("取消", dlg)
            ok_btn = QPushButton("确定", dlg)
            ok_btn.setDefault(True)
            row.addWidget(clear_btn)
            row.addStretch(1)
            row.addWidget(cancel_btn)
            row.addWidget(ok_btn)
            lay.addLayout(row)

            state = {"clear": False}
            clear_btn.clicked.connect(lambda: (state.__setitem__("clear", True), dlg.accept()))
            ok_btn.clicked.connect(dlg.accept)
            cancel_btn.clicked.connect(dlg.reject)

            dlg.resize(430, 248)
            try:
                if parent is not None and parent.isVisible():
                    geo = parent.frameGeometry()
                else:
                    geo = self.frameGeometry()
                dlg.move(
                    max(0, geo.center().x() - 215), max(0, geo.center().y() - 124)
                )
            except Exception:
                pass
            edit.setFocus()
            cursor = edit.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            edit.setTextCursor(cursor)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            text = "" if state["clear"] else _clean_label(edit.toPlainText())
            if text == base_name:
                text = ""
            if text == cur:
                return
            if text:
                raw["label"] = text
            else:
                raw.pop("label", None)
            self.cfg.setdefault("taskbar", {})["items"] = self._taskbar_items()
            save_config(self.cfg)
            # 这一下会重建设置页，等改名窗彻底关掉再做
            QTimer.singleShot(0, self._taskbar_changed)

        def _taskbar_changed(self):
            """任务栏页里改了任何一项：存盘、重建按钮、刷新行。"""
            self.cfg.setdefault("taskbar", {})["items"] = self._taskbar_items()
            save_config(self.cfg)
            self._rebuild_taskbar()
            refresh = getattr(self, "_taskbar_page_refresh", None)
            if callable(refresh):
                try:
                    refresh()
                except RuntimeError:
                    # 设置窗口已经关掉了，刷新回调成了野指针
                    self._taskbar_page_refresh = None

        def _foreground_fullscreen(self):
            """前台是不是铺满整块屏幕的窗口（全屏视频、全屏游戏）。

            任务栏小按钮只要压在任务栏上面就够了；碰到全屏播放就收起来，
            别跑到人家视频上面去。
            """
            if os.name != "nt":
                return False
            try:
                import ctypes
                from ctypes import wintypes

                class _MI(ctypes.Structure):
                    _fields_ = [
                        ("cbSize", wintypes.DWORD),
                        ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD),
                    ]

                u32 = ctypes.WinDLL("user32", use_last_error=True)
                hwnd = u32.GetForegroundWindow()
                if not hwnd:
                    return False
                pid = wintypes.DWORD()
                u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == os.getpid():
                    return False
                # 桌面、开始菜单、任务栏这些壳窗口也不是全屏视频：
                # 点一下桌面（或 Win+D 回桌面）会让 Progman 变成前台，
                # 它的矩形还盖着整块虚拟桌面，不排掉的话任务栏小按钮会全被收走
                cls_buf = ctypes.create_unicode_buffer(96)
                u32.GetClassNameW(hwnd, cls_buf, 96)
                shell_classes = {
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
                }
                if cls_buf.value in shell_classes:
                    return False
                u32.GetDesktopWindow.restype = ctypes.c_void_p
                u32.GetShellWindow.restype = ctypes.c_void_p
                if int(hwnd) in (
                    int(u32.GetDesktopWindow() or 0),
                    int(u32.GetShellWindow() or 0),
                ):
                    return False
                rect = wintypes.RECT()
                if not u32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    return False
                mon = u32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
                if not mon:
                    return False
                # 只有全屏窗口正好压在任务栏那块屏上才收按钮：
                # 别的屏（比如上面那台）在放全屏，任务栏上这些按钮照常摆着
                u32.FindWindowW.restype = ctypes.c_void_p
                tray = u32.FindWindowW("Shell_TrayWnd", None)
                if tray:
                    tray_mon = u32.MonitorFromWindow(ctypes.c_void_p(tray), 2)
                    if tray_mon and int(tray_mon) != int(mon):
                        return False
                info = _MI()
                info.cbSize = ctypes.sizeof(_MI)
                if not u32.GetMonitorInfoW(ctypes.c_void_p(mon), ctypes.byref(info)):
                    return False
                m = info.rcMonitor
                tol = 2
                # 必须「正好铺满这一块屏」才算全屏：比屏幕还大的窗口
                # （桌面、跨屏的无边框窗口、多屏拼起来的那种）不算
                return (
                    abs(rect.left - m.left) <= tol
                    and abs(rect.top - m.top) <= tol
                    and abs(rect.right - m.right) <= tol
                    and abs(rect.bottom - m.bottom) <= tol
                )
            except Exception:
                return False

        def _sync_taskbar(self):
            """经常对一次位：任务栏移动、换主题变高、被重启都跟得上。"""
            pins = getattr(self, "_taskbar_pins", None) or []
            want = str(self.cfg.get("taskbar_button", True)).lower() not in ("false", "0", "no")
            # 前台在放全屏视频/游戏：先把小按钮收起来，退出全屏再摆回来
            if pins and want and self._foreground_fullscreen():
                for pin in pins:
                    if pin.isVisible():
                        pin.hide()
                return
            geo = self._taskbar_geom() if (pins and want) else None
            if geo is None:
                # 点任务栏、Start11 重建任务栏的那一下，壳窗口会短暂量不到尺寸。
                # 这时候把按钮全藏起来，看起来就是「按钮消失一两秒又回来」，
                # 所以先按原样留着，连续量不到才真正收起来。
                self._geo_miss = int(getattr(self, "_geo_miss", 0)) + 1
                if self._geo_miss >= 10:
                    for pin in pins:
                        if pin.isVisible():
                            pin.hide()
                return
            self._geo_miss = 0
            x_start, y_top, bar_h, base_side, gap = geo
            tb = self.cfg.get("taskbar") or {}
            rows = 2 if int(tb.get("rows") or 1) == 2 else 1
            row_h = max(14, bar_h // rows)
            base = base_side if rows == 1 else max(12, (bar_h - 3) // 2)

            def place(pin, x, full=False):
                """把一颗按钮摆到 x，返回 (宽度, 排号)。full=按整条任务栏高度算。"""
                unit = base_side if full else base
                side = max(12, int(round(unit * pin._size_mul)))
                ratio_w, ratio_h = TaskbarPin.SHAPE_RATIO.get(pin._shape, (1.0, 1.0))
                w = max(10, int(round(side * ratio_w)))
                cap = (bar_h - 2) if full else (row_h - 2)
                h = max(10, min(cap, int(round(side * ratio_h))))
                row = 2 if (rows == 2 and getattr(pin, "_row", 1) == 2) else 1
                if full:
                    y = y_top + (bar_h - h) // 2
                else:
                    y = y_top + (row - 1) * row_h + (row_h - h) // 2
                if pin.geometry().getRect() != (x, y, w, h):
                    pin.setGeometry(x, y, w, h)
                if not pin.isVisible():
                    pin.show()
                pin.raise_pin()
                if pin.siid is not None:
                    pin.set_state(bool(self.state_map.get(int(pin.siid))))
                return w, row

            # 快捷方式可以点名站在开关们的左边还是右边（每颗各管各的）
            links_left = [
                p for p in pins
                if getattr(p, "_kind", "") == "link" and getattr(p, "_side", "right") == "left"
            ]
            links_right = [
                p for p in pins
                if getattr(p, "_kind", "") == "link" and getattr(p, "_side", "right") != "left"
            ]
            others = [p for p in pins if getattr(p, "_kind", "") != "link"]

            def is_solo(pin):
                return rows == 2 and getattr(pin, "_span", "queue") == "single"

            cursor = {1: x_start, 2: x_start}
            tail = x_start
            solo = []

            def queue(pin):
                row = 2 if (rows == 2 and getattr(pin, "_row", 1) == 2) else 1
                w, _row = place(pin, cursor[row])
                cursor[row] += w + gap
                return w

            # 1) 站在左边的快捷方式：先摆，后面所有按钮从它右边开始排
            for pin in links_left:
                if is_solo(pin):
                    w, _row = place(pin, x_start, full=True)
                    cursor[1] = cursor[2] = x_start + w + gap
                else:
                    queue(pin)
            tail = max(tail, cursor[1], cursor[2])

            # 2) 开关 / 面板入口照旧排队
            for pin in others:
                if is_solo(pin):
                    solo.append(pin)
                    continue
                queue(pin)
            tail = max(tail, cursor[1], cursor[2])

            # 3) 站在右边的快捷方式：排在队列尾巴上（还在"自己站一颗"的那几颗前面）
            for pin in links_right:
                if is_solo(pin):
                    solo.append(pin)
                    continue
                queue(pin)
                tail = max(tail, cursor[1], cursor[2])

            # 4) 单行的：按整条任务栏高度，一颗一颗往右站
            solo_x = tail
            for pin in solo:
                w, _row = place(pin, solo_x, full=True)
                solo_x += w + gap
            self._sync_pin_state()

        def _sync_pin_state(self):
            """面板那一项跟着前后层级变明暗；快捷方式始终按原样亮着。"""
            front = bool(self._is_topmost()) and not bool(getattr(self, "_hk_sunk", False))
            for pin in getattr(self, "_taskbar_pins", None) or []:
                try:
                    if getattr(pin, "_kind", "") == "link":
                        pin.set_pinned(True)
                    elif pin.siid is None:
                        pin.set_pinned(front)
                except Exception:
                    pass

        def _open_link(self, key):
            """点任务栏上的快捷方式：没设目标就先让人挑一个，设了就打开。"""
            raw = self._link_raw(key) or {}
            path = str(raw.get("path") or "").strip()
            if not path:
                self._choose_link_target(key)
                return
            if not os.path.exists(path):
                self._choose_link_target(key, missing=path)
                return
            try:
                if os.name == "nt":
                    os.startfile(path)  # noqa: S606
                else:
                    from PyQt6.QtCore import QUrl
                    from PyQt6.QtGui import QDesktopServices

                    QDesktopServices.openUrl(QUrl.fromLocalFile(path))
            except Exception as exc:  # noqa: BLE001
                print("快捷方式启动失败 %s: %r" % (path, exc), flush=True)

        def _link_menu(self, key):
            """右键快捷方式：就地换目标 / 清除 / 进设置。菜单独立顶层，免得被面板压住。"""
            menu = QMenu()
            menu.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            menu.addAction("打开", lambda: self._open_link(key))
            menu.addAction("选程序或文件…", lambda: self._choose_link_target(key, want="file"))
            menu.addAction("选文件夹…", lambda: self._choose_link_target(key, want="dir"))
            menu.addAction("换图标…", lambda: self._choose_link_icon(key))
            menu.addAction("用默认图标", lambda: self._clear_link_icon(key))
            menu.addSeparator()
            menu.addAction("改名…", lambda: self._rename_dialog(key))
            menu.addAction("用默认名字", lambda: self._reset_link_label(key))
            menu.addSeparator()
            menu.addAction("清除目标", lambda: self._clear_link(key))
            menu.addAction("到设置里调样式…", self.open_settings)
            menu.exec(QCursor.pos())

        def _reset_link_label(self, key):
            raw = self._link_raw(key)
            if raw is None or not raw.get("label"):
                return
            raw.pop("label", None)
            self._taskbar_changed()

        def _clear_link(self, key):
            raw = self._link_raw(key)
            if raw is None:
                return
            raw["path"] = ""
            raw.pop("label", None)
            raw.pop("icon", None)
            self._taskbar_changed()

        def _ask_link_path(self, want="file", missing="", title="", flt="", remember="link_dir"):
            """弹系统的文件/文件夹选择框，返回挑中的路径；取消了返回空串。

            必须用 Windows 自己的对话框：中文界面、左边有「桌面/下载/文档/此电脑」
            这些常用位置，还能直接粘路径。Qt 自带的那个是英文的、侧栏只有盘符。
            代价是原生对话框不是置顶窗，弹之前先把面板的置顶摘掉，选完再挂回去，
            否则会被置顶的面板压住看不见。
            """
            from PyQt6.QtWidgets import QApplication, QFileDialog

            anchor = getattr(self, "_settings_win", None)
            if anchor is None or not anchor.isVisible():
                anchor = self
            title = title or (
                "找不到这个路径，重新挑一个" if missing else "挑一个要放到任务栏上的目标"
            )
            start = os.path.dirname(missing) if missing else ""
            if not start:
                start = str(self.cfg.get(remember) or "")
            if start and not os.path.isdir(start):
                start = ""

            HWND_TOPMOST = (-1) & 0xFFFFFFFFFFFFFFFF
            HWND_NOTOPMOST = (-2) & 0xFFFFFFFFFFFFFFFF
            SWP = 0x0002 | 0x0001 | 0x0010  # NOMOVE | NOSIZE | NOACTIVATE
            user32 = None
            lowered = []
            if sys.platform == "win32":
                try:
                    import ctypes
                    from ctypes import wintypes

                    user32 = ctypes.WinDLL("user32", use_last_error=True)
                    # 必须声明 argtypes：否则 -2 会被当成 32 位整数传进去，
                    # 变成 0x00000000FFFFFFFE 这种假句柄，SetWindowPos 静默失败
                    user32.SetWindowPos.argtypes = [
                        wintypes.HWND,
                        wintypes.HWND,
                        ctypes.c_int,
                        ctypes.c_int,
                        ctypes.c_int,
                        ctypes.c_int,
                        ctypes.c_uint,
                    ]
                    user32.SetWindowPos.restype = wintypes.BOOL
                    for w in (self, anchor):
                        hwnd = int(w.winId())
                        if hwnd and user32.SetWindowPos(
                            hwnd, ctypes.c_void_p(HWND_NOTOPMOST), 0, 0, 0, 0, SWP
                        ):
                            lowered.append(hwnd)
                    QApplication.processEvents()
                except Exception:
                    user32 = None

            def _poke_native_dialog():
                """原生选择框不会自己抢前台，常被别的窗口压住看不见。
                后台起个小线程，等它建好（类名 #32770）就把它顶到最前面。"""

                def _work():
                    try:
                        import ctypes
                        from ctypes import wintypes

                        u32 = ctypes.WinDLL("user32", use_last_error=True)
                        u32.SetWindowPos.argtypes = [
                            wintypes.HWND,
                            wintypes.HWND,
                            ctypes.c_int,
                            ctypes.c_int,
                            ctypes.c_int,
                            ctypes.c_int,
                            ctypes.c_uint,
                        ]
                        u32.SetWindowPos.restype = wintypes.BOOL
                        own = os.getpid()
                        CB = ctypes.WINFUNCTYPE(
                            wintypes.BOOL, wintypes.HWND, wintypes.LPARAM
                        )
                        for _ in range(12):
                            time.sleep(0.25)
                            found = []

                            def _cb(hwnd, _lparam):
                                pid = wintypes.DWORD()
                                u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                                if pid.value != own:
                                    return True
                                buf = ctypes.create_unicode_buffer(64)
                                u32.GetClassNameW(hwnd, buf, 64)
                                if buf.value == "#32770":
                                    found.append(hwnd)
                                return True

                            u32.EnumWindows(CB(_cb), 0)
                            if found:
                                for hwnd in found:
                                    u32.SetWindowPos(
                                        hwnd,
                                        ctypes.c_void_p((-1) & 0xFFFFFFFFFFFFFFFF),
                                        0,
                                        0,
                                        0,
                                        0,
                                        SWP,
                                    )
                                    u32.SetForegroundWindow(hwnd)
                                return
                    except Exception:  # noqa: BLE001
                        return

                threading.Thread(target=_work, daemon=True).start()

            try:
                if user32 is not None:
                    _poke_native_dialog()
                if want == "dir":
                    path = QFileDialog.getExistingDirectory(
                        anchor, title, start, QFileDialog.Option.ShowDirsOnly
                    )
                else:
                    path, _ = QFileDialog.getOpenFileName(
                        anchor,
                        title,
                        start,
                        flt
                        or "程序 (*.exe *.bat *.cmd *.com *.msi *.lnk *.url);;所有文件 (*.*)",
                    )
            finally:
                if user32 is not None:
                    try:
                        import ctypes as _ct

                        for hwnd in lowered:
                            user32.SetWindowPos(
                                hwnd, _ct.c_void_p(HWND_TOPMOST), 0, 0, 0, 0, SWP
                            )
                        self.raise_()
                    except Exception:
                        pass
            path = str(path or "")
            if path:
                # 下次再挑就从这次挑的目录开始
                folder = path if os.path.isdir(path) else os.path.dirname(path)
                if folder and str(self.cfg.get(remember) or "") != folder:
                    self.cfg[remember] = folder
                    save_config(self.cfg)
            return path

        def _drop_link_paths(self, key, paths):
            """把拖到卡片上的东西设成这颗快捷方式的目标；多拖了几个就把多的加成新快捷方式。"""
            paths = [str(p).strip() for p in (paths or []) if str(p).strip()]
            if os.environ.get("MISTRIP_DEBUG"):
                print("drop-link: key=%s paths=%r" % (key, paths), flush=True)
            if not paths:
                return
            QTimer.singleShot(0, lambda: self._set_link_path(key, paths[0]))
            for extra in paths[1:]:
                QTimer.singleShot(0, lambda p=extra: self._add_taskbar_link(p))

        def _choose_link_target(self, key, want="file", missing=""):
            """挑一个程序/文件或文件夹，挑完就写到这颗快捷方式上。"""
            path = self._ask_link_path(want=want, missing=missing)
            if path:
                self._set_link_path(key, path)

        def _set_link_path(self, key, path):
            raw = self._link_raw(key)
            if raw is None:
                return
            path = str(path or "").strip()
            if not path:
                return
            raw["path"] = path
            raw["show"] = True
            raw.pop("label", None)
            self._taskbar_changed()
            for pin in getattr(self, "_taskbar_pins", None) or []:
                if getattr(pin, "key", "") == key:
                    pin.set_link_path(path)
                    break

        def _choose_link_icon(self, key):
            """给这颗快捷方式换一个自己的图标：文件夹也能换成任意 .ico/.png。"""
            path = self._ask_link_path(
                want="file",
                title="给这颗快捷方式挑个图标",
                flt="图标 (*.ico *.png *.bmp *.jpg *.jpeg);;所有文件 (*.*)",
                remember="icon_dir",
            )
            if not path:
                return
            self._set_link_icon(key, path)

        def _set_link_icon(self, key, path):
            raw = self._link_raw(key)
            if raw is None:
                return
            path = str(path or "").strip()
            if not path:
                return
            raw["icon"] = path
            self._taskbar_changed()

        def _clear_link_icon(self, key):
            raw = self._link_raw(key)
            if raw is None or not raw.get("icon"):
                return
            raw.pop("icon", None)
            self._taskbar_changed()

        def _add_taskbar_link(self, path=""):
            """加一颗新的快捷方式到任务栏：不传路径就先挑一个，取消就什么都不加。"""
            items = self._taskbar_items()
            if not str(path or "").strip():
                picked = self._ask_link_path()
                if not picked:
                    return
                path = picked
            shown_rows = [int(it.get("row") or 1) for it in items if it.get("show")]
            home_row = 2 if shown_rows.count(2) > shown_rows.count(1) else 1
            path = str(path).strip()
            self.cfg.setdefault("taskbar", {})["items"] = items + [
                {
                    "key": self._next_link_key(items),
                    "show": True,
                    "size": 1.0,
                    "shape": "square",
                    "row": home_row,
                    "span": "queue",
                    "path": path,
                    "side": "right",
                }
            ]
            self._taskbar_changed()

        def _remove_taskbar_link(self, key):
            """撤掉一颗快捷方式：只从任务栏清单里删，不动磁盘上的程序。"""
            key = str(key)
            items = [it for it in self._taskbar_items() if str(it.get("key")) != key]
            self.cfg.setdefault("taskbar", {})["items"] = items
            self._taskbar_changed()

        def _set_taskbar_button(self, value: bool):
            value = bool(value)
            self.cfg["taskbar_button"] = value
            save_config(self.cfg)
            self._rebuild_taskbar()
            self._sync_check("_settings_pin_cb", value)

        def _set_panel_hidden(self, hidden: bool):
            """从菜单里把面板收起来 / 叫回来，这个状态也跟着配置走，重启不反悔。"""
            hidden = bool(hidden)
            self.cfg["panel_hidden"] = hidden
            save_config(self.cfg)
            self._hk_stage = 0
            if hidden:
                self.hide()
            else:
                self.show()
                self._ensure_visible()
                try:
                    self.raise_()
                    self.activateWindow()
                except Exception:
                    pass
            self._sync_pin_state()

        def _restore_position(self):
            """先按 config.json 里记住的坐标摆回去，没有就退回注册表，都没有才去右下角。"""
            saved = None
            raw = self.cfg.get("pos")
            if isinstance(raw, (list, tuple)) and len(raw) == 2:
                try:
                    saved = QPoint(int(raw[0]), int(raw[1]))
                except (TypeError, ValueError):
                    saved = None
            if saved is None:
                saved = self.settings.value("pos")
            if saved is not None:
                try:
                    self.move(saved)
                    self._ensure_visible()
                    return
                except Exception:
                    pass
            # 第一次启动，位置放主显示器右下角
            self.snap_bottom_right()

        def _save_position(self, immediate=False):
            """位置同时记进注册表和 config.json，升级、重启、换 exe 都不会丢。"""
            point = self.pos()
            self.settings.setValue("pos", point)
            self.cfg["pos"] = [int(point.x()), int(point.y())]
            if immediate:
                self._flush_position()
            elif not self._pos_timer.isActive():
                self._pos_timer.start()

        def _flush_position(self):
            if getattr(self, "_editing_tile", None) is not None:
                # 按钮样式窗口还开着，这时落盘会把预览中的临时样式一起写进去
                self._pos_timer.start()
                return
            try:
                save_config(self.cfg)
            except Exception:
                pass

        def moveEvent(self, event):
            super().moveEvent(event)
            timer = getattr(self, "_pos_timer", None)
            if timer is not None and self.isVisible():
                self._save_position()

        # ---------------- 交互
        def wheelEvent(self, event):
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self.zoom_by(1 if event.angleDelta().y() > 0 else -1)
                event.accept()
                return
            super().wheelEvent(event)

        def enterEvent(self, event):
            # 鼠标移进面板就立刻拉一次，手机/物理按键改过的状态马上能反映出来
            if self._poller is not None:
                self._poller.request_now = True
            super().enterEvent(event)

        RESIZE_MARGIN = 12

        def _edge_at(self, pos):
            """鼠标是不是压在右边缘/下边缘/右下角上。

            判定以卡片外框为基准：卡片外面还有一圈透明边距，只按窗口尺寸算的话
            用户把鼠标放在卡片边上反而判不到，于是"拖边缘没反应"。
            """
            margin = max(6, min(self.RESIZE_MARGIN, self.width() // 10, self.height() // 10))
            card = getattr(self, "_card", None)
            if card is not None:
                geo = card.geometry()
                right_x = geo.right() + 3
                bottom_y = geo.bottom() + 3
            else:
                right_x = self.width() - 1
                bottom_y = self.height() - 1
            right = pos.x() >= right_x - margin
            bottom = pos.y() >= bottom_y - margin
            if right and bottom:
                return "br"
            if right:
                return "r"
            if bottom:
                return "b"
            return None

        def _trace(self, message: str):
            """临时诊断：把鼠标事件写到文件里，排查拖边缘没反应的问题。"""
            path = getattr(self, "_input_log", None)
            if not path:
                return
            try:
                with open(path, "a", encoding="utf-8") as handle:
                    handle.write(f"{time.strftime('%H:%M:%S')} {message}\n")
            except OSError:
                pass

        def _hover_cursor(self, edge):
            if edge == "br":
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            elif edge == "r":
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            elif edge == "b":
                self.setCursor(Qt.CursorShape.SizeVerCursor)
            else:
                self.unsetCursor()

        def _begin_resize(self, edge, global_pos):
            self._resize_edge = edge
            self._resize_origin = global_pos
            self._resize_base_scale = float(self.scale)
            self._resize_base_size = self.size()
            grid = self.cfg.get("grid") or {}
            self._resize_base_cols = max(1, int(grid.get("cols", 3) or 3))
            self._resize_base_rows = max(1, int(grid.get("rows", 3) or 3))
            _cols, cw, ch, gap = self._metrics()
            self._resize_unit_w = max(1, cw + gap)
            self._resize_unit_h = max(1, ch + gap)
            self._resize_applied = (self._resize_base_cols, self._resize_base_rows)
            self._hover_cursor(edge)
            self._show_grid_lines()
            self._trace("begin-resize %s at %d,%d" % (edge, global_pos.x(), global_pos.y()))

        def _show_grid_lines(self):
            """把虚拟格子铺到按钮上面，拖动时能看清现在是几乘几。"""
            lines = getattr(self, "_grid_lines", None)
            host = getattr(self, "grid_host", None)
            if lines is None or host is None:
                return
            grid = self.cfg.get("grid") or {}
            cols = max(1, int(grid.get("cols", 3) or 3))
            rows = max(1, int(grid.get("rows", 3) or 3))
            _c, cw, ch, gap = self._metrics()
            pal = THEMES[self._theme()]
            dark = sum(pal["card_stops"][0]) < 330
            lines.setGeometry(0, 0, host.width(), host.height())
            lines.update_grid(cols, rows, cw, ch, gap, dark=dark)
            lines.show()
            lines.raise_()

        def _hide_grid_lines(self):
            lines = getattr(self, "_grid_lines", None)
            if lines is not None:
                lines.hide()

        def _resize_hint(self, cols, rows):
            """拖动时在标题上直接显示格子数，松手还原。"""
            label = getattr(self, "title_label", None)
            if label is None:
                return
            base = str(self.cfg.get("title") or "显示器电源")
            lock = "  🔒" if getattr(self, "_locked", False) else ""
            label.setText(f"{base}{lock}  {cols}×{rows}")

        def _step_resize(self, global_pos) -> bool:
            """拖右/下边缘不再缩放，而是增减格子：拖一格多一格。"""
            if not self._resize_edge:
                return False
            delta = global_pos - self._resize_origin
            cols = self._resize_base_cols
            rows = self._resize_base_rows
            if self._resize_edge in ("r", "br"):
                cols = self._resize_base_cols + int(round(delta.x() / float(self._resize_unit_w)))
            if self._resize_edge in ("b", "br"):
                rows = self._resize_base_rows + int(round(delta.y() / float(self._resize_unit_h)))
            cols = max(1, min(12, cols))
            rows = max(1, min(12, rows))
            if (cols, rows) == getattr(self, "_resize_applied", None):
                return True
            self._resize_applied = (cols, rows)
            self._trace("step-resize grid -> %dx%d" % (cols, rows))
            grid = self.cfg.setdefault("grid", {})
            grid["cols"] = cols
            grid["rows"] = rows
            self._resize_hint(cols, rows)
            self._layout_tiles()
            self._show_grid_lines()
            return True

        def _end_resize(self) -> bool:
            if not self._resize_edge:
                return False
            self._trace("end-resize grid=%s size=%dx%d" % (
                self._resize_applied, self.width(), self.height()))
            self._resize_edge = None
            self._resize_origin = None
            self._resize_base_size = None
            self._resize_applied = None
            self.unsetCursor()
            self._hide_grid_lines()
            self._update_title_hint()
            self.adjustSize()
            save_config(self.cfg)
            self._save_position()
            return True

        def eventFilter(self, obj, event):
            """卡片和按钮区几乎铺满窗口，边缘的按下会被它们先吃掉。

            这里再接一份，保证鼠标压在边缘时不管落在谁身上都能拉动缩放。
            """
            card = getattr(self, "_card", None)
            host = getattr(self, "grid_host", None)
            if obj is card or obj is host:
                kind = event.type()
                if (
                    kind == QEvent.Type.MouseButtonPress
                    and event.button() == Qt.MouseButton.LeftButton
                ):
                    local = obj.mapTo(self, event.position().toPoint())
                    edge = self._edge_at(local)
                    if edge:
                        self._begin_resize(edge, event.globalPosition().toPoint())
                        return True
                elif kind == QEvent.Type.MouseMove:
                    if self._resize_edge:
                        self._step_resize(event.globalPosition().toPoint())
                        return True
                    if not (event.buttons() & Qt.MouseButton.LeftButton):
                        self._hover_cursor(self._edge_at(obj.mapTo(self, event.position().toPoint())))
                elif kind == QEvent.Type.MouseButtonRelease and self._resize_edge:
                    self._end_resize()
                    return True
                elif kind == QEvent.Type.Leave:
                    if not self._resize_edge:
                        self.unsetCursor()
            return super().eventFilter(obj, event)

        def keyPressEvent(self, event):
            """面板拿到焦点时，方向键微调鼠标悬停的那个按钮。"""
            hovered = getattr(self, "_hover_tile", None)
            move = _TILE_MOVES.get(event.key())
            if hovered is not None and move is not None:
                step = 10 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
                if self.nudge_tile(hovered.siid, move[0], move[1], step):
                    event.accept()
                    return
            super().keyPressEvent(event)

        def mousePressEvent(self, event):
            card = getattr(self, "_card", None)
            self._trace(
                "press %.0f,%.0f size=%dx%d edge=%s card=%s"
                % (
                    event.position().x(),
                    event.position().y(),
                    self.width(),
                    self.height(),
                    self._edge_at(event.position().toPoint()),
                    card.geometry().getRect() if card is not None else None,
                )
            )
            if event.button() == Qt.MouseButton.LeftButton:
                edge = self._edge_at(event.position().toPoint())
                if edge:
                    # 缩放不受"固定位置"限制，锁定只表示不许挪位置
                    self._begin_resize(edge, event.globalPosition().toPoint())
                    event.accept()
                    return
            if self._locked:
                event.accept()
                return
            if event.button() == Qt.MouseButton.LeftButton:
                self._drag_offset = (
                    event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                )
                self._moved = False
                event.accept()

        def mouseMoveEvent(self, event):
            if self._step_resize(event.globalPosition().toPoint()):
                event.accept()
                return
            if not self._locked and self._drag_offset is not None and (
                event.buttons() & Qt.MouseButton.LeftButton
            ):
                self._moved = True
                self.move(event.globalPosition().toPoint() - self._drag_offset)
                event.accept()
                return
            # 悬停在边缘时给个可拉伸的光标提示
            self._hover_cursor(self._edge_at(event.position().toPoint()))

        def mouseReleaseEvent(self, event):
            if self._end_resize():
                event.accept()
                return
            if self._drag_offset is not None:
                self._drag_offset = None
                if self._moved:
                    self._save_position(immediate=True)
                event.accept()

        def resizeEvent(self, event):
            super().resizeEvent(event)
            self._place_grip()

        def _place_grip(self):
            """把右下角握把贴到卡片内侧右下。"""
            grip = getattr(self, "_grip", None)
            card = getattr(self, "_card", None)
            if grip is None or card is None:
                return
            size = max(9, int(round(13 * float(self.scale))))
            grip.resize(size, size)
            grip.move(card.width() - size - 5, card.height() - size - 5)
            grip.raise_()

        def contextMenuEvent(self, event):
            # 不再弹长菜单，改成左侧一块「详细设置」面板
            self.open_settings()
            event.accept()

        def _menu_pos(self, width, height, start):
            """算出菜单该弹在哪：不压面板就不动，压了就挪到左边。"""
            geo = self.frameGeometry()
            screen = QGuiApplication.screenAt(geo.center()) or QGuiApplication.primaryScreen()
            area = screen.availableGeometry() if screen is not None else geo
            width, height = max(1, int(width)), max(1, int(height))
            probe = QRect(start.x(), start.y(), width, height)
            if not probe.intersects(geo):
                return start
            gap = 10
            reserve = 260  # 右边要展开子菜单，给它们留出宽度
            x = geo.left() - gap - reserve - width
            y = geo.top() + (geo.height() - height) // 2
            if x < area.left():
                # 左边塞不下：改放面板正上方，再不行就下方
                x = max(area.left(), min(geo.left(), area.right() - width))
                y = geo.top() - gap - height
                if y < area.top():
                    y = geo.bottom() + gap
            x = max(area.left(), min(x, area.right() - width))
            y = max(area.top(), min(y, area.bottom() - height))
            return QPoint(int(x), int(y))

        def _popup_menu(self, menu, at=None):
            """菜单跟着鼠标弹，但要盖住面板就整块挪到左边，右侧留出子菜单的位置。"""
            try:
                menu.ensurePolished()
                hint = menu.sizeHint()
            except Exception:
                hint = None
            start = at if at is not None else QCursor.pos()
            if hint is None:
                menu.exec(start)
                return
            menu.exec(self._menu_pos(hint.width(), hint.height(), start))

        def _settings_menu(self):
            menu = QMenu(self)
            hidden_count = sum(1 for item in self.tile_list if item.get("hidden"))
            if hidden_count:
                menu.addAction(f"显示隐藏的按钮（{hidden_count}）", self._show_all_tiles)
                menu.addSeparator()
            lock_action = menu.addAction("固定位置（锁定后不可拖动）")
            lock_action.setCheckable(True)
            lock_action.setChecked(self._locked)
            lock_action.toggled.connect(self._set_locked)
            top_action = menu.addAction("总在最前（压在其他窗口之上）")
            top_action.setCheckable(True)
            top_action.setChecked(
                str(self.cfg.get("always_on_top", True)).lower() not in ("false", "0", "no")
            )
            top_action.toggled.connect(self._set_always_on_top)
            header_action = menu.addAction("显示标题栏")
            header_action.setCheckable(True)
            header_action.setChecked(
                str(self.cfg.get("show_header", True)).lower() not in ("false", "0", "no")
            )
            header_action.toggled.connect(self._set_header)
            hk_now = str(self.cfg.get("hotkey") or "").strip()
            hk_ok = getattr(self, "_hotkey_ok", None)
            if hk_now:
                hk_state = "可用" if hk_ok else ("被占用" if hk_ok is False else "注册中")
                hk_label = f"呼出快捷键…（{hk_now} · {hk_state}）"
            else:
                hk_label = "呼出快捷键…（未设置）"
            menu.addAction(hk_label, self._ask_hotkey)
            hover_action = menu.addAction("鼠标悬停按钮时，方向键微调位置")
            hover_action.setCheckable(True)
            hover_action.setChecked(bool(self.cfg.get("hover_activate", True)))
            hover_action.toggled.connect(self._set_hover_activate)
            menu.addSeparator()
            theme_menu = menu.addMenu("配色风格")
            theme_now = self._theme()
            for key, label in THEME_ORDER:
                act = theme_menu.addAction(label)
                act.setCheckable(True)
                act.setChecked(theme_now == key)
                act.triggered.connect(lambda _=False, k=key: self.set_theme(k))
            menu.addSeparator()
            bg_menu = menu.addMenu("背景透明度")
            bg_now = int(round((1 - float(self.cfg.get("background_opacity", 0.95))) * 100))
            for pct in (0, 20, 30, 40, 50, 60, 70, 80, 90, 100):
                label = f"{pct}%"
                if pct == 0:
                    label += "（不透明）"
                elif pct == 100:
                    label += "（全透明）"
                act = bg_menu.addAction(label)
                act.setCheckable(True)
                act.setChecked(abs(bg_now - pct) <= 3)
                act.triggered.connect(lambda _=False, p=pct: self._set_bg_opacity(p))

            btn_menu = menu.addMenu("按钮透明度")
            btn_now = int(round((1 - float(self.cfg.get("button_opacity", 1.0))) * 100))
            for pct in (0, 20, 30, 40, 50, 60, 70, 80, 90, 100):
                label = f"{pct}%"
                if pct == 0:
                    label += "（不透明）"
                elif pct == 100:
                    label += "（全透明）"
                act = btn_menu.addAction(label)
                act.setCheckable(True)
                act.setChecked(abs(btn_now - pct) <= 3)
                act.triggered.connect(lambda _=False, p=pct: self._set_btn_opacity(p))

            zoom_menu = menu.addMenu("面板缩放")
            zoom_now = int(round(float(self.scale) * 100))
            for pct in (20, 30, 40, 50, 60, 70, 85, 100, 125, 150, 175, 200):
                act = zoom_menu.addAction(f"{pct}%")
                act.setCheckable(True)
                act.setChecked(abs(zoom_now - pct) < 3)
                act.triggered.connect(lambda _=False, p=pct: self.set_scale(p / 100))
            zoom_menu.addSeparator()
            zoom_menu.addAction("提示：拖面板右边/下边/右下角可增减格子", lambda: None)
            menu.addAction("移到屏幕右下角", self.snap_bottom_right)

            shape_menu = menu.addMenu("按钮形状")
            shape_now = str(self.cfg.get("shape") or "square").lower()
            for key, label in (
                ("square", "正方形"),
                ("circle", "圆形"),
                ("rect", "横向 2:1 长方形"),
                ("rect_v", "竖向 1:2 长方形（文字竖排）"),
            ):
                act = shape_menu.addAction(label)
                act.setCheckable(True)
                act.setChecked(shape_now == key)
                act.triggered.connect(lambda _=False, k=key: self.set_shape(k))
            ratio_a, ratio_b = _parse_ratio(self.cfg.get("custom_ratio") or "3:1")
            custom_act = shape_menu.addAction(
                f"自定义 {ratio_a:g}:{ratio_b:g}…（自己填）"
            )
            custom_act.setCheckable(True)
            custom_act.setChecked(shape_now == "custom")
            custom_act.triggered.connect(self._ask_custom_shape)

            _grid_now = self.cfg.get("grid") or {}
            menu.addAction(
                f"格子数量（横 {int(_grid_now.get('cols', 3) or 3)} × 竖 {int(_grid_now.get('rows', 3) or 3)}）…",
                self._ask_grid,
            )

            font_menu = menu.addMenu("字体大小")
            font_now = int(float(self.cfg.get("font_size", 11) or 11))
            for size in (9, 10, 11, 12, 13, 14, 16, 18):
                act = font_menu.addAction(f"{size} 号")
                act.setCheckable(True)
                act.setChecked(abs(font_now - size) <= 0)
                act.triggered.connect(lambda _=False, s=size: self.set_font(s))
            font_menu.addSeparator()
            font_menu.addAction("手动填写字号…", self._ask_font)
            menu.addSeparator()
            auto_action = menu.addAction("开机自启")
            auto_action.setCheckable(True)
            auto_action.setChecked(autostart_enabled())
            auto_action.toggled.connect(self._set_autostart)

            svc_action = menu.addAction("以系统服务启动（守护，被结束自动拉起）")
            svc_action.setCheckable(True)
            svc_action.setChecked(service_installed())
            svc_action.toggled.connect(self._set_service)
            self._last_service_action = svc_action

            menu.addSeparator()
            menu.addAction("立即刷新", self._refresh_now)
            menu.addAction("打开配置目录", lambda: open_in_explorer(app_dir()))
            menu.addAction("重新登录小米账号", self._relogin_now)
            menu.addAction("重新读取配置", self._rebuild)
            menu.addSeparator()
            ver_action = menu.addAction(f"{APP_NAME} {APP_VERSION}（{APP_DATE}）")
            ver_action.setEnabled(False)
            menu.addAction("退出", self._quit)
            return menu

        # ---------------- 详细设置（一块面板，不是菜单）

        def _sync_check(self, attr, value):
            """把外部改的值同步回设置面板里的勾选框，避免两份状态打架。"""
            box = getattr(self, attr, None)
            if box is None:
                return
            try:
                if box.isChecked() != bool(value):
                    box.blockSignals(True)
                    box.setChecked(bool(value))
                    box.blockSignals(False)
            except RuntimeError:
                setattr(self, attr, None)

        def open_settings(self):
            """打开「详细设置」：先在看不见的地方摆好、定位好，再一次性亮出来。"""
            win = getattr(self, "_settings_win", None)
            if win is not None:
                try:
                    if win.isVisible():
                        win.raise_()
                        win.activateWindow()
                        return
                    win.deleteLater()
                except RuntimeError:
                    pass
                self._settings_win = None
            t0 = time.perf_counter()
            win = self._build_settings_window()
            self._settings_win = win
            # 先把尺寸和位置算好再 show：位置对了就不用显示完再挪一次。
            # 注意别在这之前碰 winId() —— 提前把系统窗口建出来，
            # 屏幕上就会先冒出一个还没画内容的小窗
            self._center_on_screen(win)
            win.show()
            win.raise_()
            win.activateWindow()
            if os.environ.get("MISTRIP_DEBUG"):
                t1 = time.perf_counter()
                print("open_settings: 建面板 %.0f ms" % ((t1 - t0) * 1000), flush=True)

        def _center_on_screen(self, win):
            """把窗口摆到它所在屏幕的正中间（show 之前就能用）。"""
            try:
                anchor = QCursor.pos()
                scr = QGuiApplication.screenAt(anchor) or self.screen()
                if scr is None:
                    scr = QGuiApplication.primaryScreen()
                if scr is None:
                    return
                area = scr.availableGeometry()
                width, height = win.width(), win.height()
                if width <= 0 or height <= 0:
                    return
                win.move(
                    area.left() + (area.width() - width) // 2,
                    area.top() + (area.height() - height) // 2,
                )
            except Exception:
                pass

        def _build_settings_window(self):
            from PyQt6.QtWidgets import (
                QCheckBox,
                QComboBox,
                QDialog,
                QFrame,
                QHBoxLayout,
                QLabel,
                QLineEdit,
                QPushButton,
                QScrollArea,
                QSpinBox,
                QVBoxLayout,
                QWidget,
            )

            dlg = QDialog()
            dlg.setWindowTitle("详细设置")
            # 自己画标题栏：系统那条标题栏的关闭按钮在圆角窗口上永远差几个像素
            # 不挂置顶：设置窗口只在打开时抢一次焦点，之后该被别的窗口盖住就盖住
            dlg.setWindowFlags(
                Qt.WindowType.Tool
                | Qt.WindowType.FramelessWindowHint
            )
            dlg.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            dlg.setMinimumWidth(400)

            class _Bar(QWidget):
                """自绘标题栏，按住可以拖窗口。"""

                def __init__(self, target):
                    super().__init__()
                    self._target = target
                    self._offset = None

                def mousePressEvent(self, event):
                    if event.button() == Qt.MouseButton.LeftButton:
                        self._offset = (
                            event.globalPosition().toPoint()
                            - self._target.frameGeometry().topLeft()
                        )
                        event.accept()

                def mouseMoveEvent(self, event):
                    if self._offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
                        self._target.move(event.globalPosition().toPoint() - self._offset)
                        event.accept()

                def mouseReleaseEvent(self, event):
                    self._offset = None
                    event.accept()

            frame = QFrame(dlg)
            frame.setObjectName("settingsBox")
            frame.setStyleSheet(
                "QFrame#settingsBox{background:#20242B; border:1px solid rgba(255,255,255,0.09);"
                " border-radius:12px;}"
            )
            outer = QVBoxLayout(dlg)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.addWidget(frame)

            col = QVBoxLayout(frame)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(0)

            bar = _Bar(dlg)
            bar.setFixedHeight(42)
            bar_lay = QHBoxLayout(bar)
            bar_lay.setContentsMargins(18, 8, 10, 8)
            bar_title = QLabel("详细设置")
            bar_title.setStyleSheet("color:#E8ECF2; font-weight:600;")
            bar_lay.addWidget(bar_title)
            ver_lbl = QLabel(f"v{APP_VERSION}")
            ver_lbl.setStyleSheet("color:#7C8698; font-size:11px; padding-left:2px;")
            ver_lbl.setToolTip(f"{APP_NAME} {APP_VERSION}（{APP_DATE}）")
            bar_lay.addWidget(ver_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
            bar_lay.addStretch(1)

            close_x = QPushButton("✕")
            close_x.setFixedSize(28, 28)
            close_x.setCursor(Qt.CursorShape.PointingHandCursor)
            close_x.setStyleSheet(
                "QPushButton{background:transparent; border:none; border-radius:14px;"
                " color:#AEB6C2; font-size:13px; padding:0px;}"
                "QPushButton:hover{background:#C94F4B; color:#FFFFFF;}"
            )
            close_x.clicked.connect(dlg.close)
            bar_lay.addWidget(close_x, 0, Qt.AlignmentFlag.AlignVCenter)
            col.addWidget(bar)

            # 页签：常规 / 任务栏
            tabs = QWidget(frame)
            tab_lay = QHBoxLayout(tabs)
            tab_lay.setContentsMargins(16, 2, 16, 6)
            tab_lay.setSpacing(6)
            tab_style = (
                "QPushButton{background:transparent;border:none;color:#8A93A0;"
                "padding:6px 18px;border-radius:8px;font-size:13px;}"
                "QPushButton:hover{color:#E8ECF2;}"
                "QPushButton:checked{background:rgba(255,255,255,0.10);"
                " color:#E8ECF2;font-weight:600;}"
            )
            tab_common = QPushButton("常规")
            tab_task = QPushButton("任务栏")
            for btn in (tab_common, tab_task):
                btn.setCheckable(True)
                btn.setAutoExclusive(True)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setStyleSheet(tab_style)
                tab_lay.addWidget(btn)
            tab_lay.addStretch(1)
            tab_common.setChecked(True)
            col.addWidget(tabs)

            stack = QStackedWidget(frame)
            stack.setStyleSheet("QStackedWidget{background:transparent;}")
            col.addWidget(stack, 1)

            area = QScrollArea(frame)
            area.setWidgetResizable(True)
            area.setFrameShape(QFrame.Shape.NoFrame)
            # 选择器只写给滚动区自己，写裸声明会连里面的复选框一起透明掉
            area.setStyleSheet("QScrollArea{background:transparent;}")
            area.viewport().setAutoFillBackground(False)
            stack.addWidget(area)

            tab_common.clicked.connect(lambda: stack.setCurrentIndex(0))
            tab_task.clicked.connect(lambda: stack.setCurrentIndex(1))

            body = QWidget()
            body.setAutoFillBackground(False)
            cols = QHBoxLayout(body)
            cols.setContentsMargins(18, 10, 18, 12)
            cols.setSpacing(18)

            left_lay = QVBoxLayout()
            left_lay.setContentsMargins(0, 0, 0, 0)
            left_lay.setSpacing(6)
            right_lay = QVBoxLayout()
            right_lay.setContentsMargins(0, 0, 0, 0)
            right_lay.setSpacing(6)

            divider = QFrame()
            divider.setFixedWidth(1)
            divider.setStyleSheet("background:rgba(255,255,255,0.08);")

            cols.addLayout(left_lay, 1)
            cols.addWidget(divider)
            cols.addLayout(right_lay, 1)

            area.setWidget(body)

            # 16:9 横版：内容分两栏，先左后右，lay 指哪栏就往哪栏加
            lay = left_lay

            def title(text):
                lab = QLabel(text)
                lab.setStyleSheet("color:#8A93A0; font-weight:600; padding-top:4px;")
                lay.addWidget(lab)

            def row(label, *widgets, hint=None):
                line = QHBoxLayout()
                line.setSpacing(8)
                cap = QLabel(label)
                cap.setMinimumWidth(76)
                line.addWidget(cap)
                for i, widget in enumerate(widgets):
                    if i == 0:
                        # 两栏变宽以后别让控件拉成一条巨长的横条
                        widget.setMaximumWidth(280)
                    line.addWidget(widget, 1 if i == 0 else 0)
                lay.addLayout(line)
                if hint:
                    tip = QLabel(hint)
                    tip.setStyleSheet("color:#7C8698; font-size:11px;")
                    tip.setWordWrap(True)
                    lay.addWidget(tip)

            def action_row(*buttons):
                line = QHBoxLayout()
                line.setSpacing(8)
                for button in buttons:
                    line.addWidget(button, 1)
                lay.addLayout(line)

            # ---- 面板行为
            title("面板行为")

            lock_cb = QCheckBox("固定位置（锁定后不可拖动，按钮上也不再弹右键菜单）")
            lock_cb.setChecked(self._locked)
            lock_cb.toggled.connect(self._set_locked)
            lay.addWidget(lock_cb)
            self._settings_lock_cb = lock_cb

            top_cb = QCheckBox("总在最前（压在其他窗口之上）")
            top_cb.setChecked(
                str(self.cfg.get("always_on_top", True)).lower() not in ("false", "0", "no")
            )
            top_cb.toggled.connect(self._set_always_on_top)
            lay.addWidget(top_cb)
            self._settings_top_cb = top_cb

            header_cb = QCheckBox("显示标题栏")
            header_cb.setChecked(
                str(self.cfg.get("show_header", True)).lower() not in ("false", "0", "no")
            )
            header_cb.toggled.connect(self._set_header)
            lay.addWidget(header_cb)
            self._settings_header_cb = header_cb

            hover_cb = QCheckBox("鼠标悬停按钮时，方向键微调位置（Shift 一次 10 像素）")
            hover_cb.setChecked(bool(self.cfg.get("hover_activate", True)))
            hover_cb.toggled.connect(self._set_hover_activate)
            lay.addWidget(hover_cb)
            self._settings_hover_cb = hover_cb

            pin_cb = QCheckBox("任务栏开关按钮（在开始按钮右边）")
            pin_cb.setChecked(
                str(self.cfg.get("taskbar_button", True)).lower() not in ("false", "0", "no")
            )
            pin_cb.toggled.connect(self._set_taskbar_button)
            lay.addWidget(pin_cb)
            self._settings_pin_cb = pin_cb


            hidden_count = sum(1 for item in self.tile_list if item.get("hidden"))
            if hidden_count:
                show_btn = QPushButton(f"显示隐藏的按钮（{hidden_count}）")

                def _show_hidden():
                    self._show_all_tiles()
                    show_btn.setText("已全部显示")
                    show_btn.setEnabled(False)

                show_btn.clicked.connect(_show_hidden)
                show_btn.setFixedHeight(28)
                lay.addWidget(show_btn)

            # ---- 外观
            title("全局样式")

            theme_combo = QComboBox()
            for key, label in THEME_ORDER:
                theme_combo.addItem(label, key)
            theme_combo.setCurrentIndex(max(0, theme_combo.findData(self._theme())))
            theme_combo.currentIndexChanged.connect(
                lambda _i=0: self.set_theme(str(theme_combo.currentData() or "fresh"))
            )
            row("配色风格", theme_combo)

            shape_combo = QComboBox()
            for key, label in (
                ("square", "正方形"),
                ("circle", "圆形"),
                ("rect", "横向 2:1 长方形"),
                ("rect_v", "竖向 1:2 长方形"),
                ("custom", "自定义比例"),
            ):
                shape_combo.addItem(label, key)
            shape_combo.setCurrentIndex(
                max(0, shape_combo.findData(str(self.cfg.get("shape") or "square").lower()))
            )
            row("按钮形状", shape_combo)

            ratio_edit = QLineEdit(str(self.cfg.get("custom_ratio") or "3:1"))
            ratio_edit.setPlaceholderText("宽:高，例如 16:9、3:1、1:3")
            ratio_edit.setMaximumWidth(110)
            ratio_go = QPushButton("应用")
            row("自定义比例", ratio_edit, ratio_go)

            def sync_ratio_row():
                is_custom = str(shape_combo.currentData() or "") == "custom"
                ratio_edit.setEnabled(is_custom)
                ratio_go.setEnabled(is_custom)

            def on_shape(_i=0):
                key = str(shape_combo.currentData() or "square")
                if key == "custom":
                    got = _parse_ratio(ratio_edit.text(), (0.0, 0.0))
                    if got[0] > 0 and got[1] > 0:
                        self.cfg["custom_ratio"] = f"{got[0]:g}:{got[1]:g}"
                self.set_shape(key)
                sync_ratio_row()

            def on_ratio():
                got = _parse_ratio(ratio_edit.text(), (0.0, 0.0))
                if got[0] <= 0 or got[1] <= 0:
                    self._title_flash("比例要写成 16:9 这样", 3000)
                    return
                self.cfg["custom_ratio"] = f"{got[0]:g}:{got[1]:g}"
                ratio_edit.setText(self.cfg["custom_ratio"])
                shape_combo.setCurrentIndex(max(0, shape_combo.findData("custom")))
                self.set_shape("custom")
                sync_ratio_row()

            shape_combo.currentIndexChanged.connect(on_shape)
            ratio_go.clicked.connect(on_ratio)
            ratio_edit.returnPressed.connect(on_ratio)
            sync_ratio_row()

            zoom_combo = QComboBox()
            zoom_now = int(round(float(self.scale) * 100))
            for pct in (20, 30, 40, 50, 60, 70, 85, 100, 125, 150, 175, 200):
                zoom_combo.addItem(f"{pct}%", pct)
            zpos = zoom_combo.findData(zoom_now)
            if zpos < 0:
                zoom_combo.addItem(f"{zoom_now}%", zoom_now)
                zpos = zoom_combo.count() - 1
            zoom_combo.setCurrentIndex(zpos)
            zoom_combo.currentIndexChanged.connect(
                lambda _i=0: self.set_scale(int(zoom_combo.currentData() or 100) / 100)
            )
            row("面板缩放", zoom_combo)

            def pct_combo(current):
                combo = QComboBox()
                for pct in (0, 20, 30, 40, 50, 60, 70, 80, 90, 100):
                    label = f"{pct}%"
                    if pct == 0:
                        label += "（不透明）"
                    elif pct == 100:
                        label += "（全透明）"
                    combo.addItem(label, pct)
                combo.setCurrentIndex(
                    min(
                        range(combo.count()),
                        key=lambda i: abs(int(combo.itemData(i)) - int(current)),
                    )
                )
                return combo

            bg_now = int(round((1 - float(self.cfg.get("background_opacity", 0.95))) * 100))
            bg_combo = pct_combo(bg_now)
            bg_combo.currentIndexChanged.connect(
                lambda _i=0: self._set_bg_opacity(int(bg_combo.currentData() or 0))
            )
            row("背景透明度", bg_combo)

            btn_now = int(round((1 - float(self.cfg.get("button_opacity", 1.0))) * 100))
            btn_combo = pct_combo(btn_now)
            btn_combo.currentIndexChanged.connect(
                lambda _i=0: self._set_btn_opacity(int(btn_combo.currentData() or 0))
            )
            row("按钮透明度", btn_combo)

            font_combo = QComboBox()
            font_now = int(float(self.cfg.get("font_size", 11) or 11))
            for size in (9, 10, 11, 12, 13, 14, 16, 18):
                font_combo.addItem(f"{size} 号", size)
            fpos = font_combo.findData(font_now)
            if fpos < 0:
                font_combo.addItem(f"{font_now} 号", font_now)
                fpos = font_combo.count() - 1
            font_combo.setCurrentIndex(fpos)
            font_combo.currentIndexChanged.connect(
                lambda _i=0: self.set_font(int(font_combo.currentData() or 11))
            )
            row("字体大小", font_combo)

            # ---- 单个按钮样式：左栏最下面这块空地正好放下拉和入口
            title("单个按钮样式")

            one_combo = QComboBox()
            one_combo.setMinimumContentsLength(10)

            def refresh_one_combo():
                """重排下拉里的按钮：自动加了新按键之后，这里也得跟着长出来。"""
                keep = one_combo.currentData()
                one_combo.blockSignals(True)
                one_combo.clear()
                for item in sorted(
                    self.tile_list, key=lambda it: int(it.get("siid") or 0)
                ):
                    if item.get("setting_hidden"):
                        continue
                    one_combo.addItem(tile_combo_label(item), int(item["siid"]))
                pos = one_combo.findData(keep) if keep is not None else -1
                one_combo.setCurrentIndex(pos if pos >= 0 else 0)
                one_combo.blockSignals(False)
                try:
                    one_combo.view().setMinimumWidth(max(220, one_combo.width()))
                except Exception:
                    pass

            refresh_one_combo()
            self._refresh_one_combo = refresh_one_combo
            style_btn = QPushButton("按钮样式")
            row("选择按钮", one_combo, style_btn)

            def open_tile_style():
                siid = one_combo.currentData()
                if siid is not None:
                    self._tile_text_dialog(int(siid))

            style_btn.clicked.connect(open_tile_style)

            # 左栏到此为止，换右栏继续
            lay = right_lay

            # ---- 系统
            title("系统与快捷键")

            auto_cb = QCheckBox("开机自启")
            auto_cb.setChecked(bool(autostart_enabled()))
            auto_cb.toggled.connect(self._set_autostart)
            lay.addWidget(auto_cb)
            self._settings_auto_cb = auto_cb

            svc_cb = QCheckBox("以系统服务启动（守护，被结束后自动拉起）")
            svc_cb.setChecked(bool(service_installed()))
            svc_cb.toggled.connect(self._set_service)
            lay.addWidget(svc_cb)
            self._settings_service_cb = svc_cb

            hk_label = QLabel()
            hk_btn = QPushButton("设置…")
            hk_btn.setMaximumWidth(72)
            row(
                "呼出快捷键",
                hk_label,
                hk_btn,
                hint="按一下叫到最上层，再按取消总在最前，再按隐藏面板（三段轮）。",
            )

            def sync_hk():
                now = str(self.cfg.get("hotkey") or "").strip()
                ok = getattr(self, "_hotkey_ok", None)
                state = "可用" if ok else ("被占用" if ok is False else "注册中")
                hk_label.setText(f"{now} · {state}" if now else "未设置（点右边设置）")

            def set_hk():
                self._ask_hotkey()
                sync_hk()
                QTimer.singleShot(1200, sync_hk)

            hk_btn.clicked.connect(set_hk)
            sync_hk()

            # ---- 格子
            title("格子")

            grid_now = self.cfg.get("grid") or {}
            cols_spin = QSpinBox()
            cols_spin.setRange(1, 10)
            cols_spin.setValue(int(grid_now.get("cols", 3) or 3))
            rows_spin = QSpinBox()
            rows_spin.setRange(1, 10)
            rows_spin.setValue(int(grid_now.get("rows", 3) or 3))
            grid_cap = QLabel("格子数量")
            grid_cap.setMinimumWidth(76)
            grid_line = QHBoxLayout()
            grid_line.setSpacing(6)
            grid_line.addWidget(grid_cap)
            grid_line.addWidget(cols_spin)
            grid_line.addWidget(QLabel("×"))
            grid_line.addWidget(rows_spin)
            grid_line.addStretch(1)
            lay.addLayout(grid_line)
            grid_tip = QLabel("横向 × 竖向；拖面板右边或下边也能增减格子")
            grid_tip.setStyleSheet("color:#7C8698; font-size:11px;")
            lay.addWidget(grid_tip)

            def apply_grid():
                grid = self.cfg.setdefault("grid", {})
                grid["cols"] = int(cols_spin.value())
                grid["rows"] = int(rows_spin.value())
                save_config(self.cfg)
                self._layout_tiles()
                self._ensure_visible()

            cols_spin.valueChanged.connect(lambda _v=0: apply_grid())
            rows_spin.valueChanged.connect(lambda _v=0: apply_grid())

            # ---- 操作
            title("操作")

            snap_btn = QPushButton("移到屏幕右下角")
            snap_btn.clicked.connect(self.snap_bottom_right)
            refresh_btn = QPushButton("立即刷新")
            refresh_btn.clicked.connect(self._refresh_now)
            action_row(snap_btn, refresh_btn)

            cfg_btn = QPushButton("打开配置目录")
            cfg_btn.clicked.connect(lambda: open_in_explorer(app_dir()))
            relogin_btn = QPushButton("重新登录米家")
            relogin_btn.clicked.connect(self._relogin_now)
            action_row(cfg_btn, relogin_btn)

            reload_btn = QPushButton("重新读取配置")

            def do_rebuild():
                dlg.close()
                self._rebuild()

            reload_btn.clicked.connect(do_rebuild)
            quit_btn = QPushButton("退出")
            quit_btn.clicked.connect(self._quit)
            action_row(reload_btn, quit_btn)

            # ---- 米家账户关联：右栏下面这块空地正好放开票三件套
            title("米家账户关联")

            uid_edit = QLineEdit(str(self.cfg.get("user_id") or ""))
            uid_edit.setPlaceholderText("账号 ID")
            uid_edit.setMaximumWidth(150)
            did_edit = QLineEdit(str(self.cfg.get("did") or ""))
            did_edit.setPlaceholderText("设备号 did")
            did_edit.setMaximumWidth(160)

            acc_line = QHBoxLayout()
            acc_line.setSpacing(6)
            uid_cap = QLabel("账号 ID")
            uid_cap.setMinimumWidth(56)
            did_cap = QLabel("设备号")
            did_cap.setMinimumWidth(48)
            acc_line.addWidget(uid_cap)
            acc_line.addWidget(uid_edit, 1)
            acc_line.addSpacing(4)
            acc_line.addWidget(did_cap)
            acc_line.addWidget(did_edit, 1)
            lay.addLayout(acc_line)

            token_edit = QLineEdit(str(self.cfg.get("pass_token") or ""))
            token_edit.setPlaceholderText("passToken，浏览器 Cookie 里那串长的")
            token_edit.setEchoMode(QLineEdit.EchoMode.Password)
            show_token = QCheckBox("显示")
            show_token.toggled.connect(
                lambda on: token_edit.setEchoMode(
                    QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password
                )
            )
            row("通行证", token_edit, show_token)

            apply_acc = QPushButton("应用并重连")
            apply_acc.clicked.connect(
                lambda: self._apply_account(
                    uid_edit.text(), token_edit.text(), did_edit.text()
                )
            )
            help_acc = QPushButton("获取信息…")
            help_acc.setFixedWidth(96)
            help_acc.clicked.connect(
                lambda: self._account_help(dlg, uid_edit, token_edit, did_edit)
            )
            test_btn = QPushButton("按钮测试与备注…")
            test_btn.clicked.connect(lambda: self._tile_test_dialog(dlg))
            action_row(apply_acc, test_btn)

            acc_tip = QLabel("三项都能自己填，改完点「应用并重连」；不会取就点右边这个。")
            acc_tip.setStyleSheet("color:#7C8698; font-size:11px;")
            acc_tip.setWordWrap(True)
            tip_line = QHBoxLayout()
            tip_line.setSpacing(8)
            tip_line.addWidget(acc_tip, 1)
            tip_line.addWidget(
                help_acc, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            lay.addLayout(tip_line)


            close_btn = QPushButton("关闭设置")
            close_btn.setMaximumWidth(120)
            close_btn.clicked.connect(dlg.close)
            bottom = QWidget(frame)
            bottom.setFixedHeight(44)
            bottom_lay = QHBoxLayout(bottom)
            bottom_lay.setContentsMargins(18, 0, 18, 12)
            bottom_lay.addStretch(1)
            bottom_lay.addWidget(close_btn)
            col.addWidget(bottom)

            # 两栏内容各自顶对齐，剩余空间留在下面
            left_lay.addStretch(1)
            right_lay.addStretch(1)

            # 第二页：任务栏按钮。这一页控件多，先搭个空壳，等真点了「任务栏」
            # 再往里建 —— 打开设置就不用等它，点下去就出来
            task_holder = QWidget(frame)
            task_holder_lay = QVBoxLayout(task_holder)
            task_holder_lay.setContentsMargins(0, 0, 0, 0)
            stack.addWidget(task_holder)
            task_state = {"built": False}

            def _ensure_task_page():
                if task_state["built"]:
                    return
                task_state["built"] = True
                task_holder_lay.addWidget(self._build_taskbar_page(frame))
                self._settings_page_task = task_holder

            tab_task.clicked.connect(_ensure_task_page)
            # 自检要能切页截图
            self._settings_stack = stack
            self._settings_tab_task = tab_task
            self._settings_ensure_task = _ensure_task_page

            screen = QGuiApplication.primaryScreen()
            area = screen.availableGeometry() if screen is not None else None
            area_w = area.width() if area is not None else 1600
            area_h = area.height() if area is not None else 900
            # 16:9 横版：先按可用宽度定宽，高度不够再反推宽度
            want_w = min(1120, max(720, area_w - 80))
            want_h = int(round(want_w * 9 / 16))
            if want_h > area_h - 80:
                want_h = max(420, area_h - 80)
                want_w = min(area_w - 80, int(round(want_h * 16 / 9)))
            # 右栏加了「米家账户关联」，稍微给点高度，少滚一点
            if want_h < 700:
                want_h = int(min(700, area_h - 80))
            want_w, want_h = int(want_w), int(want_h)
            dlg.setMinimumSize(min(680, want_w), min(400, want_h))
            dlg.resize(want_w, want_h)
            return dlg

        # ---------------- 设置页：任务栏
        def _build_taskbar_page(self, parent):
            """任务栏按钮那一页：显示哪些、什么形状、多大、怎么排。"""
            from PyQt6.QtWidgets import (
                QCheckBox,
                QComboBox,
                QFrame,
                QGridLayout,
                QHBoxLayout,
                QLabel,
                QPushButton,
                QScrollArea,
                QSizePolicy,
                QVBoxLayout,
                QWidget,
            )

            page = QScrollArea(parent)
            page.setWidgetResizable(True)
            page.setFrameShape(QFrame.Shape.NoFrame)
            page.setStyleSheet("QScrollArea{background:transparent;}")
            page.viewport().setAutoFillBackground(False)

            body = QWidget()
            body.setAutoFillBackground(False)
            outer = QVBoxLayout(body)
            outer.setContentsMargins(18, 8, 18, 12)
            outer.setSpacing(8)
            page.setWidget(body)

            tip = QLabel(
                "勾选哪一路，它就在开始按钮右边出现：左键开关、右键进设置。"
                "单击名字就能直接改；每行最后一项选「单行」就自己站一整颗、排在整排后面，"
                "选「双行」才进上排/下排的队列。下面「添加快捷方式」可以放任意程序或文件夹，"
                "想放几个就加几个，每颗自己选站左边还是右边。"
                "桌面上的快捷方式、程序、文件夹也可以直接拖到快捷方式卡片或「＋ 添加快捷方式」按钮上。"
            )
            tip.setStyleSheet("color:#7C8698; font-size:11px;")
            tip.setWordWrap(True)
            tip.setMaximumWidth(680)
            outer.addWidget(tip)

            tb = self.cfg.get("taskbar")
            if not isinstance(tb, dict):
                tb = {}
                self.cfg["taskbar"] = tb

            def _tb_set(field, value):
                tb[field] = value
                if field == "theme":
                    # 换配色只换颜色：不重建按钮、不刷新行，
                    # 免得把各颗按钮调好的形状/大小/排布/单双行/名字带回默认
                    save_config(self.cfg)
                    self._repaint_taskbar()
                    return
                self._taskbar_changed()

            def _cap(text, width):
                lab = QLabel(text)
                lab.setStyleSheet("color:#8A93A0;")
                lab.setFixedWidth(width)
                return lab

            look = QHBoxLayout()
            look.setContentsMargins(0, 0, 0, 0)
            look.setSpacing(8)
            theme_combo = QComboBox()
            theme_combo.addItem("跟面板一致", "")
            for theme_key, theme_label in THEME_ORDER:
                theme_combo.addItem(theme_label, theme_key)
            theme_combo.setCurrentIndex(
                max(0, theme_combo.findData(str(tb.get("theme") or "")))
            )
            theme_combo.setMaximumWidth(150)
            theme_combo.currentIndexChanged.connect(
                lambda _i=0: _tb_set("theme", str(theme_combo.currentData() or ""))
            )

            opa_combo = QComboBox()
            for pct in (100, 90, 80, 70, 60, 50, 40):
                opa_combo.addItem(f"{pct}%", pct)
            try:
                now_opa = int(tb.get("opacity") or 100)
            except Exception:
                now_opa = 100
            pos_opa = opa_combo.findData(now_opa)
            if pos_opa < 0:
                opa_combo.addItem(f"{now_opa}%", now_opa)
                pos_opa = opa_combo.count() - 1
            opa_combo.setCurrentIndex(pos_opa)
            opa_combo.setMaximumWidth(92)
            opa_combo.currentIndexChanged.connect(
                lambda _i=0: _tb_set("opacity", int(opa_combo.currentData() or 100))
            )

            look.addWidget(_cap("配色", 34))
            look.addWidget(theme_combo)
            look.addSpacing(12)
            look.addWidget(_cap("不透明度", 58))
            look.addWidget(opa_combo)
            look.addStretch(1)
            outer.addLayout(look)

            look2 = QHBoxLayout()
            look2.setContentsMargins(0, 0, 0, 0)
            look2.setSpacing(8)
            font_combo = QComboBox()
            font_combo.addItem("自动", 0)
            for px in (9, 10, 11, 12, 13, 14, 16, 18):
                font_combo.addItem(f"{px} 号", px)
            try:
                now_px = int(tb.get("font_px") or 0)
            except Exception:
                now_px = 0
            pos_px = font_combo.findData(now_px)
            if pos_px < 0:
                font_combo.addItem(f"{now_px} 号", now_px)
                pos_px = font_combo.count() - 1
            font_combo.setCurrentIndex(pos_px)
            font_combo.setMaximumWidth(92)
            font_combo.currentIndexChanged.connect(
                lambda _i=0: _tb_set("font_px", int(font_combo.currentData() or 0))
            )

            rows_combo = QComboBox()
            rows_combo.addItem("单行", 1)
            rows_combo.addItem("双行", 2)
            rows_combo.setCurrentIndex(
                1 if int(tb.get("rows") or 1) == 2 else 0
            )
            rows_combo.setMaximumWidth(92)

            def _set_rows(value):
                value = 2 if int(value) == 2 else 1
                tb["rows"] = value
                if value == 2:
                    # 刚切成双行时，如果大家都还挤在上排，就把后半数挪到下面，
                    # 否则切成双行看着还是一条（只是变矮了）
                    shown = [it for it in self._taskbar_items() if it.get("show")]
                    if len(shown) > 1 and all(int(it.get("row") or 1) == 1 for it in shown):
                        half = (len(shown) + 1) // 2
                        for it in shown[half:]:
                            it["row"] = 2
                self._taskbar_changed()

            rows_combo.currentIndexChanged.connect(
                lambda _i=0: _set_rows(int(rows_combo.currentData() or 1))
            )

            look2.addWidget(_cap("字号", 34))
            look2.addWidget(font_combo)
            look2.addSpacing(12)
            look2.addWidget(_cap("排布", 34))
            look2.addWidget(rows_combo)
            look2.addStretch(1)
            outer.addLayout(look2)

            holder = QWidget(page)
            holder.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            holder_lay = QGridLayout(holder)
            holder_lay.setContentsMargins(0, 0, 0, 0)
            holder_lay.setHorizontalSpacing(8)
            holder_lay.setVerticalSpacing(6)
            holder_lay.setColumnStretch(0, 1)
            holder_lay.setColumnStretch(1, 1)
            holder_lay.setColumnMinimumWidth(0, 430)
            holder_lay.setColumnMinimumWidth(1, 430)
            outer.addWidget(holder)

            def refresh():
                # 卡片重画一遍，旧卡片上的拖放过滤器已经跟着控件没了，先清掉
                # 不然列表里全是已删除的对象，拖到新卡上会摸到野指针
                try:
                    from PyQt6 import sip as _sip

                    self._drop_holders = [
                        d
                        for d in (getattr(self, "_drop_holders", None) or [])
                        if not _sip.isdeleted(d)
                    ]
                except Exception:
                    pass
                while holder_lay.count():
                    item = holder_lay.takeAt(0)
                    widget = item.widget()
                    if widget is not None:
                        # 只从布局里摘掉，父子关系留着：一 setParent(None) 它就成了
                        # 顶层窗口（Windows 会给它套一条标题栏），看起来就是设置页上
                        # 有个小窗在闪。父控件还在，deleteLater 自然会把它收掉。
                        widget.hide()
                        widget.setAttribute(
                            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
                        )
                        widget.deleteLater()
                # 一行两张：省一半竖向空间，一屏能看完全部
                # 面板上不勾（隐藏）的那几路，这一页也不再出现——省得为不存在的孔留位置
                visible = [
                    raw
                    for raw in self._taskbar_items()
                    if not self._siid_setting_hidden(raw.get("key"))
                    and not self._siid_gone(raw.get("key"))
                ]
                for index, raw in enumerate(visible):
                    try:
                        holder_lay.addWidget(
                            self._taskbar_row(raw, holder), index // 2, index % 2
                        )
                    except Exception:
                        import traceback

                        with open(
                            os.path.join(str(app_dir()), "tbp_err.txt"),
                            "a",
                            encoding="utf-8",
                        ) as fh:
                            fh.write(traceback.format_exc() + "\n")

            self._taskbar_page_refresh = refresh
            refresh()

            def set_all(value):
                for raw in self._taskbar_items():
                    raw["show"] = bool(value)
                self._taskbar_changed()

            def reset():
                # 清空这一页的全部设置，回到"只摆总开关"的初始状态
                tb.clear()
                for combo in (theme_combo, opa_combo, font_combo, rows_combo):
                    combo.blockSignals(True)
                    combo.setCurrentIndex(0)
                    combo.blockSignals(False)
                self._taskbar_changed()

            buttons = QHBoxLayout()
            buttons.setSpacing(8)
            add_link_btn = QPushButton("＋ 添加快捷方式")
            all_btn = QPushButton("全部显示")
            none_btn = QPushButton("全部隐藏")
            reset_btn = QPushButton("恢复默认")
            add_link_btn.setToolTip(
                "加一颗任务栏按钮：点一下挑程序/文件/文件夹；\n"
                "或者把桌面上的快捷方式、程序、文件夹直接拖到这个按钮上（一次拖几个就加几颗）"
            )
            add_link_btn.clicked.connect(lambda: self._add_taskbar_link())
            drop_holders = getattr(self, "_drop_holders", None)
            if drop_holders is None:
                drop_holders = self._drop_holders = []
            drop_holders.append(
                FileDropTarget(
                    add_link_btn,
                    lambda paths: [
                        QTimer.singleShot(0, lambda p=p: self._add_taskbar_link(p))
                        for p in paths
                    ],
                    hot_qss="QPushButton{border:1px solid rgba(120,180,255,0.9);"
                    "background:rgba(90,160,255,0.18); border-radius:6px;}",
                )
            )
            all_btn.clicked.connect(lambda: set_all(True))
            none_btn.clicked.connect(lambda: set_all(False))
            reset_btn.clicked.connect(reset)
            for btn in (all_btn, none_btn, reset_btn):
                btn.setMaximumWidth(130)
                buttons.addWidget(btn)
            buttons.addWidget(add_link_btn)
            buttons.addStretch(1)
            outer.addLayout(buttons)
            outer.addStretch(1)
            return page

        def _taskbar_remark(self, key):
            """「按钮测试与备注」里给这一路填的备注：这个孔接的是什么。

            没填就返回空串，由调用方退回面板上的按钮名。
            """
            key = str(key)
            if key == "panel" or self._is_link_key(key):
                return ""
            try:
                siid = int(key)
            except Exception:
                return ""
            for item in self.tile_list:
                try:
                    if int(item.get("siid") or 0) == siid:
                        note = str(item.get("note") or "").strip()
                        if note:
                            return note
                except Exception:
                    continue
            return ""

        def _taskbar_note(self, key):
            """这一颗原本是哪一路：改过名也不会认错。返回（小字、悬停说明）。

            小字用「按钮测试与备注」里填的备注（这个孔接的是什么），不用面板上的
            按钮名 —— 单独改过按钮名之后面板上可能只剩个 emoji，看不出是哪一路；
            没填备注才退回按钮名。也不挂「S3 ·」这种槽位前缀，实体插孔不是按 siid
            顺序排的，标了反而误导。
            """
            key = str(key)
            if key == "panel":
                return "面板窗口", "点一下打开显示器电源面板"
            if self._is_link_key(key):
                raw = self._link_raw(key) or {}
                path = str(raw.get("path") or "").strip()
                if path:
                    return "快捷方式", "左键直接打开：%s" % path
                return "快捷方式（未设目标）", (
                    "点下面「程序…」或「文件夹…」挑一个，或者把程序/快捷方式/文件夹"
                    "直接拖到这张卡上，设完就显示在任务栏"
                )
            base = self._taskbar_base_label(key)
            remark = self._taskbar_remark(key) or base
            seen = "面板上的名字：%s" % base
            if remark != base:
                seen = "备注：%s；%s" % (remark, seen)
            if key == "2":
                return remark, "插排总开关：一次开/关全部插孔（%s）" % seen
            if key == "3":
                return remark, "插排的指示灯，开关灯效（%s）" % seen
            try:
                siid = int(key)
            except Exception:
                return "", ""
            return remark, "这一路是 siid %s（%s）" % (siid, seen)

        def _taskbar_row(self, raw, parent=None):
            """任务栏页里的一张卡：勾选、就地改名、备注视别、摆哪一排、形状、大小、排序。"""
            from PyQt6.QtWidgets import (
                QCheckBox,
                QComboBox,
                QHBoxLayout,
                QLabel,
                QLineEdit,
                QPushButton,
                QSizePolicy,
                QVBoxLayout,
                QWidget,
            )

            key = str(raw.get("key"))
            row_widget = QWidget(parent)
            row_widget.setObjectName("taskbarRow")
            row_widget.setMinimumWidth(430)
            # 快捷方式多一行（目标路径 + 三个小按钮），卡片要高一点
            row_widget.setMinimumHeight(84 if self._is_link_key(key) else 64)
            # 只给这一层上底色，别用裸 QWidget{} —— 会把里面的复选框和下拉框一起刷掉
            row_widget.setStyleSheet(
                "#taskbarRow{background:rgba(255,255,255,0.05); border-radius:8px;}"
            )
            if self._is_link_key(key):
                # 直接把桌面上的快捷方式/程序/文件夹拖到这张卡上就能设目标
                row_widget.setToolTip(
                    "把程序、快捷方式或文件夹直接拖到这张卡上，就设成这颗快捷方式的目标"
                )
                holder = getattr(self, "_drop_holders", None)
                if holder is None:
                    holder = self._drop_holders = []
                holder.append(
                    FileDropTarget(
                        row_widget,
                        lambda paths, k=key: self._drop_link_paths(k, paths),
                        hot_qss="#taskbarRow{background:rgba(90,160,255,0.16);"
                        "border:1px solid rgba(120,180,255,0.9); border-radius:8px;}",
                    )
                )
            box = QVBoxLayout(row_widget)
            box.setContentsMargins(10, 5, 8, 5)
            box.setSpacing(2)
            line1 = QHBoxLayout()
            line1.setContentsMargins(0, 0, 0, 0)
            line1.setSpacing(6)
            line2 = QHBoxLayout()
            line2.setContentsMargins(0, 0, 0, 0)
            line2.setSpacing(4)
            box.addLayout(line1)
            box.addLayout(line2)

            cb = QCheckBox(row_widget)
            cb.setChecked(bool(raw.get("show", True)))
            cb.setFixedWidth(24)
            cb.setToolTip("勾上就摆到任务栏")
            line1.addWidget(cb)

            # 名字：平时就是一行字，点一下弹「改名」小窗，里面可以敲多行居中
            base_name = self._taskbar_base_label(key)
            custom = str(raw.get("label") or "").strip()
            shown = custom.replace("\n", " ") if custom else base_name
            name_btn = QPushButton(row_widget)
            name_btn.setText(shown if len(shown) <= 12 else shown[:11] + "…")
            name_btn.setFlat(True)
            name_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            name_btn.setFixedWidth(120)
            name_btn.setToolTip(
                "点一下改名：最多 3 行、每行 6 个字，任务栏按钮上会按多行居中显示\n"
                "现在的名字：%s" % (custom or base_name)
            )
            name_btn.setStyleSheet(
                "QPushButton{background:transparent;border:none;color:#E8ECF2;"
                "font-size:13px;padding:2px 4px;text-align:left;}"
                "QPushButton:hover{background:rgba(255,255,255,0.06);border-radius:5px;}"
                "QPushButton:pressed{background:rgba(255,255,255,0.10);border-radius:5px;}"
            )
            name_btn.setAcceptDrops(False)
            name_btn.clicked.connect(lambda: self._rename_dialog(key))
            line1.addWidget(name_btn)

            # 备注：改过名也认得出这是哪一路（比如「左」其实是 S1 显示器 2）
            note_text, note_tip = self._taskbar_note(key)
            note = QLabel(note_text, row_widget)
            note.setStyleSheet(
                "color:#7C8698; font-size:11px; background:transparent;"
            )
            note.setToolTip(note_tip)
            note.setWordWrap(False)
            note.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            line1.addWidget(note, 1)

            two_rows = int((self.cfg.get("taskbar") or {}).get("rows") or 1) == 2
            row_combo = QComboBox(row_widget)
            row_combo.addItem("上排", 1)
            row_combo.addItem("下排", 2)
            row_combo.setCurrentIndex(1 if int(raw.get("row") or 1) == 2 else 0)
            row_combo.setFixedWidth(76)
            row_combo.setEnabled(two_rows and str(raw.get("span") or "queue") == "queue")
            row_combo.setToolTip("这一颗摆上排还是下排；只有右边选「双行」时才用得上")
            line2.addWidget(row_combo)
            # 挂进布局（有父了）之后再决定显示，否则它会先以顶层窗口的身份闪一下
            row_combo.setVisible(two_rows)

            shape = QComboBox(row_widget)
            for value, label in (
                ("square", "方形"),
                ("round", "圆形"),
                ("wide", "横向"),
                ("tall", "竖向"),
            ):
                shape.addItem(label, value)
            shape.setCurrentIndex(
                max(0, shape.findData(str(raw.get("shape") or "square")))
            )
            shape.setFixedWidth(84)
            line2.addWidget(shape)

            size = QComboBox(row_widget)
            for pct in (70, 80, 90, 100, 110, 120, 130):
                size.addItem(f"{pct}%", pct)
            now_pct = int(round(float(raw.get("size", 1.0) or 1.0) * 100))
            pos = size.findData(now_pct)
            if pos < 0:
                size.addItem(f"{now_pct}%", now_pct)
                pos = size.count() - 1
            size.setCurrentIndex(pos)
            size.setFixedWidth(82)
            line2.addWidget(size)

            # 所有选项后面再加一个「单行 / 双行」：单行自己站一颗，双行才谈上排下排
            span_combo = QComboBox(row_widget)
            span_combo.addItem("单行", "single")
            span_combo.addItem("双行", "queue")
            span_combo.setCurrentIndex(
                0 if str(raw.get("span") or "queue") == "single" else 1
            )
            span_combo.setFixedWidth(76)
            span_combo.setToolTip(
                "单行：不排队，按整条任务栏的高度自己站一颗，排在整排后面；"
                "双行：并进上排/下排的队列"
            )
            span_combo.currentIndexChanged.connect(
                lambda _i=0: row_combo.setEnabled(
                    two_rows and str(span_combo.currentData() or "queue") == "queue"
                )
            )
            line2.addWidget(span_combo)
            span_combo.setVisible(two_rows)

            # 快捷方式这一颗还能挑站开关们的左边还是右边；别的卡留一个同宽空位，好让各列对齐
            side_combo = None
            is_link = self._is_link_key(key)
            if is_link:
                side_combo = QComboBox(row_widget)
                side_combo.addItem("左侧", "left")
                side_combo.addItem("右侧", "right")
                side_combo.setCurrentIndex(
                    0 if str(raw.get("side") or "right") == "left" else 1
                )
                side_combo.setFixedWidth(76)
                side_combo.setToolTip("这颗快捷方式站到开关按钮们的左边还是右边（左侧＝排在整队最前面）")

                def _apply_side(_i=0):
                    raw["side"] = str(side_combo.currentData() or "right")
                    save_config(self.cfg)
                    QTimer.singleShot(0, self._sync_taskbar)

                side_combo.currentIndexChanged.connect(_apply_side)
                line2.addWidget(side_combo)
            else:
                pad = QWidget(row_widget)
                pad.setFixedWidth(76)
                pad.setAttribute(
                    Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
                )
                line2.addWidget(pad)

            up = QPushButton("↑", row_widget)
            down = QPushButton("↓", row_widget)
            for btn in (up, down):
                btn.setFixedSize(26, 26)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setToolTip("往前挪一位" if btn is up else "往后挪一位")
                line1.addWidget(btn)
            line2.addStretch(1)

            # 快捷方式多一行：现在指向哪、换个目标、把这颗撤掉
            if is_link:
                line3 = QHBoxLayout()
                line3.setContentsMargins(30, 0, 0, 0)
                line3.setSpacing(4)
                now_path = str(raw.get("path") or "").strip()
                path_lab = QLabel(now_path or "还没选目标（也可以直接把程序拖到这张卡上）", row_widget)
                path_lab.setStyleSheet(
                    "color:#6E7887; font-size:11px; background:transparent;"
                )
                path_lab.setToolTip(now_path or "点右边「程序…」或「文件夹…」挑一个")
                path_lab.setSizePolicy(
                    QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
                )
                line3.addWidget(path_lab, 1)
                file_btn = QPushButton("程序…", row_widget)
                dir_btn = QPushButton("文件夹…", row_widget)
                icon_btn = QPushButton("图标…", row_widget)
                del_btn = QPushButton("移除", row_widget)
                for btn in (file_btn, dir_btn, icon_btn, del_btn):
                    btn.setFixedHeight(24)
                    btn.setCursor(Qt.CursorShape.PointingHandCursor)
                file_btn.setToolTip("挑一个程序或文件做这颗快捷方式的目标")
                dir_btn.setToolTip("挑一个文件夹做这颗快捷方式的目标")
                icon_btn.setToolTip(
                    "给这颗快捷方式换图标（.ico/.png/.bmp/.jpg 都行）\n"
                    + (
                        "现在用的是：%s" % os.path.basename(str(raw.get("icon") or ""))
                        if raw.get("icon")
                        else "现在用的是目标自己的系统图标"
                    )
                )
                del_btn.setToolTip("把这颗快捷方式从任务栏和列表里撤掉")
                file_btn.clicked.connect(lambda: self._choose_link_target(key, want="file"))
                dir_btn.clicked.connect(lambda: self._choose_link_target(key, want="dir"))
                icon_btn.clicked.connect(lambda: self._choose_link_icon(key))
                del_btn.clicked.connect(lambda: self._remove_taskbar_link(key))
                line3.addWidget(file_btn)
                line3.addWidget(dir_btn)
                line3.addWidget(icon_btn)
                line3.addWidget(del_btn)
                box.addLayout(line3)

            def _save_row():
                self.cfg.setdefault("taskbar", {})["items"] = self._taskbar_items()
                save_config(self.cfg)
                # 延后一拍再重建：此刻还在这一行自己的信号回调里，不能立刻拆掉它
                QTimer.singleShot(0, self._taskbar_changed)

            # 每个控件只改自己那一项：别的一项没动就原样留着，
            # 不然动一下大小会把排布/形状一起写回去，看着就是"设置全乱了"
            def _set_show(value):
                raw["show"] = bool(value)
                _save_row()

            def _set_shape(_i=0):
                raw["shape"] = str(shape.currentData() or "square")
                _save_row()

            def _set_size(_i=0):
                raw["size"] = int(size.currentData() or 100) / 100.0
                _save_row()

            def _set_row(_i=0):
                raw["row"] = 2 if int(row_combo.currentData() or 1) == 2 else 1
                _save_row()

            def _set_span(_i=0):
                raw["span"] = "single" if str(span_combo.currentData()) == "single" else "queue"
                row_combo.setEnabled(
                    two_rows and str(raw.get("span")) == "queue"
                )
                _save_row()

            def _move(delta):
                items = self._taskbar_items()
                try:
                    index = items.index(raw)
                except ValueError:
                    return
                target = index + delta
                if 0 <= target < len(items):
                    items[index], items[target] = items[target], items[index]
                    QTimer.singleShot(0, self._taskbar_changed)

            cb.toggled.connect(_set_show)
            row_combo.currentIndexChanged.connect(_set_row)
            span_combo.currentIndexChanged.connect(_set_span)
            shape.currentIndexChanged.connect(_set_shape)
            size.currentIndexChanged.connect(_set_size)
            up.clicked.connect(lambda: _move(-1))
            down.clicked.connect(lambda: _move(1))
            return row_widget

        # ---------------- 全局快捷键
        HOTKEY_ID = 0xB1C0
        HOTKEY_CANDIDATES = ("Ctrl+Alt+F9", "Ctrl+Alt+F10", "Ctrl+Shift+Alt+M", "Ctrl+Alt+M")

        def _setup_hotkey(self):
            """建一个隐藏窗口专门收 WM_HOTKEY，再按配置注册一次。"""
            if os.name != "nt":
                return
            try:
                import ctypes
                from ctypes import wintypes

                user32 = ctypes.WinDLL("user32", use_last_error=True)
                user32.RegisterHotKey.argtypes = [
                    wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT,
                ]
                user32.RegisterHotKey.restype = wintypes.BOOL
                user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
                user32.UnregisterHotKey.restype = wintypes.BOOL
                user32.SetWindowPos.argtypes = [
                    wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                    ctypes.c_int, ctypes.c_int, wintypes.UINT,
                ]
                user32.SetWindowPos.restype = wintypes.BOOL
                user32.GetForegroundWindow.argtypes = []
                user32.GetForegroundWindow.restype = wintypes.HWND
                self._user32 = user32

            except Exception as exc:
                print(f"快捷键初始化失败：{exc!r}", file=sys.stderr)
                return
            self._start_hotkey_pump()

        def _start_hotkey_pump(self):
            self._hotkey_ok = False
            if not getattr(self, "_hk_connected", False):
                self.hotkey_hit.connect(self._hotkey_fired)
                self.nudge_hit.connect(self._apply_hover_nudge)
                self._hk_connected = True
            self._hk_stop = threading.Event()
            self._hk_thread = threading.Thread(
                target=self._hotkey_pump, name="mistrip-hotkey", daemon=True
            )
            self._hk_thread.start()

        def _hotkey_specs(self, spec):
            """默认键常被别的软件占着，只有还在用默认值时才挨个往下试。"""
            specs = [spec] if spec else []
            if spec == DEFAULT_CONFIG.get("hotkey"):
                for cand in self.HOTKEY_CANDIDATES:
                    if cand not in specs:
                        specs.append(cand)
            return [one for one in specs if one]

        def _hotkey_pump(self):
            """热键线程：RegisterHotKey(NULL) 绑在本线程，自己取消息。

            Qt 的 nativeEventFilter 只转发窗口消息，而线程热键收到的是线程消息，
            两边对不上（实测 hits 恒为 0），所以这里自己 PeekMessage。
            """
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.RegisterHotKey.argtypes = [
                wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT,
            ]
            user32.RegisterHotKey.restype = wintypes.BOOL
            user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.UnregisterHotKey.restype = wintypes.BOOL
            user32.PeekMessageW.argtypes = [
                ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
                wintypes.UINT, wintypes.UINT,
            ]
            user32.PeekMessageW.restype = wintypes.BOOL

            # 方向键微调：面板不是前台也能用，只能靠全局低级键盘钩子。
            class KBDLLHOOKSTRUCT(ctypes.Structure):
                _fields_ = [
                    ("vkCode", wintypes.DWORD),
                    ("scanCode", wintypes.DWORD),
                    ("flags", wintypes.DWORD),
                    ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.c_void_p),
                ]

            HOOKPROC = ctypes.WINFUNCTYPE(
                ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, ctypes.c_void_p
            )
            user32.SetWindowsHookExW.argtypes = [
                ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD,
            ]
            user32.SetWindowsHookExW.restype = ctypes.c_void_p
            user32.CallNextHookEx.argtypes = [
                ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, ctypes.c_void_p,
            ]
            user32.CallNextHookEx.restype = ctypes.c_ssize_t
            user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
            user32.UnhookWindowsHookEx.restype = wintypes.BOOL
            user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
            user32.GetAsyncKeyState.restype = ctypes.c_short

            class POINT(ctypes.Structure):
                _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

            user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
            user32.GetCursorPos.restype = wintypes.BOOL

            def _hover_fresh():
                # 主线程每 120ms 扫一次鼠标，0.4 秒内没刷新就当鼠标已经走了
                return time.monotonic() - getattr(self, "_hover_time", 0.0) < 0.4

            arrows = {
                0x25: (-1, 0),   # ←
                0x26: (0, -1),   # ↑
                0x27: (1, 0),    # →
                0x28: (0, 1),    # ↓
            }

            def _ll_proc(ncode, wparam, lparam):
                if ncode == 0 and wparam in (0x0100, 0x0104):
                    try:
                        tile = getattr(self, "_hover_tile", None)
                        if (
                            tile is not None
                            and self.cfg.get("hover_activate", True)
                            and not self._locked
                            and _hover_fresh()
                        ):
                            vk = ctypes.cast(
                                lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)
                            ).contents.vkCode
                            move = arrows.get(vk)
                            if move is not None:
                                step = (
                                    10
                                    if user32.GetAsyncKeyState(0x10) & 0x8000
                                    else 1
                                )
                                # 连续微调时自己续期，停手 4 秒后就不再抢方向键
                                self._hover_time = time.monotonic()
                                self.nudge_hit.emit(move[0], move[1], step)
                                return 1
                    except Exception:
                        pass
                return user32.CallNextHookEx(None, ncode, wparam, lparam)

            hook_proc = HOOKPROC(_ll_proc)
            hook = None
            self._hover_hook_ok = False
            msg = wintypes.MSG()
            bound = ""
            last_try = 0.0
            while not self._hk_stop.is_set():
                # 钩子只在鼠标停在按钮上时挂，移开就摘：平时完全不碰系统键盘
                want = bool(getattr(self, "_hook_wanted", False))
                if want and not hook:
                    try:
                        hook = user32.SetWindowsHookExW(13, hook_proc, None, 0)
                    except Exception as exc:
                        _hk_log(f"钩子安装失败 {exc!r}")
                        hook = None
                    self._hover_hook_ok = bool(hook)
                    if hook:
                        _hk_log("钩子已挂")
                elif not want and hook:
                    try:
                        user32.UnhookWindowsHookEx(hook)
                    except Exception:
                        pass
                    hook = None
                    self._hover_hook_ok = False
                    _hk_log("钩子已摘")

                spec = str(self.cfg.get("hotkey") or "").strip()
                now = time.monotonic()
                # 注册失败的话每 5 秒重试一次，占用者走了就能自己接回来
                if spec != bound or (
                    not getattr(self, "_hotkey_ok", False) and now - last_try > 5
                ):
                    if bound and spec != bound:
                        try:
                            user32.UnregisterHotKey(None, self.HOTKEY_ID)
                        except Exception:
                            pass
                    bound = spec
                    last_try = now
                    ok = False
                    for one in self._hotkey_specs(spec):
                        mods, vk = _parse_hotkey(one)
                        if not vk:
                            _hk_log(f"解析失败 spec={one!r}")
                            continue
                        if user32.RegisterHotKey(None, self.HOTKEY_ID, mods | 0x4000, vk):
                            ok = True
                            _hk_log(f"注册成功 {one} mods={mods:#x} vk={vk:#x}")
                            if one != spec:
                                # 默认键被占了，换一个能用的并记进配置
                                bound = one
                                self.cfg["hotkey"] = one
                                save_config(self.cfg)
                            break
                        else:
                            err = ctypes.get_last_error()
                            _hk_log(f"注册失败 {one} err={err}")
                    self._hotkey_ok = ok
                try:
                    while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                        if msg.message == 0x0312:
                            _hk_log("命中")
                            self.hotkey_hit.emit()
                except Exception:
                    pass
                self._hk_stop.wait(0.01)
            try:
                user32.UnregisterHotKey(None, self.HOTKEY_ID)
            except Exception:
                pass
            if hook:
                try:
                    user32.UnhookWindowsHookEx(hook)
                except Exception:
                    pass

        def _teardown_hotkey(self):
            stop = getattr(self, "_hk_stop", None)
            if stop is not None:
                stop.set()
            thread = getattr(self, "_hk_thread", None)
            if thread is not None and thread.is_alive():
                thread.join(timeout=0.5)
            self._hk_thread = None

        def _is_foreground(self):
            """面板是不是此刻的前台窗口（含设置面板），决定快捷键是收起还是叫出来。"""
            hwnds = []
            try:
                hwnds.append(int(self.winId()))
            except Exception:
                pass
            sw = getattr(self, "_settings_win", None)
            if sw is not None:
                try:
                    if sw.isVisible():
                        hwnds.append(int(sw.winId()))
                except RuntimeError:
                    self._settings_win = None
            user32 = getattr(self, "_user32", None)
            if user32 is None or not hwnds:
                return self.isActiveWindow()
            try:
                fg = int(user32.GetForegroundWindow() or 0)
            except Exception:
                return self.isActiveWindow()
            return fg in hwnds

        def _is_topmost(self):
            return str(self.cfg.get("always_on_top", True)).lower() not in ("false", "0", "no")

        def _apply_z(self, hwnd, pos, activate=False):
            """挪 z 序：-1 置顶、-2 取消置顶、1 压到所有窗口底下。"""
            user32 = getattr(self, "_user32", None)
            if user32 is None or not hwnd:
                return False
            try:
                import ctypes

                flags = 0x0001 | 0x0002 | (0 if activate else 0x0010)
                user32.SetWindowPos(hwnd, ctypes.c_void_p(pos), 0, 0, 0, 0, flags)
                return True
            except Exception:
                return False

        def _sink_to_bottom(self):
            """再按快捷键：摘掉置顶再压到最底下，等于临时关掉「总在最前」。"""
            try:
                hwnd = int(self.winId())
            except Exception:
                hwnd = 0
            ok = False
            if hwnd:
                # 先摘 topmost，否则置顶窗口只会沉到置顶组的底部，仍压着普通窗口
                self._apply_z(hwnd, -2)
                ok = self._apply_z(hwnd, 1)
            sw = getattr(self, "_settings_win", None)
            if sw is not None:
                try:
                    if sw.isVisible():
                        sw_hwnd = int(sw.winId())
                        self._apply_z(sw_hwnd, -2)
                        self._apply_z(sw_hwnd, 1)
                except RuntimeError:
                    self._settings_win = None
            if not ok:
                self.hide()  # 拿不到 Win32 就退回隐藏，至少不会赖在上面
            self._hk_sunk = bool(ok)
            self._sync_pin_state()

        def _raise_over_all(self):
            """叫到最前：按配置恢复置顶，设置面板一起拎上来。"""
            self._hk_sunk = False
            try:
                hwnd = int(self.winId())
            except Exception:
                hwnd = 0
            if hwnd:
                self._apply_z(hwnd, -1)
                if not self._is_topmost():
                    # 平时没开置顶：临时顶 2.5 秒，不动用户的设置
                    QTimer.singleShot(2500, lambda: self._apply_z(hwnd, -2))
            self.raise_()
            self.activateWindow()
            self._sync_pin_state()
            sw = getattr(self, "_settings_win", None)
            if sw is not None:
                try:
                    if sw.isVisible():
                        self._apply_z(int(sw.winId()), -1)
                        sw.raise_()
                except RuntimeError:
                    self._settings_win = None

        def _hotkey_show_front(self):
            """第一段：把面板叫出来并压在最上层（不碰设置窗，别把配置面板顶到前面）。"""
            if self.isMinimized():
                self.showNormal()
            if not self.isVisible():
                self.show()
            if str(self.cfg.get("panel_hidden")).lower() in ("true", "1"):
                self.cfg["panel_hidden"] = False
                save_config(self.cfg)
            if not self._is_topmost():
                # 「总在最前」跟着快捷键走：按一下就是真的置顶，不是顶两秒
                self._set_always_on_top(True)
            self._ensure_visible()
            self._hk_sunk = False
            try:
                hwnd = int(self.winId())
            except Exception:
                hwnd = 0
            self._apply_z(hwnd, -1)  # 压到所有置顶窗之上
            self.raise_()
            self.activateWindow()
            self._sync_pin_state()
            self._hk_stage = 1

        def _hotkey_drop_top(self):
            """第二段：取消「总在最前」，面板留着但不再压别的窗口。"""
            if self._is_topmost():
                self._set_always_on_top(False)
            try:
                hwnd = int(self.winId())
            except Exception:
                hwnd = 0
            self._apply_z(hwnd, -2)  # 兜底把临时置顶也摘干净
            self._hk_sunk = False
            self._sync_pin_state()
            self._hk_stage = 2

        def _hotkey_hide(self):
            """第三段：把面板收起来。不写 panel_hidden，重启照常出现。"""
            self.hide()
            self._hk_stage = 0

        def _hotkey_fired(self):
            """快捷键三段轮：叫到最上层 → 取消总在最前 → 隐藏面板。"""
            if not self.isVisible() or self.isMinimized():
                self._hk_stage = 0
            stage = int(getattr(self, "_hk_stage", 0))
            if stage == 0:
                self._hotkey_show_front()
            elif stage == 1:
                self._hotkey_drop_top()
            else:
                self._hotkey_hide()

        def _hover_tick(self):
            """每 120ms 看一眼鼠标压没压住按钮，顺带决定要不要挂方向键钩子。"""
            pos = QCursor.pos()
            hit = None
            rect = None
            for tile in self.buttons.values():
                if not tile.isVisible():
                    continue
                tl = tile.mapToGlobal(tile.rect().topLeft())
                if (
                    tl.x() <= pos.x() < tl.x() + tile.width()
                    and tl.y() <= pos.y() < tl.y() + tile.height()
                ):
                    hit = tile
                    rect = (tl.x(), tl.y(), tile.width(), tile.height())
                    break
            self._hover_tile = hit
            self._hover_rect = rect
            if hit is not None:
                self._hover_time = time.monotonic()
            active = (
                hit is not None
                and bool(self.cfg.get("hover_activate", True))
                and not self._locked
            )
            self._hook_wanted = active

        def _apply_hover_nudge(self, dx, dy, step):
            """钩子线程收到方向键，回主线程挪按钮。"""
            tile = getattr(self, "_hover_tile", None)
            if tile is None:
                return
            self.nudge_tile(tile.siid, dx, dy, step)

        def _set_hover_activate(self, value: bool):
            self.cfg["hover_activate"] = bool(value)
            save_config(self.cfg)
            self._sync_check("_settings_hover_cb", value)

        def _title_flash(self, text, ms=2200):
            label = getattr(self, "title_label", None)
            if label is None:
                return
            label.setText(str(text))
            QTimer.singleShot(ms, self._update_title_hint)

        def _ask_hotkey(self):
            from PyQt6.QtWidgets import (
                QDialog,
                QDialogButtonBox,
                QVBoxLayout,
            )

            dialog = QDialog()
            dialog.setWindowTitle("呼出快捷键")
            dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            dialog.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
            layout = QVBoxLayout(dialog)
            layout.setContentsMargins(16, 14, 16, 14)
            layout.addWidget(
                QLabel(
                    "点进下面的框，按住 Ctrl / Alt / Shift / Win 再按一个键。\n"
                    "必须带修饰键；清空后点「确定」= 不用快捷键。\n"
                    "按键三段轮：叫到最上层 → 取消总在最前 → 隐藏面板。"
                )
            )
            edit = _GrabKeys(str(self.cfg.get("hotkey") or ""))
            layout.addWidget(edit)
            box = QDialogButtonBox(
                QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
            )
            box.accepted.connect(dialog.accept)
            box.rejected.connect(dialog.reject)
            layout.addWidget(box)
            dialog.setModal(True)
            dialog.show()
            self._place_dialog(dialog)
            dialog.raise_()
            dialog.activateWindow()
            edit.setFocus(Qt.FocusReason.OtherFocusReason)
            accepted = dialog.exec()
            seq = edit.text().strip()
            dialog.deleteLater()
            if not accepted:
                return
            if seq and not _parse_hotkey(seq)[1]:
                self._title_flash("这个组合不认，换个普通的键（字母/数字/F1-F12）", 4200)
                return
            self.cfg["hotkey"] = seq
            save_config(self.cfg)

            def _tell():
                if not seq:
                    self._title_flash("快捷键已清空")
                elif getattr(self, "_hotkey_ok", False):
                    self._title_flash(f"快捷键：{self.cfg.get('hotkey')}")
                else:
                    self._title_flash(
                        f"{self.cfg.get('hotkey')} 被别的软件占了，换一个", 4200
                    )

            # 热键线程每 50ms 看一次配置，400ms 后问它注册成没成
            QTimer.singleShot(450, _tell)

        # ---------------- 输入框
        def _place_dialog(self, dialog):
            """弹窗一律摆到面板左边，左边放不下就右边、再不行下方，总之别压在面板上。"""
            try:
                dialog.adjustSize()
                geo = self.frameGeometry()
                screen = QGuiApplication.screenAt(geo.center()) or QGuiApplication.primaryScreen()
                area = screen.availableGeometry() if screen is not None else geo
                w, h = dialog.width(), dialog.height()
                gap = 12
                x = geo.left() - gap - w
                y = geo.top() + (geo.height() - h) // 2
                if x < area.left():
                    right_x = geo.right() + gap
                    if right_x + w <= area.right():
                        x = right_x
                    else:
                        x = area.left() + max(0, (area.width() - w) // 2)
                        y = geo.bottom() + gap
                if y + h > area.bottom():
                    y = max(area.top(), area.bottom() - h)
                if y < area.top():
                    y = area.top()
                x = max(area.left(), min(x, area.right() - w))
                dialog.move(x, y)
            except Exception:
                pass

        def _ask_int(self, title, label, value, low, high, step=1):
            """独立的置顶输入框。

            面板本身是 Tool 窗口，带父的模态对话框会被压在它后面，
            看着就是"点了没反应、然后卡死"，所以这里干脆不挂父窗口。
            """
            dialog = QInputDialog()
            dialog.setWindowTitle(title)
            dialog.setLabelText(label)
            dialog.setInputMode(QInputDialog.InputMode.IntInput)
            dialog.setIntRange(int(low), int(high))
            dialog.setIntStep(int(step))
            dialog.setIntValue(int(value))
            dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            dialog.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
            dialog.setModal(True)
            dialog.show()
            self._place_dialog(dialog)
            dialog.raise_()
            dialog.activateWindow()
            accepted = dialog.exec()
            result = int(dialog.intValue())
            dialog.deleteLater()
            return result, bool(accepted)

        def _ask_text(self, title, label, value):
            dialog = QInputDialog()
            dialog.setWindowTitle(title)
            dialog.setLabelText(label)
            dialog.setInputMode(QInputDialog.InputMode.TextInput)
            dialog.setTextValue(str(value))
            dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            dialog.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
            dialog.setModal(True)
            dialog.show()
            self._place_dialog(dialog)
            dialog.raise_()
            dialog.activateWindow()
            accepted = dialog.exec()
            result = dialog.textValue()
            dialog.deleteLater()
            return result, bool(accepted)

        def _ask_grid(self):
            """面板留几乘几的格子，只决定可用范围，按钮可以摆在范围内任意位置。"""
            grid = self.cfg.setdefault("grid", {})
            cols_now = int(grid.get("cols", 3) or 3)
            rows_now = int(grid.get("rows", 3) or 3)
            text, ok = self._ask_text(
                "格子数量",
                f"先横后竖，用 × 隔开。\n现在：横 {cols_now} 列 × 竖 {rows_now} 行\n例如横向 4 个、竖向 3 个就填 4×3：",
                f"{cols_now}×{rows_now}",
            )
            if not ok:
                return
            import re

            nums = [int(n) for n in re.findall(r"\d+", str(text))]
            if len(nums) < 2:
                return
            cols = max(1, min(10, nums[0]))
            rows = max(1, min(10, nums[1]))
            grid["cols"] = cols
            grid["rows"] = rows
            save_config(self.cfg)
            self._layout_tiles()
            self._ensure_visible()

        def _set_locked(self, value: bool):
            self._locked = bool(value)
            self.settings.setValue("locked", "true" if self._locked else "false")
            self.cfg["locked"] = self._locked
            save_config(self.cfg)
            self.setCursor(
                Qt.CursorShape.ArrowCursor
                if self._locked
                else Qt.CursorShape.SizeAllCursor
            )
            self._update_title_hint()
            if getattr(self, "_grip", None) is not None:
                self._grip.setVisible(not self._locked)
            self._sync_check("_settings_lock_cb", self._locked)

        def _apply_style(self):
            self.setStyleSheet(self._qss())
            self._title_px_now = self._title_px()
            for button in self.buttons.values():
                repolish(button)
                button.update()
            repolish(self.dot)

        def _ensure_title_fit(self):
            """只有标题字号需要变时才重建 QSS，避免每次重排都全窗重绘。"""
            if self._title_px() != getattr(self, "_title_px_now", None):
                self._apply_style()

        def _set_bg_opacity(self, transparency: int):
            """参数是“透明度”，100 = 全透，0 = 不透明。"""
            transparency = max(0, min(100, int(transparency)))
            self.cfg["background_opacity"] = round(1 - transparency / 100, 2)
            save_config(self.cfg)
            self._apply_style()
            # 全透时阴影还挂在卡片上会留下一圈灰，必须关掉
            if getattr(self, "_shadow", None) is not None:
                self._shadow.setEnabled(transparency < 100)

        def _set_btn_opacity(self, transparency: int):
            """参数是“透明度”，100 = 按钮全透。"""
            transparency = max(0, min(100, int(transparency)))
            self.cfg["button_opacity"] = round(1 - transparency / 100, 2)
            save_config(self.cfg)
            self._apply_style()

        def set_scale(self, ratio):
            """整体缩放：格子、间距、字号一起变。最小 20%。"""
            self.scale = max(0.2, min(2.5, float(ratio)))
            self.cfg["scale"] = round(self.scale, 2)
            save_config(self.cfg)
            self._apply_style()
            self._layout_tiles()
            self._ensure_visible()
            self._place_grip()

        def zoom_by(self, step: int):
            self.set_scale(round(self.scale + step * 0.05, 2))

        def set_shape(self, shape):
            """正方形 / 圆形 / 横向 2:1 / 竖向 1:2 / 自定义 a:b。"""
            shape = str(shape or "square").lower()
            if shape not in ("square", "circle", "rect", "rect_v", "custom"):
                shape = "square"
            grid = self.cfg.setdefault("grid", {})
            if shape == "rect":
                grid["cell_width"], grid["cell_height"] = 88, 44
            elif shape == "rect_v":
                grid["cell_width"], grid["cell_height"] = 44, 88
            elif shape == "custom":
                grid["cell_width"], grid["cell_height"] = self._custom_base()
            else:
                grid["cell_width"], grid["cell_height"] = 60, 60
            self.cfg["shape"] = shape
            save_config(self.cfg)
            self._apply_style()
            self._layout_tiles()
            self._ensure_visible()

        def set_theme(self, name):
            """切换整体配色：清新亮色 / 深色金属。"""
            name = str(name or "fresh").lower()
            if name not in THEMES:
                name = "fresh"
            self.cfg["theme"] = name
            save_config(self.cfg)
            shadow = getattr(self, "_shadow", None)
            if shadow is not None:
                sr, sg, sb, sa = THEMES[name]["shadow"]
                shadow.setColor(QColor(sr, sg, sb, sa))
            self._apply_style()
            self._layout_tiles()
            self._ensure_visible()

        def set_font(self, size):
            """只改字号，不动格子大小。"""
            self.cfg["font_size"] = max(6, min(40, int(size)))
            save_config(self.cfg)
            self._apply_style()
            self._layout_tiles()

        def _ask_font(self):
            """手动填字号，想多大多小都行。"""
            current = int(float(self.cfg.get("font_size", 11) or 11))
            value, ok = self._ask_int("字体大小", "字号（6–40）：", current, 6, 40)
            if ok:
                self.set_font(value)

        def _ask_custom_shape(self):
            """自己填纵横比，例如 16:9、3:1 甚至 1:3。"""
            a, b = _parse_ratio(self.cfg.get("custom_ratio") or "3:1")
            text, ok = self._ask_text(
                "自定义按钮比例",
                "填 宽:高，例如 16:9、3:1、1:3（高度固定 44 像素，宽度按比例）",
                f"{a:g}:{b:g}",
            )
            if not ok:
                return
            got = _parse_ratio(text, (0.0, 0.0))
            if got[0] <= 0 or got[1] <= 0:
                self._title_flash("比例要写成 16:9 这样", 3000)
                return
            self.cfg["custom_ratio"] = f"{got[0]:g}:{got[1]:g}"
            self.set_shape("custom")
            self._title_flash(f"按钮比例 {self.cfg['custom_ratio']}", 2600)

        def set_tile_shape(self, siid, shape):
            """单个按钮的形状；传 global 就回到跟随整体。"""
            item = self._find(siid)
            if item is None:
                return
            shape = str(shape or "global").lower()
            if shape in ("square", "circle", "rect", "rect_v", "custom"):
                item["shape"] = shape
            else:
                item.pop("shape", None)
            save_config(self.cfg)
            self._layout_tiles()
            self._ensure_visible()

        def set_tile_scale(self, siid, ratio):
            """只放大/缩小这一个按钮。"""
            item = self._find(siid)
            if item is None:
                return
            item["scale"] = round(max(0.4, min(2.5, float(ratio))), 2)
            save_config(self.cfg)
            self._layout_tiles()
            self._ensure_visible()

        def _ask_tile_scale(self, siid):
            item = self._find(siid)
            if item is None:
                return
            current = int(round(float(item.get("scale", 1.0) or 1.0) * 100))
            value, ok = self._ask_int(
                "按钮大小", "这个按钮的大小（40–250，单位 %）：", current, 40, 250, 5
            )
            if ok:
                self.set_tile_scale(siid, value / 100)

        def _apply_tile_text(self, siid):
            item = self._find(siid)
            button = self.buttons.get(siid)
            if item is None or button is None:
                return
            button.set_text_style(
                item.get("font_size"), item.get("font_family"), item.get("font_color")
            )

        def set_tile_font(self, siid, size):
            """单个按钮的字号；传 0 回到跟随全局。"""
            item = self._find(siid)
            if item is None:
                return
            try:
                size = int(size)
            except (TypeError, ValueError):
                return
            if size <= 0:
                item.pop("font_size", None)
            else:
                item["font_size"] = max(5, min(80, size))
            save_config(self.cfg)
            self._apply_tile_text(siid)

        def set_tile_family(self, siid, family):
            """单个按钮的字体；传空回到全局字体。"""
            item = self._find(siid)
            if item is None:
                return
            family = str(family or "").strip()
            if family:
                item["font_family"] = family
            else:
                item.pop("font_family", None)
            save_config(self.cfg)
            self._apply_tile_text(siid)

        def set_tile_color(self, siid, color):
            """单个按钮的文字颜色；传空回到主题色。"""
            item = self._find(siid)
            if item is None:
                return
            color = str(color or "").strip().upper()
            if color:
                item["font_color"] = color
            else:
                item.pop("font_color", None)
            save_config(self.cfg)
            self._apply_tile_text(siid)

        def _reset_tile_text(self, siid):
            item = self._find(siid)
            if item is None:
                return
            for key in ("font_size", "font_family", "font_color"):
                item.pop(key, None)
            save_config(self.cfg)
            self._apply_tile_text(siid)

        def _reset_tile_style(self, siid):
            """把这个按钮的形状 / 大小 / 文字全部退回跟随主题。"""
            item = self._find(siid)
            if item is None:
                return
            for key in (
                "font_size",
                "font_family",
                "font_color",
                "shape",
                "scale",
                "custom_ratio",
                "text_dir",
            ):
                item.pop(key, None)
            save_config(self.cfg)
            self._apply_tile_text(siid)
            self._layout_tiles()
            self._ensure_visible()

        def _ask_tile_font(self, siid):
            item = self._find(siid)
            if item is None:
                return
            current = int(float(item.get("font_size", 0) or 0)) or int(
                float(self.cfg.get("font_size", 11) or 11)
            )
            value, ok = self._ask_int("按钮字号", "字号（5–80 px，0 = 跟随全局）：", current, 0, 80)
            if ok:
                self.set_tile_font(siid, value)

        def _ask_tile_color(self, siid):
            item = self._find(siid)
            if item is None:
                return
            current = QColor(str(item.get("font_color") or "#FFFFFF"))
            if not current.isValid():
                current = QColor("#FFFFFF")
            picked = self._ask_color_dialog(current, "按钮文字颜色")
            if picked is not None and picked.isValid():
                self.set_tile_color(siid, picked.name().upper())

        def _apply_tile_text_all(
            self,
            siid,
            size,
            family,
            color,
            shape=None,
            ratio=None,
            save=True,
            custom_ratio=None,
            text_dir=None,
        ):
            """字号 / 字体 / 颜色 / 形状 / 大小 / 自定义比例 / 文字方向一次写入；save=False 只做实时预览，不落盘。

            shape 传 None 表示不动形状，传 "global" 表示回到跟随整体；
            ratio 传 None 表示不动大小，传 0 表示回到跟随整体；
            custom_ratio 传 None 表示不动比例，传 "" 表示回到整体比例；
            text_dir 传 None 表示不动方向，传 "" 表示跟随形状，传 "h"/"v" 表示横排/竖排。
            """
            item = self._find(siid)
            if item is None:
                return
            try:
                size = int(size)
            except (TypeError, ValueError):
                size = 0
            if size > 0:
                item["font_size"] = max(5, min(80, size))
            else:
                item.pop("font_size", None)
            family = str(family or "").strip()
            if family and family != "跟随全局":
                item["font_family"] = family
            else:
                item.pop("font_family", None)
            color = str(color or "").strip().upper()
            if color:
                item["font_color"] = color
            else:
                item.pop("font_color", None)
            if shape is not None:
                shape = str(shape).strip().lower()
                if shape in ("square", "circle", "rect", "rect_v", "custom"):
                    item["shape"] = shape
                else:
                    item.pop("shape", None)
            if ratio is not None:
                try:
                    ratio = float(ratio)
                except (TypeError, ValueError):
                    ratio = 0.0
                if ratio > 0:
                    item["scale"] = round(max(0.4, min(2.5, ratio)), 2)
                else:
                    item.pop("scale", None)
            if custom_ratio is not None:
                text = str(custom_ratio).strip()
                a, b = _parse_ratio(text, (0.0, 0.0)) if text else (0.0, 0.0)
                if a > 0 and b > 0:
                    item["custom_ratio"] = f"{a:g}:{b:g}"
                else:
                    item.pop("custom_ratio", None)
            if text_dir is not None:
                direction = str(text_dir).strip().lower()
                if direction in ("h", "v"):
                    item["text_dir"] = direction
                else:
                    item.pop("text_dir", None)
            if save:
                save_config(self.cfg)
            self._apply_tile_text(siid)
            self._layout_tiles()
            self._ensure_visible()

        def _ask_color_dialog(self, base, title="按钮文字颜色"):
            """独立取色器：Tool + 置顶 + 摆在面板左边，否则会被置顶面板压住、点不动。"""
            from PyQt6.QtWidgets import QColorDialog

            picker = QColorDialog(base)
            picker.setWindowTitle(title)
            picker.setWindowFlags(
                Qt.WindowType.Tool
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.WindowCloseButtonHint
            )
            picker.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog, True)
            picker.setModal(True)
            picker.show()
            self._place_dialog(picker)
            picker.raise_()
            picker.activateWindow()
            accepted = picker.exec()
            picked = picker.currentColor()
            picker.deleteLater()
            return picked if accepted else None

        def _tile_text_dialog(self, siid):
            """单个按钮的样式窗口：形状 / 大小 / 字号 / 字体 / 颜色，改一点看到一点。"""
            from PyQt6.QtGui import QFontDatabase
            from PyQt6.QtWidgets import (
                QComboBox,
                QDialog,
                QDialogButtonBox,
                QHBoxLayout,
                QLabel,
                QLineEdit,
                QPushButton,
                QSpinBox,
                QVBoxLayout,
            )

            item = self._find(siid)
            if item is None:
                return
            name = str(item.get("name") or f"siid {siid}")

            orig_size = int(float(item.get("font_size", 0) or 0))
            orig_family = str(item.get("font_family") or "")
            orig_color = str(item.get("font_color") or "").upper()
            orig_shape = str(item.get("shape") or "")
            orig_ratio = float(item.get("scale") or 0)
            orig_custom = str(item.get("custom_ratio") or "")
            orig_dir = str(item.get("text_dir") or "")

            dlg = QDialog()
            dlg.setWindowTitle(f"按钮样式 · {name}")
            dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            dlg.setModal(True)
            dlg.setMinimumWidth(430)

            lay = QVBoxLayout(dlg)
            lay.setContentsMargins(18, 16, 18, 14)
            lay.setSpacing(11)

            row_shape = QHBoxLayout()
            row_shape.addWidget(QLabel("形状"))
            shape_combo = QComboBox()
            for key, label in (
                ("global", "跟随整体"),
                ("square", "正方形"),
                ("circle", "圆形"),
                ("rect", "横向 2:1 长方形"),
                ("rect_v", "竖向 1:2 长方形（文字竖排）"),
                ("custom", "自定义比例（下面自己填 a:b）"),
            ):
                shape_combo.addItem(label, key)
            shape_pos = shape_combo.findData(
                orig_shape
                if orig_shape in ("square", "circle", "rect", "rect_v", "custom")
                else "global"
            )
            shape_combo.setCurrentIndex(max(0, shape_pos))
            row_shape.addWidget(shape_combo, 1)
            lay.addLayout(row_shape)

            # 自定义比例：只属于这个按钮，跟整体比例互不影响
            global_ratio_text = str(self.cfg.get("custom_ratio") or "3:1")
            ratio_label = QLabel("比例")
            ratio_edit = QLineEdit(orig_custom or global_ratio_text)
            ratio_edit.setPlaceholderText(f"宽:高，例如 16:9（留空跟整体 {global_ratio_text}）")
            ratio_edit.setMinimumWidth(190)
            ratio_hint = QLabel(f"只改这个按钮；清空就用整体 {global_ratio_text}")
            ratio_hint.setStyleSheet("color:#8A93A0;")

            row_ratio = QHBoxLayout()
            row_ratio.addWidget(ratio_label)
            row_ratio.addWidget(ratio_edit, 1)
            lay.addLayout(row_ratio)
            lay.addWidget(ratio_hint)

            # 文字方向：竖排就是一行一个字，横竖长方形都能用
            row_dir = QHBoxLayout()
            row_dir.addWidget(QLabel("文字"))
            dir_combo = QComboBox()
            for key, label in (
                ("", "跟随形状（竖长方形才竖排）"),
                ("h", "横排"),
                ("v", "竖排（一个字一行）"),
            ):
                dir_combo.addItem(label, key)
            dir_pos = dir_combo.findData(orig_dir)
            dir_combo.setCurrentIndex(max(0, dir_pos))
            dir_combo.setMinimumWidth(190)
            row_dir.addWidget(dir_combo, 1)
            lay.addLayout(row_dir)

            row_scale = QHBoxLayout()
            row_scale.addWidget(QLabel("大小"))
            scale_combo = QComboBox()
            scale_combo.setEditable(True)
            scale_combo.addItem("跟随整体（100 %）", 0)
            for pct in (50, 75, 100, 125, 150, 200):
                scale_combo.addItem(f"{pct} %", pct)
            now_pct = int(round(orig_ratio * 100)) if orig_ratio > 0 else 0
            scale_pos = scale_combo.findData(now_pct)
            if scale_pos < 0:
                scale_combo.addItem(f"{now_pct} %", now_pct)
                scale_pos = scale_combo.count() - 1
            scale_combo.setCurrentIndex(max(0, scale_pos))
            scale_combo.setMinimumWidth(190)
            row_scale.addWidget(scale_combo, 1)
            lay.addLayout(row_scale)

            global_px = int(float(self.cfg.get("font_size", 11) or 11))

            row_size = QHBoxLayout()
            row_size.addWidget(QLabel("字号"))
            spin = QSpinBox()
            spin.setRange(0, 80)
            spin.setSuffix(" px")
            spin.setSpecialValueText(f"跟随全局（{global_px} px）")
            spin.setMinimumWidth(190)
            spin.setValue(max(0, int(float(item.get("font_size", 0) or 0))))
            row_size.addWidget(spin, 1)
            lay.addLayout(row_size)

            row_fam = QHBoxLayout()
            row_fam.addWidget(QLabel("字体"))
            combo = QComboBox()
            combo.setEditable(True)
            combo.addItem("跟随全局", "")
            seen = set()
            for family in sorted(QFontDatabase.families()):
                if family.startswith("@") or family in seen:
                    continue
                seen.add(family)
                combo.addItem(family, family)
            fam_now = str(item.get("font_family") or "")
            pos = combo.findData(fam_now) if fam_now else 0
            combo.setCurrentIndex(pos if pos >= 0 else 0)
            row_fam.addWidget(combo, 1)
            lay.addLayout(row_fam)

            state = {"color": orig_color}
            row_col = QHBoxLayout()
            row_col.addWidget(QLabel("颜色"))
            color_btn = QPushButton()
            color_btn.setMinimumHeight(30)
            color_btn.setCursor(Qt.CursorShape.PointingHandCursor)

            def repaint_color():
                code = state["color"]
                if code:
                    qc = QColor(code)
                    dark = (qc.red() * 299 + qc.green() * 587 + qc.blue() * 114) / 1000 < 150
                    color_btn.setText(f"{code}  （点击选择）")
                    color_btn.setStyleSheet(
                        f"background:{code}; color:{'#FFFFFF' if dark else '#1A1A1A'};"
                        "border:1px solid rgba(0,0,0,70); border-radius:7px;"
                    )
                else:
                    color_btn.setText("跟随主题  （点击选择）")
                    color_btn.setStyleSheet(
                        "border:1px solid rgba(0,0,0,70); border-radius:7px;"
                    )
                preview()

            def clear_color():
                state["color"] = ""
                repaint_color()

            def pick_color():
                if state["color"]:
                    base = QColor(state["color"])
                else:
                    base = QColor(str(THEMES[self._theme()].get("on_text") or "#FFFFFF"))
                if not base.isValid():
                    base = QColor("#FFFFFF")
                got = self._ask_color_dialog(base, f"文字颜色 · {name}")
                if got is not None and got.isValid():
                    state["color"] = got.name().upper()
                    repaint_color()

            def scale_pct():
                text = str(scale_combo.currentText()).strip()
                if "跟随" in text:
                    return 0
                digits = "".join(ch for ch in text if ch.isdigit())
                return int(digits) if digits else 0

            def ratio_value():
                """这个按钮自己的比例；留空返回 ""，非法也返回 ""。"""
                text = str(ratio_edit.text()).strip()
                if not text:
                    return ""
                a, b = _parse_ratio(text, (0.0, 0.0))
                if a > 0 and b > 0:
                    return f"{a:g}:{b:g}"
                return ""

            def current_values():
                family = combo.currentData()
                if family is None:
                    family = combo.currentText().strip()
                    if family == "跟随全局":
                        family = ""
                pct = scale_pct()
                ratio = pct / 100.0 if pct > 0 else 0.0
                return (
                    int(spin.value()),
                    family,
                    state["color"],
                    str(shape_combo.currentData() or "global"),
                    ratio,
                    ratio_value(),
                    str(dir_combo.currentData() or ""),
                )

            def sync_ratio_row():
                is_custom = str(shape_combo.currentData() or "") == "custom"
                ratio_label.setVisible(is_custom)
                ratio_edit.setVisible(is_custom)
                ratio_hint.setVisible(is_custom)
                if is_custom:
                    dlg.adjustSize()

            def preview():
                # 实时预览：只改内存并重绘，不动配置文件
                vals = current_values()
                self._apply_tile_text_all(
                    siid, vals[0], vals[1], vals[2], vals[3], vals[4],
                    save=False, custom_ratio=vals[5], text_dir=vals[6],
                )

            repaint_color()
            color_btn.clicked.connect(pick_color)
            row_col.addWidget(color_btn, 1)
            follow_btn = QPushButton("跟随主题")
            follow_btn.clicked.connect(clear_color)
            row_col.addWidget(follow_btn)
            lay.addLayout(row_col)

            spin.valueChanged.connect(lambda _v=0: preview())
            combo.currentIndexChanged.connect(lambda _i=0: preview())
            combo.currentTextChanged.connect(lambda _t="": preview())
            shape_combo.currentIndexChanged.connect(
                lambda _i=0: (sync_ratio_row(), preview())
            )
            ratio_edit.textChanged.connect(lambda _t="": preview())
            ratio_edit.editingFinished.connect(preview)
            dir_combo.currentIndexChanged.connect(lambda _i=0: preview())
            scale_combo.currentIndexChanged.connect(lambda _i=0: preview())
            scale_combo.activated.connect(lambda _i=0: preview())
            scale_combo.lineEdit().editingFinished.connect(preview)
            sync_ratio_row()

            tip = QLabel("改动会立刻显示在按钮上；取消则还原。")
            tip.setStyleSheet("color:#8A93A0;")
            lay.addWidget(tip)

            box = QDialogButtonBox()
            ok_btn = box.addButton("确定", QDialogButtonBox.ButtonRole.AcceptRole)
            box.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
            reset_btn = box.addButton("恢复默认样式", QDialogButtonBox.ButtonRole.ResetRole)
            ok_btn.setDefault(True)
            box.accepted.connect(dlg.accept)
            box.rejected.connect(dlg.reject)

            def on_reset():
                spin.setValue(0)
                combo.setCurrentIndex(0)
                state["color"] = ""
                shape_combo.setCurrentIndex(0)
                scale_combo.setCurrentIndex(0)
                ratio_edit.clear()
                dir_combo.setCurrentIndex(0)
                sync_ratio_row()
                repaint_color()

            reset_btn.clicked.connect(on_reset)
            lay.addWidget(box)

            dlg.show()
            self._place_dialog(dlg)
            dlg.raise_()
            dlg.activateWindow()
            self._editing_tile = siid
            accepted = dlg.exec()
            self._editing_tile = None
            if accepted:
                vals = current_values()
                if vals[3] == "custom" and not vals[5]:
                    self._title_flash("比例要写成 16:9 这样，这个按钮先按整体比例", 3400)
                self._apply_tile_text_all(
                    siid, vals[0], vals[1], vals[2], vals[3], vals[4],
                    save=True, custom_ratio=vals[5], text_dir=vals[6],
                )
            else:
                # 取消就退回打开时的样子
                self._apply_tile_text_all(
                    siid,
                    orig_size,
                    orig_family,
                    orig_color,
                    orig_shape or "global",
                    orig_ratio,
                    save=False,
                    custom_ratio=orig_custom,
                    text_dir=orig_dir,
                )
            dlg.deleteLater()

        def _set_autostart(self, value: bool):
            try:
                set_autostart(bool(value))
                self.dot.setToolTip("已设为开机自启" if value else "已取消开机自启")
            except Exception as exc:
                self.dot.setToolTip(f"设置开机自启失败：{exc}")
            self._sync_check("_settings_auto_cb", value)

        def _set_service(self, value: bool):
            """装 / 卸守护服务，要管理员，走 UAC 单独起一个自己做。"""
            mod = service_module()
            if mod is None:
                self.dot.setToolTip("服务模块不可用")
                return
            action_word = "安装" if value else "卸载"
            if mod.elevate(["--service-install"] if value else ["--service-uninstall"]):
                self.dot.setToolTip(f"正在{action_word}守护服务…")
            else:
                self.dot.setToolTip(f"{action_word}需要管理员权限，已取消")
            QTimer.singleShot(3000, self._refresh_service_state)

        def _refresh_service_state(self):
            mod = service_module()
            if mod is None:
                return
            try:
                _code, text = mod.state()
                alive = mod.installed()
            except Exception:
                return
            self.dot.setToolTip(f"守护服务：{text}")
            for act in (
                getattr(self, "_last_service_action", None),
                getattr(self, "_tray_service_action", None),
                getattr(self, "_settings_service_cb", None),
            ):
                if act is not None and act.isChecked() != alive:
                    act.blockSignals(True)
                    act.setChecked(alive)
                    act.blockSignals(False)

        def _apply_header_visibility(self, keep_anchor=False):
            """标题栏和分隔线可以整条藏起来，只剩按钮。

            keep_anchor=True 时把窗口往上顶标题那么高，让按钮留在原来那行，
            用户点了「隐藏标题栏」看到的只是顶端收起来，而不是整块往上跳。
            """
            show = str(self.cfg.get("show_header", True)).lower() not in ("false", "0", "no")
            before = None
            card = getattr(self, "_card", None)
            if keep_anchor and card is not None:
                before = card.mapToGlobal(card.rect().topLeft())
            if getattr(self, "_header_bar", None) is not None:
                self._header_bar.setVisible(show)
            if getattr(self, "_sep_line", None) is not None:
                self._sep_line.setVisible(show)
            self.adjustSize()
            if before is not None and card is not None:
                after = card.mapToGlobal(card.rect().topLeft())
                dy = after.y() - before.y()
                if dy:
                    self.move(self.x(), self.y() - dy)

        def _set_header(self, value: bool):
            self.cfg["show_header"] = bool(value)
            save_config(self.cfg)
            self._apply_header_visibility(keep_anchor=True)
            self._ensure_visible()
            act = getattr(self, "_tray_header_action", None)
            if act is not None and act.isChecked() != bool(value):
                act.blockSignals(True)
                act.setChecked(bool(value))
                act.blockSignals(False)
            self._sync_check("_settings_header_cb", value)

        def _set_always_on_top(self, value: bool):
            """是否压在其他窗口之上。改窗口标志会把窗口藏起来，所以存一份几何再补 show。"""
            value = bool(value)
            self.cfg["always_on_top"] = value
            save_config(self.cfg)
            geo = self.geometry()
            visible = self.isVisible()
            flags = self.windowFlags()
            if value:
                flags = flags | Qt.WindowType.WindowStaysOnTopHint
            else:
                flags = flags & ~Qt.WindowType.WindowStaysOnTopHint
            self.setWindowFlags(flags)
            self.setGeometry(geo)
            self._hk_sunk = False  # 手动改过置顶，快捷键状态跟着归零
            if visible:
                self.show()
                self.raise_()
            self._ensure_visible()
            self._sync_check("_settings_top_cb", value)

        def _update_title_hint(self):
            base = str(self.cfg.get("title") or "显示器电源")
            self.title_label.setText(base + ("  🔒" if self._locked else ""))

        def _refresh_now(self):
            if self._poller is not None:
                self._poller.request_now = True

        def _relogin_now(self):
            """重新登录：换票要连小米服务器，可能十几秒，扔线程里跑，别冻界面。"""
            if getattr(self, "_relogin_busy", False):
                return
            self._relogin_busy = True
            self._title_flash("正在重新登录米家…", 9000)

            def work():
                ok, msg = True, ""
                try:
                    self.client.invalidate()
                    self.client.relogin()
                except Exception as exc:
                    ok, msg = False, f"{exc.__class__.__name__}: {exc}"
                self.relogin_done.emit(ok, msg)

            threading.Thread(target=work, daemon=True).start()

        def _on_relogin_done(self, ok, message):
            self._relogin_busy = False
            if ok:
                self._set_online(True)
                self._title_flash("已重新登录", 2200)
                self._refresh_now()
            else:
                self._set_online(False)
                self.dot.setToolTip(message[:300])
                self._title_flash(f"重新登录失败：{message[:60]}", 6000)

        def _apply_account(self, user_id, pass_token, did):
            """设置页里手填的账号三项：存盘、换客户端、重开轮询。"""
            user_id = str(user_id or "").strip()
            pass_token = str(pass_token or "").strip()
            did = str(did or "").strip()
            if not (user_id and pass_token and did):
                self._title_flash("账号 ID、通行证、设备号三项都要填", 4000)
                return False
            try:
                from cloud import MiCloudClient
            except Exception as exc:
                self._title_flash(f"云模块加载失败：{exc}", 4200)
                return False
            self.cfg["user_id"] = user_id
            self.cfg["pass_token"] = pass_token
            self.cfg["did"] = did
            save_config(self.cfg)
            self._stop_poller()
            self.state_map = {}
            self.client = MiCloudClient(user_id, pass_token, did)
            # 换了账号别用别人的旧票子，先清缓存再从 passToken 换一遍
            try:
                self.client.invalidate()
            except Exception:
                pass
            if self.tile_list:
                self._poller = Poller(
                    self.client,
                    [int(item["siid"]) for item in self.tile_list],
                    self.cfg.get("refresh_interval", 15),
                    self,
                )
                self._poller.states_ready.connect(self._on_states)
                self._poller.failed.connect(self._on_failed)
                self._poller.start()
            self._title_flash("账户已更新，正在重新连接…", 3000)
            return True

        def _choose_channels_dialog(self, parent, found):
            """云端读出的一堆开关里，哪些真放到面板上：先给张勾选单。

            有些 siid 读得到布尔值，但实体上那一路根本没孔（或者是灯、USB 之类），
            直接全加会多出一个按不动的空按钮，所以让人自己勾。
            """
            from PyQt6.QtWidgets import (
                QCheckBox,
                QDialog,
                QHBoxLayout,
                QLabel,
                QPushButton,
                QVBoxLayout,
            )

            pick = QDialog(parent)
            pick.setWindowTitle("认出这些开关")
            pick.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            pick.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
            box_lay = QVBoxLayout(pick)
            box_lay.setContentsMargins(16, 14, 16, 14)
            box_lay.setSpacing(6)

            head = QLabel(
                f"云端读出 {len(found)} 路开关，下面打勾的会加到面板上；"
                "实体上没接东西的那一路把勾去掉。"
            )
            head.setWordWrap(True)
            head.setMinimumWidth(340)
            box_lay.addWidget(head)

            boxes = []
            for siid_now in found:
                item = self._find(int(siid_now))
                if item is None:
                    box = QCheckBox(f"siid {siid_now} · 还没加到面板，要不要加")
                    box.setChecked(True)
                else:
                    name = str(item.get("name") or "").strip() or "未命名"
                    extra = "，面板上隐藏着" if item.get("hidden") else ""
                    box = QCheckBox(f"siid {siid_now} · {name}（已经在面板上{extra}）")
                    box.setChecked(False)
                    box.setEnabled(False)
                boxes.append((int(siid_now), box))
                box_lay.addWidget(box)

            picked = QHBoxLayout()
            ok_btn = QPushButton("加入勾选的")
            cancel_btn = QPushButton("都不加")
            ok_btn.clicked.connect(pick.accept)
            cancel_btn.clicked.connect(pick.reject)
            picked.addWidget(ok_btn, 1)
            picked.addWidget(cancel_btn, 1)
            box_lay.addSpacing(4)
            box_lay.addLayout(picked)

            pick.adjustSize()
            geo = self.frameGeometry()
            screen = QGuiApplication.screenAt(geo.center()) or QGuiApplication.primaryScreen()
            area = screen.availableGeometry() if screen is not None else None
            if area is not None:
                pick.move(
                    area.left() + max(0, (area.width() - pick.width()) // 2),
                    area.top() + max(0, (area.height() - pick.height()) // 2),
                )
            if pick.exec() != QDialog.DialogCode.Accepted:
                return None
            return [siid for siid, box in boxes if box.isChecked()]

        def _tile_test_dialog(self, parent=None):
            """「按钮测试与备注」独立小窗。

            识别、轮询、备注这一坨塞进常规页会把右栏顶出滚动条，所以单开一扇；
            不开模态 —— 闪灯的时候得能看见面板，好对着口子填名字。
            """
            from PyQt6.QtWidgets import (
                QCheckBox,
                QDialog,
                QHBoxLayout,
                QLabel,
                QLayout,
                QLineEdit,
                QPushButton,
                QVBoxLayout,
                QWidget,
            )

            dlg = QDialog(parent)
            dlg.setWindowTitle("按钮测试与备注")
            dlg.setMinimumWidth(520)
            dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            dlg.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
            lay = QVBoxLayout(dlg)
            lay.setContentsMargins(16, 14, 16, 14)
            lay.setSpacing(6)
            # 窗口永远按内容撑大小：识别完多了几行就自己长高，绝不出滚动条
            lay.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)

            def _fit_to_screen():
                """按内容长高之后，把窗口拉回屏幕里，别让最后一行掉到屏幕外。"""
                dlg.adjustSize()
                geo = self.frameGeometry()
                screen = (
                    QGuiApplication.screenAt(geo.center()) or QGuiApplication.primaryScreen()
                )
                area = screen.availableGeometry() if screen is not None else None
                if area is None:
                    return
                x = min(max(dlg.x(), area.left()), area.right() - dlg.width())
                y = min(max(dlg.y(), area.top()), area.bottom() - dlg.height())
                dlg.move(x, y)

            head = QLabel("按钮顺序与备注")
            head.setStyleSheet("color:#8A93A0; font-weight:600;")
            lay.addWidget(head)

            tip = QLabel(
                "换了别的插排也不用数孔：点「识别并添加」自己问出有几路、把按键补齐，"
                "然后挨个闪一遍；对着变灯的那个口填备注，最后点「保存备注」。\n"
                "备注就是「这个孔接的是什么」。按钮上的字默认跟备注一样，"
                "所以改备注面板按钮也跟着改；单独改过按钮名的（「单个按钮样式 → 按钮样式」"
                "或右键「重命名…」）就只存备注，按钮字不动。\n"
                "左边的小勾是「设置里列出」：不勾只在设置页里藏起来，面板上的按钮照旧显示。"
            )
            tip.setStyleSheet("color:#7C8698; font-size:11px;")
            tip.setWordWrap(True)
            tip.setMinimumWidth(500)
            lay.addWidget(tip)

            host = QWidget()
            host_lay = QVBoxLayout(host)
            host_lay.setContentsMargins(0, 4, 0, 0)
            host_lay.setSpacing(4)
            lay.addWidget(host)
            edits = {}

            def build_rows():
                """按当前按钮重排这几行，自动加完按键之后就地刷新。"""
                edits.clear()
                while host_lay.count():
                    old = host_lay.takeAt(0)
                    widget = old.widget()
                    if widget is not None:
                        widget.deleteLater()
                    else:
                        child = old.layout()
                        if child is not None:
                            child.deleteLater()
                # 顺序按 siid 从小到大：新装的程序里什么配置都没有，
                # 也只有设备自己的通道号是稳定的，不能跟着面板摆放顺序走
                ordered = sorted(
                    self.tile_list, key=lambda it: int(it.get("siid") or 0)
                )
                for index, item in enumerate(ordered, start=1):
                    siid_now = int(item["siid"])
                    line = QHBoxLayout()
                    line.setSpacing(6)
                    show_cb = QCheckBox()
                    show_cb.setChecked(not item.get("setting_hidden"))
                    show_cb.setFixedWidth(20)
                    show_cb.setToolTip(
                        "勾上＝设置页里列着这一路（下拉、任务栏页都能选到它）\n"
                        "不勾＝只在设置里藏起来，面板上的按钮照样显示、照样能用"
                    )
                    btn_name = str(item.get("name") or f"第 {siid_now} 路")
                    note_now = str(item.get("note") or "")
                    # 按钮字和备注一样时不重复写；单独改过按钮名才在标题上点出来
                    same = (not note_now) or btn_name == note_now
                    cap_text = f"第 {index} 路 · siid {siid_now}"
                    extra = ""
                    if not same:
                        extra = f" · 按钮「{btn_name}」"
                        cap_text += extra
                    cap = QLabel(cap_text)
                    cap.setMinimumWidth(150)
                    cap.setToolTip(
                        "这一路的 siid；按钮上现在写的是「%s」\n面板上%s"
                        % (
                            btn_name,
                            "不显示" if item.get("hidden") else "显示着",
                        )
                    )
                    if item.get("hidden"):
                        cap.setToolTip("这一路的按钮在面板上被藏起来了，设置页里照常列着")
                    if item.get("setting_hidden"):
                        cap.setText(f"第 {index} 路 · siid {siid_now}（设置里不显示）")
                        cap.setStyleSheet("color:#6E7787;")
                    # 备注＝这个孔接的啥；按钮上的字默认跟它一样，单独改过名就各走各的
                    edit = QLineEdit(note_now)
                    edit.setPlaceholderText("备注：这个孔接的是什么")
                    edit.setMaximumWidth(200)
                    flash = QPushButton("闪一下")
                    flash.setFixedWidth(64)
                    flash.setToolTip(f"siid {siid_now}：断电 3 秒再通电，看哪个插孔跟着变")
                    flash.clicked.connect(lambda _checked=False, s=siid_now: self._blink(s))

                    def on_show(checked, s=siid_now, c=cap, i=index, extra=extra):
                        self._set_tile_listed(s, bool(checked))
                        c.setText(
                            "第 %d 路 · siid %d%s%s"
                            % (i, s, extra, "" if checked else "（设置里不显示）")
                        )
                        c.setStyleSheet("" if checked else "color:#6E7787;")

                    show_cb.toggled.connect(on_show)
                    edits[siid_now] = edit
                    line.addWidget(show_cb)
                    line.addWidget(cap)
                    line.addWidget(edit, 1)
                    line.addWidget(flash)
                    host_lay.addLayout(line)
                if not ordered:
                    empty = QLabel("面板上还没有按钮，点下面的「识别并添加」。")
                    empty.setStyleSheet("color:#7C8698;")
                    host_lay.addWidget(empty)

            build_rows()

            status = QLabel("点「识别并添加」先认出这台设备有几路；认完会自动挨个闪一遍。")
            status.setStyleSheet("color:#7C8698; font-size:11px;")
            status.setWordWrap(True)
            lay.addWidget(status)

            add_btn = QPushButton("识别并添加")
            poll_btn = QPushButton("轮询测试")
            save_btn = QPushButton("保存备注")
            action_line = QHBoxLayout()
            action_line.setSpacing(8)
            for btn in (add_btn, poll_btn, save_btn):
                action_line.addWidget(btn, 1)
            lay.addLayout(action_line)

            close_btn = QPushButton("关闭")
            close_btn.setFixedWidth(88)
            close_btn.clicked.connect(dlg.accept)
            close_line = QHBoxLayout()
            close_line.addStretch(1)
            close_line.addWidget(close_btn)
            lay.addLayout(close_line)

            def save_remarks():
                pairs = {s: e.text().strip() for s, e in edits.items()}
                changed, followed = self._apply_remarks(pairs)
                if not changed:
                    self._title_flash("备注没有改动", 1800)
                    return
                if followed:
                    self._title_flash(f"已保存 {changed} 条备注，{followed} 个按钮跟着改了字", 2400)
                else:
                    self._title_flash(f"已保存 {changed} 条备注", 2200)

            save_btn.clicked.connect(save_remarks)

            poll_state = {"thread": None}
            probe_state = {"thread": None}

            def _poll_running():
                thread = poll_state["thread"]
                try:
                    return thread is not None and thread.isRunning()
                except RuntimeError:
                    poll_state["thread"] = None
                    return False

            def _stop_poll():
                thread = poll_state["thread"]
                if thread is None:
                    return
                try:
                    thread.stop()
                    thread.wait(1500)
                except RuntimeError:
                    pass
                poll_state["thread"] = None

            def _poll_progress(index, total, name):
                try:
                    status.setText(f"正在测 {index}/{total}：{name} —— 看哪个插孔在变")
                except RuntimeError:
                    pass

            def _poll_finished(message):
                thread = poll_state["thread"]
                poll_state["thread"] = None
                if thread is not None:
                    try:
                        thread.wait(1500)  # 收干净再放掉，别让线程在退出时还挂着
                    except RuntimeError:
                        pass
                try:
                    poll_btn.setText("轮询测试")
                    if message.startswith("轮询结束"):
                        status.setText(
                            "轮询结束。哪一路对应哪个口记下来，填进备注再点「保存备注」。"
                        )
                    elif message == "已停止":
                        status.setText("已停止轮询。")
                    else:
                        status.setText(f"轮询中断：{message[:160]}")
                except RuntimeError:
                    pass

            def start_poll():
                if _poll_running():
                    _stop_poll()
                    poll_btn.setText("正在停…")
                    return
                targets = [
                    (
                        int(item["siid"]),
                        str(
                            item.get("note")
                            or item.get("name")
                            or f"第 {int(item['siid'])} 路"
                        ),
                    )
                    for item in self.tile_list
                    if not item.get("hidden")
                ]
                if not targets:
                    status.setText("面板上还没有按钮，先点「识别并添加」。")
                    return
                thread = _PollTest(self.client, targets, dict(self.state_map), 2.0)
                self._poll_thread = thread  # 挂住，别让线程被回收
                poll_state["thread"] = thread
                thread.progress.connect(_poll_progress)
                thread.done.connect(_poll_finished)
                poll_btn.setText("停止轮询")
                status.setText("开始轮询，每一路断 2 秒再恢复…")
                thread.start()

            poll_btn.clicked.connect(start_poll)

            def _choose_channels(found, new_siids):
                return self._choose_channels_dialog(dlg, found)

            def _auto_add_channels():
                thread = probe_state["thread"]
                try:
                    if thread is not None and thread.isRunning():
                        return
                except RuntimeError:
                    probe_state["thread"] = None
                status.setText("正在问云端这个设备有几路开关…")
                add_btn.setEnabled(False)
                probe = _ChannelProbe(self.client, 20)
                self._channel_probe = probe  # 挂住，别让线程被回收
                probe_state["thread"] = probe

                def _on_found(found, error):
                    try:
                        add_btn.setEnabled(True)
                        probe_state["thread"] = None
                        if error:
                            status.setText(f"没读出来：{error[:160]}")
                            return
                        if not found:
                            status.setText("一路都没读到：先确认设备在线、账号能读状态。")
                            return
                        known = {int(item["siid"]) for item in self.tile_list}
                        new_siids = [int(s) for s in found if int(s) not in known]
                        if new_siids:
                            keep = _choose_channels(found, new_siids)
                            if keep is None:
                                status.setText("这次没往面板上加，按钮保持原样。")
                                return
                        else:
                            keep = []
                        added = self._auto_add_siids(keep) if keep else []
                        build_rows()
                        _fit_to_screen()
                        if added:
                            status.setText(
                                f"认出 {len(found)} 路，新补 {len(added)} 个按键；"
                                "马上挨个闪一遍，看清哪个口对应哪个再填备注。"
                            )
                        else:
                            status.setText(
                                f"认出 {len(found)} 路，按钮都已经有了，直接轮询一遍。"
                            )
                        start_poll()
                    except RuntimeError:
                        pass

                probe.done.connect(_on_found)
                probe.start()

            add_btn.clicked.connect(_auto_add_channels)

            def _closed(_result=0):
                _stop_poll()

            dlg.finished.connect(_closed)

            dlg.adjustSize()
            self._test_dialog = dlg  # 从托盘/设置都能开，别被回收
            # 摆在屏幕正中间（面板所在那块屏），不再贴着面板边上
            geo = self.frameGeometry()
            screen = QGuiApplication.screenAt(geo.center()) or QGuiApplication.primaryScreen()
            area = screen.availableGeometry() if screen is not None else None
            if area is not None:
                dlg.move(
                    area.left() + max(0, (area.width() - dlg.width()) // 2),
                    area.top() + max(0, (area.height() - dlg.height()) // 2),
                )
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
            return dlg

        def _account_help(self, parent, uid_edit, token_edit, did_edit):
            """「获取信息…」：怎么从浏览器里抄账号和通行证，再从设备列表里挑 did。"""
            from PyQt6.QtWidgets import (
                QComboBox,
                QDialog,
                QHBoxLayout,
                QLabel,
                QPushButton,
                QVBoxLayout,
            )

            dlg = QDialog(parent)
            dlg.setWindowTitle("米家账户信息怎么取")
            dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            dlg.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
            lay = QVBoxLayout(dlg)
            lay.setContentsMargins(16, 14, 16, 14)
            lay.setSpacing(8)

            steps = QLabel(
                "1. 用浏览器（推荐无痕窗口）打开 i.mi.com，登录要用的那个小米账号。\n"
                "2. 按 F12 打开开发者工具 → 应用 / Application → 存储 → Cookie → "
                "https://account.xiaomi.com。\n"
                "3. 复制 userId 那一行，填到「账号 ID」。\n"
                "4. 复制 passToken 那一行（很长），填到「通行证」。这是登录凭据，别外发。\n"
                "5. 设备号不用抄：下面点「读取设备列表」，挑出插排那一台，点「填入设备号」。\n"
                "6. 回到设置点「应用并重连」，状态点变绿就通了。"
            )
            steps.setWordWrap(True)
            steps.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            steps.setMinimumWidth(470)
            steps.setMaximumWidth(520)
            lay.addWidget(steps)

            pick = QComboBox()
            pick.setMinimumWidth(320)
            pick.addItem("还没读设备列表", "")
            status = QLabel("")
            status.setStyleSheet("color:#7C8698; font-size:11px;")
            status.setWordWrap(True)

            load_btn = QPushButton("读取设备列表")
            fill_btn = QPushButton("填入设备号")
            fill_btn.setEnabled(False)

            def _filled(button, on):
                try:
                    button.setEnabled(on)
                except RuntimeError:
                    pass

            def _on_items(items, error):
                if error:
                    status.setText(f"没读到：{error[:160]}")
                    _filled(fill_btn, False)
                    return
                pick.clear()
                for item in items:
                    name = item.get("name") or item.get("model") or "未命名设备"
                    dot_on = "在线" if item.get("online") else "离线"
                    pick.addItem(f"{name} · {dot_on} · {item.get('did')}", item.get("did"))
                if not items:
                    pick.addItem("这个账号下没有设备", "")
                    status.setText("账号能登进去，但设备列表是空的。")
                    _filled(fill_btn, False)
                    return
                status.setText(f"读到 {len(items)} 台设备，挑插排那一台再点「填入设备号」。")
                _filled(fill_btn, True)
                cur = did_edit.text().strip()
                if cur:
                    for idx in range(pick.count()):
                        if str(pick.itemData(idx) or "") == cur:
                            pick.setCurrentIndex(idx)
                            break

            def _load():
                uid = uid_edit.text().strip() or str(self.cfg.get("user_id") or "")
                token = token_edit.text().strip() or str(self.cfg.get("pass_token") or "")
                if not (uid and token):
                    status.setText("先把上面填的「账号 ID」和「通行证」填好，再来读设备。")
                    return
                status.setText("正在读设备列表…")
                _filled(load_btn, False)
                probe = _AccountProbe(uid, token, dlg)
                self._probe_thread = probe  # 挂住，别让线程被回收

                def _done(items, error):
                    _filled(load_btn, True)
                    _on_items(items, error)

                probe.done.connect(_done)
                probe.start()

            def _fill():
                did = pick.currentData()
                if did:
                    did_edit.setText(str(did))
                    status.setText("设备号已经填进设置里了，记得点「应用并重连」。")

            load_btn.clicked.connect(_load)
            fill_btn.clicked.connect(_fill)
            pick.currentIndexChanged.connect(
                lambda _i: _filled(fill_btn, bool(pick.currentData()))
            )

            line = QHBoxLayout()
            line.setSpacing(8)
            line.addWidget(load_btn)
            line.addWidget(fill_btn)
            line.addStretch(1)
            lay.addWidget(pick)
            lay.addLayout(line)
            lay.addWidget(status)

            close = QPushButton("知道了")
            close.clicked.connect(dlg.accept)
            ok_line = QHBoxLayout()
            ok_line.addStretch(1)
            ok_line.addWidget(close)
            lay.addLayout(ok_line)

            dlg.setModal(True)
            dlg.setMinimumWidth(520)
            dlg.adjustSize()
            dlg.show()
            self._place_dialog(dlg)
            dlg.raise_()
            dlg.activateWindow()
            dlg.exec()
            dlg.deleteLater()

        def _stop_poll_thread(self):
            """设置窗里的「轮询测试 / 识别并添加」线程，退出前收干净。"""
            thread = getattr(self, "_poll_thread", None)
            if thread is not None:
                try:
                    thread.stop()
                    thread.wait(1500)
                except RuntimeError:
                    pass
                self._poll_thread = None
            probe = getattr(self, "_channel_probe", None)
            if probe is not None:
                try:
                    probe.wait(1500)
                except RuntimeError:
                    pass
                self._channel_probe = None

        def _quit(self):
            from PyQt6.QtWidgets import QApplication as _App

            # 装了守护服务的话，主动退出要留个"别再拉起"的记号
            mod = service_module()
            try:
                if mod is not None and mod.installed():
                    mod.set_pause()
            except Exception:
                pass
            self._save_position(immediate=True)
            self._stop_poller()
            self._stop_poll_thread()
            _App.quit()

        def closeEvent(self, event):
            self._save_position(immediate=True)
            self._stop_poller()
            self._stop_poll_thread()
            self._teardown_hotkey()
            event.accept()

    app = QApplication(sys.argv)
    app.setApplicationName("显示器电源面板")
    app.setFont(QFont("Microsoft YaHei UI", 9))

    # 第一次用（还没填账号）：先弹出引导窗，别让程序一声不响地退出
    if not (cfg.get("user_id") and cfg.get("pass_token") and cfg.get("did")):
        if not first_run_setup(cfg):
            return 0

    # 面板起来了，把上次"主动退出"的暂停记号清掉，守护服务可以继续看家
    mod = service_module()
    if mod is not None:
        mod.clear_pause()

    # 已经开了自启的话，顺手把注册表里的路径刷成当前 exe 位置
    if autostart_enabled():
        try:
            set_autostart(True)
        except Exception:
            pass

    panel = Panel(cfg)
    panel.start()

    if "--busy-hang-test" in sys.argv:
        # 自检用：把云端调用换成永远不返回，确认按钮会不会自己解锁
        import time as _bt

        class _HangCloud:
            def get_props(self, siids):
                return {int(s): True for s in siids}

            def set_prop(self, siid, on):
                _bt.sleep(600)

        _siid = next(iter(panel.buttons), 2) if panel.buttons else 2
        panel.client = _HangCloud()
        if getattr(panel, "_poller", None) is not None:
            panel._poller.client = panel.client

        def _snap(tag):
            btn = panel.buttons.get(_siid)
            print(
                f"[busy-test] {tag} busy={_siid in panel.busy} "
                f"enabled={btn.isEnabled() if btn is not None else None}",
                flush=True,
            )

        def _kick():
            panel._toggle(_siid)
            _snap("时效内")

        def _finish():
            _snap("18 秒后")
            app.quit()

        from PyQt6.QtCore import QTimer as _BT

        _BT.singleShot(1200, _kick)
        _BT.singleShot(4000, lambda: _snap("4 秒时"))
        _BT.singleShot(18000, _finish)

    if "--poll-selftest" in sys.argv:
        # 自检用：假云端跑一遍轮询测试，确认顺序对、每路都是「先反向后恢复」
        from PyQt6.QtCore import QTimer as _PT

        class _RecCloud:
            def __init__(self):
                self.calls = []

            def get_props(self, siids):
                return {int(s): True for s in siids}

            def set_prop(self, siid, on):
                self.calls.append((int(siid), bool(on)))

        _rec = _RecCloud()
        _targets = [
            (int(item["siid"]), str(item.get("name") or "")) for item in panel.tile_list
        ][:3]
        _states = {int(item["siid"]): True for item in panel.tile_list[:3]}
        if _targets:
            _states[_targets[0][0]] = True
            if len(_targets) > 1:
                _states[_targets[1][0]] = False
        _th = _PollTest(_rec, _targets, _states, 0.2)
        panel._poll_selftest_thread = _th

        def _show_progress(index, total, name):
            print(f"[poll-selftest] progress {index}/{total} {name}", flush=True)

        def _finished(message):
            print(f"[poll-selftest] done={message}", flush=True)
            print(f"[poll-selftest] calls={_rec.calls}", flush=True)
            expect = []
            for siid, _name in _targets:
                was_on = bool(_states.get(siid, True))
                expect.append((siid, not was_on))
                expect.append((siid, was_on))
            print(f"[poll-selftest] expect={expect}", flush=True)
            print(f"[poll-selftest] ok={_rec.calls == expect}", flush=True)
            _th.stop()
            _th.wait(1500)
            _PT.singleShot(300, app.quit)

        _th.progress.connect(_show_progress)
        _th.done.connect(_finished)
        _PT.singleShot(600, _th.start)

    if "--auto-add-selftest" in sys.argv:
        # 自检用：不联网，直接假装认出两路新开关，看按钮有没有摆进空格子
        from PyQt6.QtCore import QTimer as _AT

        def _run_auto_add():
            before = [int(i["siid"]) for i in panel.tile_list]
            rows0 = int((panel.cfg.get("grid") or {}).get("rows", 3) or 3)
            added = panel._auto_add_siids([98, 99])
            rows1 = int((panel.cfg.get("grid") or {}).get("rows", 3) or 3)
            spots = {
                int(i["siid"]): (i.get("row"), i.get("col"), i.get("x"), i.get("y"))
                for i in panel.tile_list
                if int(i["siid"]) in (98, 99)
            }
            rects = [
                (siid, b.x(), b.y(), b.width(), b.height())
                for siid, b in sorted(panel.buttons.items())
            ]
            overlap = []
            for i in range(len(rects)):
                for j in range(i + 1, len(rects)):
                    a, b = rects[i], rects[j]
                    if (
                        a[1] < b[1] + b[3]
                        and b[1] < a[1] + a[3]
                        and a[2] < b[2] + b[4]
                        and b[2] < a[2] + a[4]
                    ):
                        overlap.append((a[0], b[0]))
            print(f"[auto-add] before={before} added={added} rows {rows0}->{rows1}", flush=True)
            print(f"[auto-add] spots={spots}", flush=True)
            print(f"[auto-add] overlap={overlap} buttons={sorted(panel.buttons)}", flush=True)
            _AT.singleShot(400, panel.close)
            _AT.singleShot(900, app.quit)

        _AT.singleShot(1500, _run_auto_add)

    # ---------------- 系统托盘
    app.setQuitOnLastWindowClosed(False)
    tray_icon = make_tray_icon()
    app.setWindowIcon(tray_icon)
    panel.setWindowIcon(tray_icon)

    tray = None
    try:
        from PyQt6.QtCore import QTimer
        from PyQt6.QtGui import QCursor

        tray = QSystemTrayIcon(tray_icon, app)
        tray.setToolTip("显示器电源面板")

        tray_menu = QMenu()

        def _show_panel():
            panel._set_panel_hidden(False)

        def _hide_panel():
            panel._set_panel_hidden(True)

        tray_menu.addAction("显示面板", _show_panel)
        tray_menu.addAction("隐藏面板", _hide_panel)

        def _open_settings():
            # 面板背景全透时，桌面那块区域点不到，从托盘这里进设置
            panel.open_settings()

        tray_menu.addAction("详细设置", lambda: QTimer.singleShot(0, _open_settings))
        tray_menu.addSeparator()

        tray_lock = tray_menu.addAction("固定位置")
        tray_lock.setCheckable(True)
        tray_lock.setChecked(panel._locked)
        tray_lock.toggled.connect(panel._set_locked)

        tray_top = tray_menu.addAction("总在最前")
        tray_top.setCheckable(True)
        tray_top.setChecked(
            str(panel.cfg.get("always_on_top", True)).lower() not in ("false", "0", "no")
        )
        tray_top.toggled.connect(panel._set_always_on_top)

        tray_header = tray_menu.addAction("显示标题栏")
        tray_header.setCheckable(True)
        tray_header.setChecked(
            str(panel.cfg.get("show_header", True)).lower() not in ("false", "0", "no")
        )
        tray_header.toggled.connect(panel._set_header)
        panel._tray_header_action = tray_header

        tray_auto = tray_menu.addAction("开机自启")
        tray_auto.setCheckable(True)
        tray_auto.setChecked(autostart_enabled())
        tray_auto.toggled.connect(panel._set_autostart)

        tray_svc = tray_menu.addAction("以系统服务启动（守护）")
        tray_svc.setCheckable(True)
        tray_svc.setChecked(service_installed())
        tray_svc.toggled.connect(panel._set_service)
        panel._tray_service_action = tray_svc

        tray_menu.addSeparator()
        tray_menu.addAction("重新读取配置", panel._rebuild)
        tray_menu.addSeparator()
        tray_ver = tray_menu.addAction(f"{APP_NAME} {APP_VERSION}（{APP_DATE}）")
        tray_ver.setEnabled(False)
        tray_menu.addAction("退出", panel._quit)
        tray.setContextMenu(tray_menu)
        panel._tray_menu = tray_menu

        def _tray_activated(reason):
            if reason in (
                QSystemTrayIcon.ActivationReason.Trigger,
                QSystemTrayIcon.ActivationReason.DoubleClick,
            ):
                panel.setVisible(not panel.isVisible())

        tray.activated.connect(_tray_activated)
        tray.show()
    except Exception as exc:
        print(f"托盘图标创建失败：{exc}", file=sys.stderr)

    # 调试用：--drag siid,row,col 直接模拟一次拖动落位
    if "--drag" in sys.argv:
        index = sys.argv.index("--drag")
        if index + 1 < len(sys.argv):
            try:
                siid, row, col = [int(x) for x in sys.argv[index + 1].split(",")]
                from PyQt6.QtCore import QPoint, QTimer

                def _do_drag():
                    _, cw, ch, gap = panel._metrics()
                    panel._on_drop(siid, QPoint(col * (cw + gap), row * (ch + gap)))
                    print("拖动模拟完成，按钮数：", len(panel.buttons))

                QTimer.singleShot(1500, _do_drag)
            except Exception as exc:
                print("拖拽模拟参数错误：", exc, file=sys.stderr)

    shot_path = None
    if "--screenshot" in sys.argv:
        index = sys.argv.index("--screenshot")
        if index + 1 < len(sys.argv):
            shot_path = sys.argv[index + 1]
    if shot_path:
        from PyQt6.QtCore import QTimer

        shot_delay = 6000
        if "--shot-delay" in sys.argv:
            index = sys.argv.index("--shot-delay")
            if index + 1 < len(sys.argv):
                try:
                    shot_delay = int(float(sys.argv[index + 1]) * 1000)
                except ValueError:
                    pass

        def _snap():
            panel.grab().save(shot_path)
            # 直接退出，绕开 Qt 析构时在打包环境里偶发的崩溃
            os._exit(0)

        QTimer.singleShot(shot_delay, _snap)

    if "--resize-grid-test" in sys.argv:
        # 自检用：模拟拖右下角，验证格子数是否随拖动增减
        from PyQt6.QtCore import QPoint, QTimer

        def _rg():
            g = panel.cfg.get("grid") or {}
            before = (g.get("cols"), g.get("rows"), panel.width(), panel.height())
            p = panel.mapToGlobal(panel.rect().bottomRight())
            panel._begin_resize("br", p)
            panel._step_resize(p + QPoint(132, 66))
            panel._end_resize()
            g2 = panel.cfg.get("grid") or {}
            after = (g2.get("cols"), g2.get("rows"), panel.width(), panel.height())
            print("resize-grid:", before, "->", after, flush=True)

        QTimer.singleShot(2500, _rg)

    if "--grid-lines-test" in sys.argv:
        # 自检用：停在拖动中途，截图看虚拟格子
        from PyQt6.QtCore import QPoint, QTimer

        def _gl():
            p = panel.mapToGlobal(panel.rect().bottomRight())
            panel._begin_resize("br", p)
            panel._step_resize(p + QPoint(132, 66))

        QTimer.singleShot(2500, _gl)

    if "--grid-test" in sys.argv:
        # 自检用：运行时改格子数，验证标题字号是否即时跟着变
        i = sys.argv.index("--grid-test")
        spec = sys.argv[i + 1] if i + 1 < len(sys.argv) else "2x2"
        from PyQt6.QtCore import QTimer

        def _grid_test():
            try:
                c, r = [int(x) for x in spec.lower().split("x")]
            except ValueError:
                return
            panel.cfg.setdefault("grid", {}).update({"cols": c, "rows": r})
            panel._layout_tiles()
            panel.adjustSize()
            panel._ensure_title_fit()
            print("title_px =", panel._title_px_now, "grid_host_w =", panel.grid_host.width(), flush=True)

        QTimer.singleShot(2500, _grid_test)

    if "--top-test" in sys.argv:
        # 自检用：来回切置顶，看窗口标志、可见性、几何有没有变
        from PyQt6.QtCore import QTimer

        def _top_test():
            from PyQt6.QtWidgets import QApplication as _QApp

            def on_top():
                return bool(panel.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)

            geo0 = panel.geometry().getRect()
            rows = [("init", on_top(), panel.isVisible(), panel.geometry().getRect())]
            for value in (False, True, False, True):
                panel._set_always_on_top(value)
                _QApp.processEvents()
                rows.append((value, on_top(), panel.isVisible(), panel.geometry().getRect()))
            print("top-test:", rows, "same_geo=", panel.geometry().getRect() == geo0, flush=True)

        QTimer.singleShot(2500, _top_test)

    if "--pos-test" in sys.argv:
        # 自检用：挪一下面板，看位置有没有写进 config.json
        from PyQt6.QtCore import QTimer

        def _pos_run():
            panel.move(1800, 900)
            QTimer.singleShot(900, _pos_check)

        def _pos_check():
            import json as _json

            with open(os.path.join(str(app_dir()), "config.json"), encoding="utf-8") as fh:
                disk = _json.load(fh)
            print(
                "pos-test: disk=%s live=(%d,%d) locked=%s"
                % (
                    disk.get("pos"),
                    panel.pos().x(),
                    panel.pos().y(),
                    disk.get("locked"),
                ),
                flush=True,
            )
            QTimer.singleShot(150, panel.close)
            QTimer.singleShot(400, app.quit)

        QTimer.singleShot(1200, _pos_run)

    if "--tray-test" in sys.argv:
        # 自检用：打印托盘菜单的项和勾选状态
        from PyQt6.QtCore import QTimer

        def _tray_run():
            menu = getattr(panel, "_tray_menu", None)
            if menu is None:
                print("tray-test: no menu", flush=True)
                app.quit()
                return
            for act in menu.actions():
                if act.isSeparator():
                    print("tray: ----", flush=True)
                else:
                    print(
                        "tray: %s checkable=%s checked=%s"
                        % (act.text(), act.isCheckable(), act.isChecked()),
                        flush=True,
                    )
            QTimer.singleShot(150, panel.close)
            QTimer.singleShot(350, app.quit)

        QTimer.singleShot(1200, _tray_run)

    if "--dir-test" in sys.argv:
        # 自检用：横向长方形的按钮强制竖排文字，截图看效果
        from PyQt6.QtCore import QTimer

        def _dir_run():
            item = panel._find(8) or (panel.tile_list[0] if panel.tile_list else None)
            if item is None:
                print("dir-test: no tile", flush=True)
                app.quit()
                return
            item["shape"] = "rect"
            item["text_dir"] = "v"
            panel._layout_tiles()

            def _shoot():
                path = os.path.join(str(app_dir()), "文字竖排.png")
                panel.grab().save(path)
                print("dir-test saved:", path, "text_dir=", item.get("text_dir"), flush=True)
                QTimer.singleShot(150, panel.close)
                QTimer.singleShot(350, app.quit)

            QTimer.singleShot(500, _shoot)

        QTimer.singleShot(1200, _dir_run)

    if "--ratio-test" in sys.argv:
        # 自检用：每个按钮各填一个比例，看算出来的像素宽高是不是各不相同
        from PyQt6.QtCore import QTimer

        def _ratio_run():
            panel.cfg["shape"] = "custom"
            panel.cfg["custom_ratio"] = "3:1"
            panel.scale = 1.0
            cases = [
                ("跟随整体 3:1", {}),
                ("自己填 16:9", {"shape": "custom", "custom_ratio": "16:9"}),
                ("自己填 1:3", {"shape": "custom", "custom_ratio": "1:3"}),
                ("自己填 5:2", {"shape": "custom", "custom_ratio": "5:2"}),
                ("custom 但没填", {"shape": "custom"}),
            ]
            for label, item in cases:
                print("ratio-test: %s -> %s" % (label, panel._cell_px(item)), flush=True)
            QTimer.singleShot(200, panel.close)
            QTimer.singleShot(400, app.quit)

        QTimer.singleShot(1200, _ratio_run)

    if "--grab-test" in sys.argv:
        # 自检用：模拟按键，验证三键、四键组合都能录进快捷键输入框
        from PyQt6.QtGui import QKeyEvent as _KE

        Ctrl = Qt.KeyboardModifier.ControlModifier
        Alt = Qt.KeyboardModifier.AltModifier
        Shift = Qt.KeyboardModifier.ShiftModifier
        Win = Qt.KeyboardModifier.MetaModifier
        No = Qt.KeyboardModifier.NoModifier
        cases = [
            ("Ctrl+Alt+F9", [
                ("p", Qt.Key.Key_Control, Ctrl),
                ("p", Qt.Key.Key_Alt, Ctrl | Alt),
                ("p", Qt.Key.Key_F9, Alt),  # 模拟 Windows 把 Ctrl+Alt 当 AltGr，Qt 丢了 Ctrl
                ("r", Qt.Key.Key_F9, Alt),
                ("r", Qt.Key.Key_Alt, Ctrl | Alt),
                ("r", Qt.Key.Key_Control, No),
            ]),
            ("Ctrl+Shift+Alt+M", [
                ("p", Qt.Key.Key_Control, Ctrl),
                ("p", Qt.Key.Key_Shift, Ctrl | Shift),
                ("p", Qt.Key.Key_Alt, Ctrl | Shift | Alt),
                ("p", Qt.Key.Key_M, Ctrl | Shift | Alt),
            ]),
            ("Ctrl+Win+1", [
                ("p", Qt.Key.Key_Control, Ctrl),
                ("p", Qt.Key.Key_Meta, Ctrl | Win),
                ("p", Qt.Key.Key_1, Ctrl | Win),
            ]),
            ("Alt+Shift+F2", [
                ("p", Qt.Key.Key_Alt, Alt),
                ("p", Qt.Key.Key_Shift, Alt | Shift),
                ("p", Qt.Key.Key_F2, Alt | Shift),
            ]),
            ("单键应被拒", [
                ("p", Qt.Key.Key_F9, No),
            ]),
        ]
        grab = _GrabKeys("")
        for name, steps in cases:
            grab.clear()
            grab._held = No
            for kind, key, mods in steps:
                ev = _KE(
                    QEvent.Type.KeyPress if kind == "p" else QEvent.Type.KeyRelease,
                    key,
                    mods,
                    "",
                    False,
                )
                if kind == "p":
                    grab.keyPressEvent(ev)
                else:
                    grab.keyReleaseEvent(ev)
            print("grab-test: %s -> %s" % (name, grab.text()), flush=True)
        grab.deleteLater()
        QTimer.singleShot(300, app.quit)

    if "--hotkey-test" in sys.argv:
        # 自检用：面板注册热键后，从外部模拟按下，看 nativeEventFilter 有没有收到
        from PyQt6.QtCore import QTimer

        hits = {"n": 0}
        real_fired = panel._hotkey_fired

        def _wrapped():
            hits["n"] += 1
            real_fired()

        try:
            panel.hotkey_hit.connect(_wrapped)
        except Exception:
            pass

        def _press():
            import ctypes

            mods, vk = _parse_hotkey(panel.cfg.get("hotkey"))
            if not vk:
                return
            user32 = ctypes.WinDLL("user32")
            down = []
            if mods & 0x0002:
                down.append(0x11)
            if mods & 0x0001:
                down.append(0x12)
            if mods & 0x0004:
                down.append(0x10)
            for code in down:
                user32.keybd_event(code, 0, 0, 0)
            user32.keybd_event(vk, 0, 0, 0)
            user32.keybd_event(vk, 0, 2, 0)
            for code in reversed(down):
                user32.keybd_event(code, 0, 2, 0)

        def _report():
            print(
                "hotkey-test: spec=%s ok=%s hits=%d active=%s"
                % (
                    panel.cfg.get("hotkey"),
                    getattr(panel, "_hotkey_ok", None),
                    hits["n"],
                    panel.isActiveWindow(),
                ),
                flush=True,
            )
            QTimer.singleShot(300, panel.close)
            QTimer.singleShot(700, app.quit)

        QTimer.singleShot(2500, _press)
        QTimer.singleShot(4200, _report)

    if "--hotkey-toggle-test" in sys.argv:
        # 自检用：连按三次快捷键，看「叫出来 / 收起来」有没有交替
        from PyQt6.QtCore import QTimer

        def _tap():
            import ctypes

            mods, vk = _parse_hotkey(panel.cfg.get("hotkey"))
            if not vk:
                return
            user32 = ctypes.WinDLL("user32")
            down = []
            if mods & 0x0002:
                down.append(0x11)
            if mods & 0x0001:
                down.append(0x12)
            if mods & 0x0004:
                down.append(0x10)
            for code in down:
                user32.keybd_event(code, 0, 0, 0)
            user32.keybd_event(vk, 0, 0, 0)
            user32.keybd_event(vk, 0, 2, 0)
            for code in reversed(down):
                user32.keybd_event(code, 0, 2, 0)

        def _log(tag):
            import ctypes

            u = ctypes.WinDLL("user32")
            u.GetWindowLongW.restype = ctypes.c_long
            ex = u.GetWindowLongW(int(panel.winId()), -20)
            sw = getattr(panel, "_settings_win", None)
            try:
                sw_note = "none" if sw is None else f"vis={sw.isVisible()} y={sw.y()}"
            except RuntimeError:
                sw_note = "dead"
            print(
                "hotkey-toggle: %s visible=%s sunk=%s topmost=%s stage=%s settings=%s"
                % (
                    tag,
                    panel.isVisible(),
                    bool(getattr(panel, "_hk_sunk", False)),
                    bool(ex & 0x00000008),
                    getattr(panel, "_hk_stage", None),
                    sw_note,
                ),
                flush=True,
            )

        def _step(i):
            _log("before%d" % i)
            _tap()
            QTimer.singleShot(900, lambda: _log("after%d" % i))
            if i < 3:
                QTimer.singleShot(1600, lambda: _step(i + 1))
            else:
                QTimer.singleShot(2600, lambda: os._exit(0))

        QTimer.singleShot(2500, lambda: _step(1))

    if "--account-help-shot" in sys.argv:
        # 自检用：把「获取信息…」那个窗开出来截一张，顺手确认它能正常建
        from PyQt6.QtCore import QTimer as _AT
        from PyQt6.QtWidgets import QApplication as _AApp
        from PyQt6.QtWidgets import QLineEdit

        def _run_help_shot():
            uid = QLineEdit(str(panel.cfg.get("user_id") or ""))
            tok = QLineEdit(str(panel.cfg.get("pass_token") or ""))
            did = QLineEdit(str(panel.cfg.get("did") or ""))

            def _grab():
                win = _AApp.activeModalWidget()
                if win is None:
                    print("account-help-shot: 没找到弹窗", flush=True)
                    return
                win.grab().save("米家账户帮助.png", "PNG")
                print(
                    "account-help-shot: %dx%d file=米家账户帮助.png"
                    % (win.width(), win.height()),
                    flush=True,
                )
                win.accept()

            _AT.singleShot(900, _grab)
            panel._account_help(None, uid, tok, did)
            _AT.singleShot(300, lambda: os._exit(0))

        _AT.singleShot(1500, _run_help_shot)

    if "--rename-live" in sys.argv:
        # 自检用：在设置页的名字框里真改一个名字，确认不会崩、任务栏按钮跟着改名
        from PyQt6.QtCore import QTimer
        from PyQt6.QtWidgets import QLineEdit

        def _rn_go():
            panel.open_settings()
            win = getattr(panel, "_settings_win", None)
            eds = [
                w
                for w in (win.findChildren(QLineEdit) if win is not None else [])
                if "显示器" in w.text()
            ]
            print("rename-live: 找到 %d 个名字框" % len(eds), flush=True)
            if not eds:
                os._exit(1)
            eds[0].setFocus()
            print("step-focus", flush=True)
            eds[0].setText("客厅")
            print("step-text", flush=True)
            QTimer.singleShot(1200, _rn_after)

        def _rn_after():
            print(
                "rename-live: pins=%s"
                % (
                    [
                        (p.key, getattr(p, "_label", ""))
                        for p in (panel._taskbar_pins or [])
                    ],
                ),
                flush=True,
            )
            print(
                "rename-live: cfg=%s"
                % (
                    [
                        (it.get("key"), it.get("label"))
                        for it in ((panel.cfg.get("taskbar") or {}).get("items") or [])
                    ],
                ),
                flush=True,
            )
            print("rename-live: 还活着", flush=True)
            QTimer.singleShot(300, lambda: os._exit(0))

        QTimer.singleShot(1500, _rn_go)

    if "--flick-test" in sys.argv:
        # 自检用：打开详细设置的那两秒里，把每一刻的顶层窗口都记下来
        from PyQt6.QtCore import QTimer

        log_path = os.path.join(str(app_dir()), "_flick.txt")
        state = {"t0": time.time(), "n": 0}

        def _dump():
            lines = []
            try:
                scr = QGuiApplication.primaryScreen()
                if scr is not None:
                    shot = os.path.join(
                        str(app_dir()), "_frames", "f%02d.png" % state["n"]
                    )
                    os.makedirs(os.path.dirname(shot), exist_ok=True)
                    scr.grabWindow(0).save(shot)
            except Exception:
                pass
            for widget in QApplication.topLevelWidgets():
                try:
                    if not widget.isVisible():
                        continue
                    geo = widget.geometry().getRect()
                    lines.append(
                        "%s  %r  geo=%s  flags=%s  opaqueArea=%s"
                        % (
                            type(widget).__name__,
                            widget.windowTitle(),
                            geo,
                            int(widget.windowFlags()),
                            widget.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground),
                        )
                    )
                except Exception:
                    continue
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(
                    "t=%.2f n=%d\n  %s\n"
                    % (time.time() - state["t0"], state["n"], "\n  ".join(lines) or "-")
                )
            state["n"] += 1
            if state["n"] < 45:
                QTimer.singleShot(50, _dump)
            else:
                QTimer.singleShot(200, lambda: os._exit(0))

        QTimer.singleShot(1200, _dump)
        QTimer.singleShot(1500, panel.open_settings)

    if "--tb-page-probe" in sys.argv:
        # 自检用：把「任务栏」设置页每行的下拉值打出来，换配色前后对比
        from PyQt6.QtCore import QTimer
        from PyQt6.QtWidgets import QComboBox

        box = {"page": None}

        def _dump_rows(tag):
            tb = panel.cfg.get("taskbar") or {}
            print("%s theme=%s rows=%s" % (tag, tb.get("theme"), tb.get("rows")), flush=True)
            for raw in panel._taskbar_items():
                print(
                    "   cfg %-5s row=%s span=%-6s size=%s shape=%s"
                    % (raw.get("key"), raw.get("row"), raw.get("span"),
                       raw.get("size"), raw.get("shape")),
                    flush=True,
                )
            page = box.get("page")
            if page is None:
                return
            for row_w in page.findChildren(QWidget):
                combos = row_w.findChildren(QComboBox)
                if len(combos) >= 3:
                    print(
                        "   ui  row=%s shape=%s size=%s span=%s"
                        % (
                            combos[0].currentText(),
                            combos[1].currentText(),
                            combos[2].currentText(),
                            combos[4].currentText() if len(combos) > 4 else "-",
                        ),
                        flush=True,
                    )

        def _go():
            page = QWidget()
            panel._build_taskbar_page(page)
            box["page"] = page
            _dump_rows("PAGE-BEFORE")
            theme_combo = None
            for combo in page.findChildren(QComboBox):
                if combo.count() > 8 and combo.itemData(1) in dict(THEME_ORDER):
                    theme_combo = combo
                    break
            if theme_combo is None:
                print("probe: 没找到配色下拉", flush=True)
                os._exit(1)
            old = theme_combo.currentIndex()
            print("probe: 配色下拉 index %d → %d" % (old, old + 3), flush=True)
            theme_combo.setCurrentIndex(old + 3)
            QTimer.singleShot(500, _after)

        def _after():
            _dump_rows("PAGE-AFTER")
            os._exit(0)

        QTimer.singleShot(2600, _go)

    if "--tb-theme-probe" in sys.argv:
        # 自检用：换配色前后各颗按钮的长相/位置有没有变
        from PyQt6.QtCore import QTimer

        def _dump(tag):
            tb = panel.cfg.get("taskbar") or {}
            print("%s theme=%s rows=%s" % (tag, tb.get("theme"), tb.get("rows")), flush=True)
            for it in tb.get("items") or []:
                print(
                    "   item %-5s show=%s row=%s span=%-6s size=%s shape=%s label=%s"
                    % (
                        it.get("key"),
                        it.get("show"),
                        it.get("row"),
                        it.get("span"),
                        it.get("size"),
                        it.get("shape"),
                        it.get("label"),
                    ),
                    flush=True,
                )
            for pin in getattr(panel, "_taskbar_pins", []) or []:
                g = pin.geometry()
                print(
                    "   pin %-5s geo=(%d,%d,%d,%d) row=%s span=%s"
                    % (pin.key, g.x(), g.y(), g.width(), g.height(), pin._row, pin._span),
                    flush=True,
                )

        def _go():
            _dump("BEFORE")
            tb = panel.cfg.setdefault("taskbar", {})
            tb["theme"] = "steel" if str(tb.get("theme")) != "steel" else "fresh"
            panel._taskbar_changed()
            QTimer.singleShot(700, _after)

        def _after():
            _dump("AFTER")
            os._exit(0)

        QTimer.singleShot(2600, _go)

    if "--wins-hook" in sys.argv:
        # 自检用：挂一个全局事件过滤器，凡是「被显示出来的窗口」都打一条调用栈，
        # 抓出那个一闪而过的小窗是哪儿创建的
        import traceback as _tb

        from PyQt6.QtCore import QEvent, QObject, QTimer
        from PyQt6.QtWidgets import QApplication as _QA

        class _Hook(QObject):
            def eventFilter(self, obj, event):
                try:
                    if event.type() in (QEvent.Type.Show, QEvent.Type.Polish):
                        is_window = False
                        try:
                            is_window = bool(obj.isWindow()) if hasattr(obj, "isWindow") else False
                        except Exception:  # noqa: BLE001
                            is_window = False
                        if is_window and obj.isVisible():
                            g = obj.geometry()
                            flags = int(obj.windowFlags()) if hasattr(obj, "windowFlags") else 0
                            print(
                                "HOOK %s showname=%s flags=0x%x geo=%dx%d at %d,%d"
                                % (type(obj).__name__, obj.objectName() or "-", flags, g.width(), g.height(), g.x(), g.y()),
                                flush=True,
                            )
                            for line in _tb.format_stack()[-6:-1]:
                                print("    " + line.strip().splitlines()[0], flush=True)
                except Exception:  # noqa: BLE001
                    pass
                return False

        hook = _Hook()
        _QA.instance().installEventFilter(hook)

        def _go():
            panel.open_settings()
            QTimer.singleShot(1200, _flip)

        def _flip():
            tab_task = getattr(panel, "_settings_tab_task", None)
            stack = getattr(panel, "_settings_stack", None)
            print("=== 切到任务栏页 ===", flush=True)
            if tab_task is not None and stack is not None:
                ensure = getattr(panel, "_settings_ensure_task", None)
                if callable(ensure):
                    ensure()
                tab_task.setChecked(True)
                stack.setCurrentIndex(1)
            QTimer.singleShot(1500, lambda: os._exit(0))

        QTimer.singleShot(1200, _go)

    if "--wins-list" in sys.argv:
        # 自检用：列出所有顶层控件里「宽度接近 202」的那批，看它们到底是什么
        from PyQt6.QtCore import QTimer
        from PyQt6.QtWidgets import QApplication as _QA

        def _go():
            panel.open_settings()
            QTimer.singleShot(900, _dump1)

        def _dump1():
            _dump("A 常规页时")
            tab_task = getattr(panel, "_settings_tab_task", None)
            stack = getattr(panel, "_settings_stack", None)
            if tab_task is not None and stack is not None:
                ensure = getattr(panel, "_settings_ensure_task", None)
                if callable(ensure):
                    ensure()
                tab_task.setChecked(True)
                stack.setCurrentIndex(1)
            QTimer.singleShot(700, lambda: _dump("B 任务栏页时"))

        def _dump(tag):
            print("=== %s" % tag, flush=True)
            for win in _QA.topLevelWidgets():
                try:
                    g = win.frameGeometry()
                    if not (150 <= g.width() <= 420):
                        continue
                    print(
                        "  %-16s name=%-14s title=%-10s flags=0x%x vis=%d geo=(%d,%d) %dx%d"
                        % (
                            type(win).__name__,
                            win.objectName() or "-",
                            (win.windowTitle() or "-")[:10],
                            int(win.windowFlags()),
                            int(win.isVisible()),
                            g.x(), g.y(), g.width(), g.height(),
                        ),
                        flush=True,
                    )
                except Exception:  # noqa: BLE001
                    continue
            if tag.startswith("B"):
                os._exit(0)

        QTimer.singleShot(1200, _go)

    if "--wins-flip" in sys.argv:
        # 自检用：先把设置开在「常规」，再切到「任务栏」，每 40ms 列一遍顶层控件，
        # 抓那一闪而过的小窗到底是什么东西
        from PyQt6.QtCore import QTimer
        from PyQt6.QtWidgets import QApplication as _QA

        seen = {}
        log = []

        def _snap(tag):
            for win in _QA.topLevelWidgets():
                try:
                    if not win.isVisible():
                        continue
                    g = win.frameGeometry()
                    key = id(win)
                    text = "%s|%s|%s|%d,%d,%dx%d" % (
                        type(win).__name__,
                        win.objectName() or "-",
                        win.windowTitle() or "-",
                        g.x(), g.y(), g.width(), g.height(),
                    )
                    if key not in seen:
                        seen[key] = text
                        log.append("%s 新窗口 %s" % (tag, text))
                except Exception:  # noqa: BLE001
                    continue

        def _flip():
            tab_task = getattr(panel, "_settings_tab_task", None)
            stack = getattr(panel, "_settings_stack", None)
            if tab_task is not None and stack is not None:
                ensure = getattr(panel, "_settings_ensure_task", None)
                if callable(ensure):
                    ensure()
                tab_task.setChecked(True)
                stack.setCurrentIndex(1)
            log.append("== 已切到任务栏页 ==")

        def _go():
            panel.open_settings()
            QTimer.singleShot(3500, _flip)
            for i in range(90):
                QTimer.singleShot(3400 + i * 40, lambda i=i: _snap("t%04d" % i))
            QTimer.singleShot(7400, _dump)

        def _dump():
            path = os.path.join(str(app_dir()), "wins_flip.txt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(log) + "\n")
            for line in log[:40]:
                print("flip: " + line, flush=True)
            print("flip: 明细 %s" % path, flush=True)
            os._exit(0)

        QTimer.singleShot(1200, _go)

    if "--settings-hold" in sys.argv:
        # 自检用：把「详细设置」开着停一会儿，方便从外面连拍窗口找闪烁的小窗
        from PyQt6.QtCore import QTimer

        hold = 10.0
        try:
            hold = float(sys.argv[sys.argv.index("--settings-hold") + 1])
        except Exception:  # noqa: BLE001
            pass

        def _open():
            panel.open_settings()
            tab_task = getattr(panel, "_settings_tab_task", None)
            stack = getattr(panel, "_settings_stack", None)

            def _to_task():
                if tab_task is not None and stack is not None:
                    ensure = getattr(panel, "_settings_ensure_task", None)
                    if callable(ensure):
                        ensure()
                    tab_task.setChecked(True)
                    stack.setCurrentIndex(1)
                print("settings-hold: 已切到任务栏页", flush=True)

            if "--settings-hold-late" in sys.argv:
                QTimer.singleShot(4000, _to_task)
            elif "--settings-hold-task" in sys.argv and tab_task is not None and stack is not None:
                _to_task()
            print("settings-hold: 设置窗口已打开，停 %.1fs" % hold, flush=True)
            QTimer.singleShot(int(hold * 1000), lambda: os._exit(0))

        QTimer.singleShot(1500, _open)

    if "--wins-probe" in sys.argv:
        # 自检用：打开「详细设置」后，把进程里所有顶层窗口列出来，
        # 连拍几帧看哪个小窗在闪（可见性/几何在两帧之间跳变）
        from PyQt6.QtCore import QTimer
        from PyQt6.QtWidgets import QApplication as _QApp

        log = os.path.join(str(app_dir()), "windows_probe.txt")
        frames = []

        def _snap():
            seen = {}
            for win in _QApp.topLevelWidgets():
                try:
                    g = win.frameGeometry()
                    seen[id(win)] = (
                        "%s|%s|%s|%d,%d,%dx%d"
                        % (
                            type(win).__name__,
                            win.objectName() or "-",
                            int(win.isVisible()),
                            g.x(), g.y(), g.width(), g.height(),
                        )
                    )
                except Exception:  # noqa: BLE001
                    continue
            frames.append(seen)

        def _dump():
            lines = []
            for i, frame in enumerate(frames):
                for key, text in frame.items():
                    parts = text.split("|")
                    flips = [
                        j for j, other in enumerate(frames)
                        if other.get(key) != text
                    ]
                    lines.append(
                        "f%d %s %s%s" % (i, parts[0], parts[2], "  变化帧%s" % flips if flips else "")
                    )
            with open(log, "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
            for line in frames and lines or []:
                print("wins: " + line, flush=True)
            shot = os.path.join(str(app_dir()), "wins_probe.png")
            try:
                scr = _QApp.primaryScreen()
                scr.grabWindow(0).save(shot)
                print("wins: 全屏截图 %s" % shot, flush=True)
            except Exception as exc:  # noqa: BLE001
                print("wins: 截图失败 %r" % (exc,), flush=True)
            print("wins: 明细 %s" % log, flush=True)
            os._exit(0)

        def _go():
            panel.open_settings()
            # 切到「任务栏」页：用户报的小窗闪烁是在这一页看到的
            tab_task = getattr(panel, "_settings_tab_task", None)
            stack = getattr(panel, "_settings_stack", None)
            if tab_task is not None and stack is not None:
                ensure = getattr(panel, "_settings_ensure_task", None)
                if callable(ensure):
                    ensure()
                tab_task.setChecked(True)
                stack.setCurrentIndex(1)
            for delay in (900, 1000, 1100, 1200, 1300, 1400, 1500, 1600):
                QTimer.singleShot(delay, _snap)
            for i, delay in enumerate((950, 1150, 1350)):
                QTimer.singleShot(delay, lambda i=i: _scr(i))
            QTimer.singleShot(1900, _dump)

        def _scr(index):
            try:
                shot = os.path.join(str(app_dir()), "wins_task_%d.png" % index)
                _QApp.primaryScreen().grabWindow(0).save(shot)
                print("wins: 抓屏 %s" % shot, flush=True)
            except Exception as exc:  # noqa: BLE001
                print("wins: 抓屏失败 %r" % (exc,), flush=True)

        QTimer.singleShot(1200, _go)

    if "--hide-live" in sys.argv:
        # 自检用：走托盘「隐藏面板」的同一条路，确认状态落了盘
        from PyQt6.QtCore import QTimer

        def _hd():
            panel._set_panel_hidden(True)
            print("hide-live: visible=%s" % panel.isVisible(), flush=True)
            print(
                "hide-live: cfg=%s" % bool(panel.cfg.get("panel_hidden")), flush=True
            )
            try:
                disk = load_config()
                print(
                    "hide-live: disk=%s" % bool(disk.get("panel_hidden")), flush=True
                )
            except Exception as exc:  # noqa: BLE001
                print("hide-live: 读盘失败 %s" % exc, flush=True)
            QTimer.singleShot(300, lambda: os._exit(0))

        QTimer.singleShot(1200, _hd)

    if "--hide-check" in sys.argv:
        # 自检用：模拟重启，看面板还会不会自己蹦出来
        from PyQt6.QtCore import QTimer

        def _hc():
            print(
                "hide-check: cfg=%s visible=%s"
                % (bool(panel.cfg.get("panel_hidden")), panel.isVisible()),
                flush=True,
            )
            QTimer.singleShot(300, lambda: os._exit(0))

        QTimer.singleShot(1200, _hc)

    if "--taskbar-span" in sys.argv:
        # 自检用：快捷方式「单行 / 双行」两种摆法各摆一次，打印几何再拍一张
        from PyQt6.QtCore import QTimer

        def _link_keys():
            return tuple(
                str(raw.get("key"))
                for raw in panel._taskbar_items()
                if panel._is_link_key(str(raw.get("key")))
            )

        def _geos(tag):
            info = [
                (p.key, p._row, getattr(p, "_span", "-"), p.geometry().getRect())
                for p in panel._taskbar_pins
            ]
            print("span-test: %s → %s" % (tag, info), flush=True)

        def _grab(name):
            try:
                scr = QGuiApplication.primaryScreen()
                geo = panel._taskbar_geom()
                if scr is not None and geo is not None:
                    gx, gy, bar_h = geo[0], geo[1], geo[2]
                    scr.grabWindow(0, max(0, gx - 60), max(0, gy - 10), 460, bar_h + 20).save(
                        str(Path(name)), "PNG"
                    )
                    print("span-test: 图 %s" % name, flush=True)
            except Exception as exc:  # noqa: BLE001
                print("span-test: 截图失败 %r" % (exc,), flush=True)

        def _set_span(span, tag, nxt=None, keys=None):
            keys = _link_keys() if keys is None else keys
            items = panel._taskbar_items()
            for raw in items:
                if str(raw.get("key")) in keys:
                    raw["span"] = span
                    raw["show"] = True
            panel.cfg.setdefault("taskbar", {})["items"] = items
            panel._rebuild_taskbar()
            QApplication.processEvents()
            _geos(tag)
            QTimer.singleShot(350, lambda: _grab("taskbar_span_%s.png" % tag.replace(" ", "_")))
            if nxt is not None:
                QTimer.singleShot(700, nxt)

        def _mix():
            # 混排：快捷方式并进队列，一颗开关改成单行独立站在最后
            items = panel._taskbar_items()
            first = None
            for raw in items:
                if panel._is_link_key(str(raw.get("key"))):
                    raw["span"] = "queue"
                elif raw.get("show") and first is None:
                    first = str(raw.get("key"))
            if first is not None:
                _set_span("single", "开关单行", _shot, keys=(first,))
            else:
                _shot()

        def _shot():
            try:
                scr = QGuiApplication.primaryScreen()
                geo = panel._taskbar_geom()
                if scr is not None and geo is not None:
                    gx, gy, bar_h = geo[0], geo[1], geo[2]
                    scr.grabWindow(0, max(0, gx - 60), max(0, gy - 10), 460, bar_h + 20).save(
                        str(Path("taskbar_span.png")), "PNG"
                    )
                    print("span-test: 图 taskbar_span.png", flush=True)
            except Exception as exc:  # noqa: BLE001
                print("span-test: 截图失败 %r" % (exc,), flush=True)
            QTimer.singleShot(200, lambda: os._exit(0))

        def _start():
            tb = panel.cfg.setdefault("taskbar", {})
            tb["rows"] = 2
            links = _link_keys()
            if not links:
                # 没有快捷方式就先挂一颗记事本，专门测单行/双行
                panel._add_taskbar_link(r"C:\Windows\System32\notepad.exe")
            elif not any(str((panel._link_raw(k) or {}).get("path") or "").strip() for k in links):
                panel._set_link_path(links[0], r"C:\Windows\System32\notepad.exe")
            items = panel._taskbar_items()
            shown = 0
            for raw in items:
                key = str(raw.get("key"))
                if key == "panel" or panel._is_link_key(key):
                    continue
                raw["show"] = shown < 4
                raw["row"] = 2
                shown += 1
            for raw in items:
                if panel._is_link_key(str(raw.get("key"))):
                    raw["show"] = True
            tb["items"] = items
            panel._rebuild_taskbar()
            QApplication.processEvents()
            print(
                "span-test: 开关 %d 颗 + 快捷方式 = %d 颗按钮"
                % (shown, len(panel._taskbar_pins)),
                flush=True,
            )
            _set_span("single", "快捷方式单行", lambda: _set_span("queue", "快捷方式双行", _mix))
        QTimer.singleShot(1800, _start)

    if "--taskbar-link-shot" in sys.argv:
        # 自检用：给快捷方式挂上记事本，抓一张整屏，看清图标和排位
        from PyQt6.QtCore import QTimer

        def _go():
            links = [
                str(raw.get("key"))
                for raw in panel._taskbar_items()
                if panel._is_link_key(str(raw.get("key")))
            ]
            if links:
                panel._set_link_path(links[0], r"C:\Windows\System32\notepad.exe")
            else:
                panel._add_taskbar_link(r"C:\Windows\System32\notepad.exe")
            items = panel._taskbar_items()
            for raw in items:
                if panel._is_link_key(str(raw.get("key"))):
                    raw["show"] = True
            panel.cfg.setdefault("taskbar", {})["items"] = items
            panel._rebuild_taskbar()
            panel._sync_taskbar()
            QApplication.processEvents()
            for p in panel._taskbar_pins:
                print(
                    "link-shot: %-8s kind=%-6s path=%s geo=%s"
                    % (p.key, p._kind, p._path, p.geometry().getRect()),
                    flush=True,
                )
            print("link-shot: dpr=%s" % QGuiApplication.primaryScreen().devicePixelRatio(), flush=True)
            shot = QGuiApplication.primaryScreen().grabWindow(0)
            shot.save(str(Path("taskbar_link_full.png")), "PNG")
            print("link-shot: 图 taskbar_link_full.png %dx%d" % (shot.width(), shot.height()), flush=True)
            QTimer.singleShot(300, lambda: os._exit(0))

        QTimer.singleShot(1800, _go)

    if "--link-pick-shot" in sys.argv:
        # 自检用：把「挑目标」的原生对话框弹出来，留给人（或外部截图）看长什么样
        from PyQt6.QtCore import QTimer

        def _do():
            print("pick-shot: 弹原生选择框（中文、带桌面/下载/此电脑）", flush=True)
            got = panel._ask_link_path("dir" if "--link-pick-dir" in sys.argv else "file")
            print("pick-shot: 选择结果=%r" % (got,), flush=True)

        def _pick():
            panel.show()
            if "--link-pick-settings" in sys.argv:
                # 按真实操作路径走：先开设置窗（本进程变成前台），再从里面点「程序…」
                panel.open_settings()
                QTimer.singleShot(1400, _do)
            else:
                QTimer.singleShot(600, _do)

        QTimer.singleShot(1500, _pick)

    if "--link-drop-test" in sys.argv:
        # 自检用：模拟把 mspaint.exe 拖到设置页的快捷方式卡片上，看配置里有没有落下去
        from PyQt6.QtCore import QMimeData, QPoint, QPointF, QTimer, QUrl
        from PyQt6.QtGui import QDragEnterEvent, QDropEvent

        target_path = (
            r"C:\Windows\System32\mspaint.exe"
            if "--link-drop-dir" not in sys.argv
            else os.path.expanduser(r"~\Desktop")
        )

        def _run():
            items = panel._taskbar_items()
            links = [
                str(it.get("key"))
                for it in items
                if panel._is_link_key(str(it.get("key")))
            ]
            if not links:
                panel._add_taskbar_link(r"C:\Windows\System32\notepad.exe")
                items = panel._taskbar_items()
                links = [
                    str(it.get("key"))
                    for it in items
                    if panel._is_link_key(str(it.get("key")))
                ]
            key = links[0]
            holders = getattr(panel, "_drop_holders", []) or []
            print(
                "drop-test: link=%s 拖放区=%d 目标=%s" % (key, len(holders), target_path),
                flush=True,
            )
            if not holders:
                print("drop-test: 没有拖放区，失败", flush=True)
                os._exit(0)
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(target_path)])
            target = holders[0].w
            pos = QPoint(12, 12)
            enter = QDragEnterEvent(
                pos,
                Qt.DropAction.CopyAction,
                mime,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(target, enter)
            print("drop-test: 拖入被接受=%s" % enter.isAccepted(), flush=True)
            print("drop-test: 准备投递 drop 到 %r" % (target,), flush=True)
            try:
                drop = QDropEvent(
                    QPointF(pos),
                    Qt.DropAction.CopyAction,
                    mime,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
                QApplication.sendEvent(target, drop)
                print("drop-test: drop 投递完成 accepted=%s" % drop.isAccepted(), flush=True)
            except Exception as exc:  # noqa: BLE001
                print("drop-test: 投递异常 %r" % (exc,), flush=True)

            def _after():
                raw = panel._link_raw(key) or {}
                print("drop-test: 结果目标=%r" % (raw.get("path"),), flush=True)
                win = getattr(panel, "_settings_win", None)
                if win is not None:
                    try:
                        win.grab().save(str(Path("drop_after.png")), "PNG")
                        print("drop-test: 设置页截图 drop_after.png", flush=True)
                    except Exception as exc:  # noqa: BLE001
                        print("drop-test: 截图失败 %r" % (exc,), flush=True)
                os._exit(0)

            QTimer.singleShot(900, _after)

        def _open():
            panel.show()
            panel.open_settings()
            tab = getattr(panel, "_settings_tab_task", None)
            if tab is not None:
                tab.click()  # 任务栏页是按需建的，不点一下拖放区还不存在
            QTimer.singleShot(1500, _run)

        QTimer.singleShot(1600, _open)

    if "--link-label-shot" in sys.argv:
        # 自检用：给快捷方式塞一个两行的名字，抓整屏看任务栏上排得好不好
        from PyQt6.QtCore import QTimer

        def _go():
            items = panel._taskbar_items()
            links = [
                str(it.get("key"))
                for it in items
                if panel._is_link_key(str(it.get("key")))
            ]
            if not links:
                panel._add_taskbar_link(r"C:\Windows\System32\notepad.exe")
                items = panel._taskbar_items()
                links = [
                    str(it.get("key"))
                    for it in items
                    if panel._is_link_key(str(it.get("key")))
                ]
            key = links[0]
            panel._set_link_path(key, r"C:\Windows\System32\notepad.exe")
            raw = panel._link_raw(key) or {}
            raw["label"] = _clean_label("百度网盘\n同步空间")
            raw["size"] = 1.3
            raw["span"] = "single"
            raw["show"] = True
            panel._taskbar_changed()
            panel._rebuild_taskbar()
            QApplication.processEvents()
            for pin in panel._taskbar_pins:
                try:
                    pin.repaint()
                except Exception:
                    pass
            QApplication.processEvents()
            for pin in panel._taskbar_pins:
                if pin.key == key:
                    print(
                        "label-shot: 名字=%r 几何=%s kind=%s icon=%s text=%r"
                        % (
                            pin._short_label(),
                            pin.geometry().getRect(),
                            pin._kind,
                            pin._link_icon is not None,
                            pin._text,
                        ),
                        flush=True,
                    )
                    try:
                        pin.grab().save(str(Path("zoom_pin_label.png")), "PNG")
                        print(
                            "label-shot: 单颗图 zoom_pin_label.png 可见=%s"
                            % pin.isVisible(),
                            flush=True,
                        )
                    except Exception as exc:
                        print("label-shot: 单颗图失败 %r" % (exc,), flush=True)
            shot = QGuiApplication.primaryScreen().grabWindow(0)
            shot.save(str(Path("taskbar_label_full.png")), "PNG")
            print(
                "label-shot: 图 taskbar_label_full.png %dx%d"
                % (shot.width(), shot.height()),
                flush=True,
            )
            QTimer.singleShot(300, lambda: os._exit(0))

        QTimer.singleShot(1800, _go)

    if "--link-icon-shot" in sys.argv:
        # 自检：① .lnk 解析后取目标图标（不带小箭头）② 文件夹换自定义图标
        from PyQt6.QtCore import QTimer

        def _pin_of(key):
            for pin in getattr(panel, "_taskbar_pins", None) or []:
                if str(getattr(pin, "key", "")) == key:
                    return pin
            return None

        def _grab(key, name):
            panel._rebuild_taskbar()
            QApplication.processEvents()
            pin = _pin_of(key)
            if pin is None:
                print("icon-shot: 没找到 %s 的按钮" % key, flush=True)
                return
            pin.repaint()
            pin.grab().save(str(Path(name)), "PNG")
            print("icon-shot: 图 %s icon=%s" % (name, pin._link_icon is not None), flush=True)

        def _go():
            items = panel._taskbar_items()
            links = [
                str(it.get("key"))
                for it in items
                if panel._is_link_key(str(it.get("key")))
            ]
            if not links:
                panel._add_taskbar_link(r"C:\Windows\System32\notepad.exe")
                items = panel._taskbar_items()
                links = [
                    str(it.get("key"))
                    for it in items
                    if panel._is_link_key(str(it.get("key")))
                ]
            key = links[0]
            raw = panel._link_raw(key) or {}
            raw.update({"show": True, "size": 1.3, "span": "single", "row": 1})
            raw.pop("label", None)
            raw.pop("icon", None)

            desktop = os.path.join(os.path.expanduser("~"), "Desktop")
            lnk = ""
            search_dirs = [
                desktop,
                os.path.join(os.environ.get("PUBLIC", r"C:\Users\Public"), "Desktop"),
                os.path.join(
                    os.environ.get("APPDATA", ""),
                    r"Microsoft\Windows\Start Menu\Programs",
                ),
                os.path.join(
                    os.environ.get("ProgramData", r"C:\ProgramData"),
                    r"Microsoft\Windows\Start Menu\Programs",
                ),
            ]
            for folder in search_dirs:
                if lnk:
                    break
                if not folder or not os.path.isdir(folder):
                    continue
                try:
                    for root, _dirs, files in os.walk(folder):
                        for name in sorted(files):
                            if name.lower().endswith(".lnk"):
                                lnk = os.path.join(root, name)
                                break
                        if lnk:
                            break
                except Exception:
                    continue
            if lnk:
                print(
                    "icon-shot: lnk=%s 解析出=%r" % (lnk, _shortcut_target(lnk)),
                    flush=True,
                )
                panel._set_link_path(key, lnk)
                _grab(key, "pin_lnk.png")
            else:
                print("icon-shot: 桌面上没找到 .lnk", flush=True)

            panel._set_link_path(key, desktop)
            _grab(key, "pin_folder_default.png")
            icon_file = str(Path(app_dir()) / "app_icon_256.png")
            print("icon-shot: 自定义图标=%s 存在=%s" % (icon_file, os.path.exists(icon_file)),
                  flush=True)
            panel._set_link_icon(key, icon_file)
            _grab(key, "pin_folder_custom.png")
            panel._clear_link_icon(key)
            print("icon-shot: 完成", flush=True)
            QTimer.singleShot(300, lambda: os._exit(0))

        QTimer.singleShot(1800, _go)

    if "--rename-dialog-shot" in sys.argv:
        # 自检用：把改名小窗弹出来，留给外部截图看
        from PyQt6.QtCore import QTimer

        def _dlg():
            items = panel._taskbar_items()
            links = [
                str(it.get("key"))
                for it in items
                if panel._is_link_key(str(it.get("key")))
            ]
            if not links:
                panel._add_taskbar_link(r"C:\Windows\System32\notepad.exe")
                items = panel._taskbar_items()
                links = [
                    str(it.get("key"))
                    for it in items
                    if panel._is_link_key(str(it.get("key")))
                ]
            key = links[0]
            raw = panel._link_raw(key) or {}
            raw["label"] = _clean_label("百度网盘\n同步空间")
            panel._taskbar_changed()
            print("rename-shot: 弹改名窗 key=%s" % key, flush=True)
            panel._rename_dialog(key)
            print("rename-shot: 窗关了", flush=True)
            QTimer.singleShot(300, lambda: os._exit(0))

        def _open2():
            panel.show()
            panel.open_settings()
            tab = getattr(panel, "_settings_tab_task", None)
            if tab is not None:
                tab.click()
            QTimer.singleShot(1400, _dlg)

        QTimer.singleShot(1500, _open2)

    if "--taskbar-test" in sys.argv:
        # 自检用：看任务栏上每个小按钮落在哪，再试一次点击
        from PyQt6.QtCore import QTimer

        if "--taskbar-multi" in sys.argv:
            # 自检用：临时摆三个开关（两路插孔 + 一路），形状各不相同
            all_keys = [str(it.get("siid")) for it in panel.tile_list]
            picked = all_keys[:3]
            shapes = ["square", "round", "wide"][: len(picked)]
            panel.cfg["taskbar"] = {
                "items": [
                    {"key": k, "show": True, "size": 1.0, "shape": s}
                    for k, s in zip(picked, shapes)
                ]
            }
            panel.cfg["taskbar_button"] = True
            panel._rebuild_taskbar()

        if "--taskbar-rename" in sys.argv:
            # 自检用：确认改过的名字真的落到任务栏小按钮上
            def _rename():
                items = panel._taskbar_items()
                if items:
                    items[0]["show"] = True
                    items[0]["label"] = "客厅"
                panel._rebuild_taskbar()
                for pin in panel._taskbar_pins:
                    print(
                        "rename: pin=%s label=%s short=%s"
                        % (pin.key, pin._label, pin._short_label()),
                        flush=True,
                    )

            QTimer.singleShot(900, _rename)

        if "--taskbar-on" in sys.argv:
            def _fake_on():
                for raw in panel._taskbar_items():
                    try:
                        panel.state_map[int(str(raw.get("key")))] = True
                    except Exception:
                        continue
                panel._sync_taskbar()

            QTimer.singleShot(1200, _fake_on)

        def _topmost():
            import ctypes

            u = ctypes.WinDLL("user32")
            u.GetWindowLongW.restype = ctypes.c_long
            return bool(u.GetWindowLongW(int(panel.winId()), -20) & 0x00000008)

        def _probe():
            print(
                "taskbar-test: want=%s items=%s"
                % (
                    str(panel.cfg.get("taskbar_button", True)),
                    [(r.get("key"), r.get("show")) for r in panel._taskbar_items()],
                ),
                flush=True,
            )
            geo = panel._taskbar_geom()
            pins = list(getattr(panel, "_taskbar_pins", []) or [])
            info = [
                (
                    p.key,
                    p.geometry().getRect(),
                    p.isVisible(),
                    p._shape,
                    round(float(p._size_mul), 2),
                )
                for p in pins
            ]
            # 自检用：小按钮必须「不置顶 + owner 是任务栏」，否则全屏视频会被挡
            try:
                import ctypes

                u = ctypes.WinDLL("user32", use_last_error=True)
                u.GetWindowLongW.restype = ctypes.c_long
                u.GetWindowLongPtrW.restype = ctypes.c_void_p
                tray = int(u.FindWindowW("Shell_TrayWnd", None) or 0)
                flags = []
                for p in pins:
                    h = int(p.winId())
                    ex = int(u.GetWindowLongW(h, -20)) & 0xFFFFFFFF
                    owner = int(u.GetWindowLongPtrW(h, -8) or 0)
                    flags.append(
                        (p.key, "置顶" if (ex & 0x8) else "非置顶", owner == tray, p.isVisible())
                    )
                print(
                    "taskbar-test: 层级=%s 任务栏hWnd=%s 全屏前台=%s"
                    % (flags, hex(tray) if tray else 0, panel._foreground_fullscreen()),
                    flush=True,
                )
            except Exception as exc:
                print("taskbar-test: 层级检查失败 %r" % (exc,), flush=True)
            shot_note = "none"
            try:
                scr = QGuiApplication.primaryScreen()
                if scr is not None and geo is not None:
                    gx, gy, bar_h = geo[0], geo[1], geo[2]
                    shot = scr.grabWindow(
                        0, max(0, gx - 150), max(0, gy - 12), 560, bar_h + 24
                    )
                    target = Path("taskbar_pin.png")
                    shot.save(str(target), "PNG")
                    shot_note = str(target)
            except Exception as exc:
                shot_note = f"shot-fail {exc!r}"
            print(
                "taskbar-test: geo=%s pins=%s shot=%s"
                % (geo, info, shot_note),
                flush=True,
            )
            panel_pin = next((p for p in pins if p.siid is None), None)
            if panel_pin is None:
                # 只摆了开关项时不测点击：点开关就是切那一路的电，跟置顶无关
                QTimer.singleShot(300, lambda: os._exit(0))
                return

            def _after1():
                from PyQt6.QtTest import QTest

                print(
                    "taskbar-test: click1 topmost=%s sunk=%s"
                    % (_topmost(), bool(getattr(panel, "_hk_sunk", False))),
                    flush=True,
                )
                QTest.mouseClick(panel_pin, Qt.MouseButton.LeftButton)
                QTimer.singleShot(400, _after2)

            def _after2():
                print(
                    "taskbar-test: click2 topmost=%s sunk=%s"
                    % (_topmost(), bool(getattr(panel, "_hk_sunk", False))),
                    flush=True,
                )
                QTimer.singleShot(200, lambda: os._exit(0))

            from PyQt6.QtTest import QTest

            QTest.mouseClick(panel_pin, Qt.MouseButton.LeftButton)
            QTimer.singleShot(400, _after1)

        QTimer.singleShot(1800, _probe)

    if "--nudge-test" in sys.argv:
        # 自检用：模拟方向键，看按钮是否按像素挪动、锁定后是否铁定拒绝
        from PyQt6.QtCore import QTimer

        def _nudge_test():
            from PyQt6.QtTest import QTest

            tiles = sorted(
                [t for t in panel.buttons.values() if t.isVisible()],
                key=lambda t: (t.x(), t.y()),
            )
            if not tiles:
                print("nudge-test: 没有可见按钮", flush=True)
                app.quit()
                return
            tile = tiles[0]
            was_locked = panel._locked
            panel._locked = False
            panel.activateWindow()
            x0, y0 = tile.x(), tile.y()
            panel.activateWindow()
            panel.setFocus(Qt.FocusReason.OtherFocusReason)
            panel._hover_tile = tile
            for _ in range(5):
                QTest.keyClick(panel, Qt.Key.Key_Right)
            x1 = tile.x()
            QTest.keyClick(panel, Qt.Key.Key_Down)
            y1 = tile.y()
            QTest.keyClick(panel, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
            x2 = tile.x()
            panel._locked = True
            for _ in range(3):
                QTest.keyClick(panel, Qt.Key.Key_Left)
            x3 = tile.x()
            panel._locked = was_locked
            item = panel._find(tile.siid) or {}
            print(
                "nudge-test: start=(%d,%d) right*5=%d down=%d shift_right=%d locked_left*3=%d cfg=(%s,%s) hotkey=%s ok=%s"
                % (
                    x0, y0, x1, y1, x2, x3, item.get("x"), item.get("y"),
                    panel.cfg.get("hotkey"), getattr(panel, "_hotkey_ok", None),
                ),
                flush=True,
            )
            QTimer.singleShot(600, panel.close)
            QTimer.singleShot(900, app.quit)

        QTimer.singleShot(2600, _nudge_test)

    if "--hover-nudge-test" in sys.argv:
        # 自检用：真机场景——面板不抢前台，靠全局钩子接方向键
        import ctypes
        from PyQt6.QtCore import QTimer

        def _setup():
            tiles = sorted(
                [t for t in panel.buttons.values() if t.isVisible()],
                key=lambda t: (t.x(), t.y()),
            )
            if not tiles:
                print("hover-nudge-test: 没有可见按钮", flush=True)
                app.quit()
                return
            tile = tiles[0]
            panel.cfg["hover_activate"] = True
            panel._locked = False
            x0 = tile.x()
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            tl = tile.mapToGlobal(tile.rect().topLeft())
            # 用 Qt 的逻辑坐标移动光标，别跟 SetCursorPos 的物理像素混（高分屏会差一倍）
            QCursor.setPos(tl.x() + tile.width() // 2, tl.y() + tile.height() // 2)
            panel._hover_tick()
            hot = panel._hover_tile or tile
            x0 = hot.x()
            time.sleep(0.2)  # 等钩子线程把它挂上
            for _ in range(3):
                user32.keybd_event(0x27, 0, 0, 0)
                user32.keybd_event(0x27, 0, 2, 0)
            def _report():
                item = panel._find(hot.siid) or {}
                g = QCursor.pos()
                print(
                    "hover-nudge-test: siid=%s start_x=%d now_x=%d cfg_x=%s hook=%s"
                    % (hot.siid, x0, hot.x(), item.get("x"),
                       getattr(panel, "_hover_hook_ok", None)),
                    flush=True,
                )
                print(
                    "  probe cursor=%d,%d tile=%d,%d %dx%d want=%s locked=%s"
                    % (
                        g.x(), g.y(), tl.x(), tl.y(), tile.width(), tile.height(),
                        getattr(panel, "_hook_wanted", None), panel._locked,
                    ),
                    flush=True,
                )
                QTimer.singleShot(300, panel.close)
                QTimer.singleShot(700, app.quit)

            QTimer.singleShot(1200, _report)

        QTimer.singleShot(900, _setup)

    if "--dump-tiles" in sys.argv:
        # 自检用：打印每个按钮的屏幕矩形，方便外部精确悬停
        from PyQt6.QtCore import QTimer

        def _dump():
            for siid in sorted(panel.buttons):
                t = panel.buttons[siid]
                if not t.isVisible():
                    continue
                tl = t.mapToGlobal(t.rect().topLeft())
                print(
                    "tile %s %d,%d %dx%d" % (siid, tl.x(), tl.y(), t.width(), t.height()),
                    flush=True,
                )
            QTimer.singleShot(200, panel.close)
            QTimer.singleShot(600, app.quit)

        QTimer.singleShot(1200, _dump)

    if "--header-test" in sys.argv:
        # 自检用：隐藏标题栏后，按钮那块应该留在原地，不许整体上跳
        from PyQt6.QtCore import QTimer

        def _step1():
            panel.cfg["show_header"] = True
            panel._apply_header_visibility()
            QTimer.singleShot(250, _step2)

        def _step2():
            card = panel._card
            before = card.mapToGlobal(card.rect().topLeft()).y()
            panel._set_header(False)
            QTimer.singleShot(400, lambda: _step3(before))

        def _step3(before):
            card = panel._card
            after = card.mapToGlobal(card.rect().topLeft()).y()
            print(
                "header-test: card_y before=%d after=%d diff=%d"
                % (before, after, after - before),
                flush=True,
            )
            QTimer.singleShot(200, panel.close)
            QTimer.singleShot(600, app.quit)

        QTimer.singleShot(1500, _step1)

    if "--taskbar-rows-geom" in sys.argv:
        # 自检用：把任务栏页每行里各控件的 x/宽 打出来，看列有没有对齐
        from PyQt6.QtCore import QTimer

        def _dump():
            panel.open_settings()
            ensure = getattr(panel, "_settings_ensure_task", None)
            if callable(ensure):
                ensure()
            QApplication.processEvents()
            QTimer.singleShot(700, _measure)

        def _measure():
            win = getattr(panel, "_settings_win", None)
            rows = []
            if win is not None:
                from PyQt6.QtWidgets import QWidget as _W

                rows = win.findChildren(_W, "taskbarRow")
            for idx, row in enumerate(rows):
                kids = []
                for child in row.children():
                    if not hasattr(child, "geometry"):
                        continue
                    g = child.geometry()
                    kids.append("%s@%d w=%d" % (type(child).__name__, g.x(), g.width()))
                print(
                    "rows-geom: 行%d %dx%d → %s"
                    % (idx, row.width(), row.height(), " | ".join(kids)),
                    flush=True,
                )
            QTimer.singleShot(200, lambda: os._exit(0))

        QTimer.singleShot(2000, _dump)

    if "--settings-shot" in sys.argv:
        # 自检用：打开「详细设置」面板，截图并核对它没有压在面板上
        from PyQt6.QtCore import QTimer

        shot_file = os.path.join(str(app_dir()), "详细设置.png")
        holder = {}

        def _open():
            if "--settings-rename" in sys.argv:
                # 自检用：演示「改过名」的行长什么样
                items = panel._taskbar_items()
                if items:
                    items[0]["label"] = "客厅"
            panel.open_settings()
            holder["win"] = getattr(panel, "_settings_win", None)
            # 锁定后按钮右键必须是"什么都不发生"：只动内存里的 _locked，不写配置
            siids = [int(it["siid"]) for it in panel.tile_list if not it.get("hidden")]
            if siids:
                was = panel._locked
                panel._locked = True
                t0 = time.monotonic()
                panel._tile_menu(siids[0], QPoint())
                dt = time.monotonic() - t0
                panel._locked = was
                print(
                    "settings-shot: 锁定后右键调用 %.3fs 返回（应立即返回、不弹菜单）" % dt,
                    flush=True,
                )
            QTimer.singleShot(900, _grab)

        def _grab():
            win = holder.get("win")
            if win is None:
                print("settings-shot: 窗口没建出来", flush=True)
                QTimer.singleShot(200, app.quit)
                return
            wg = win.frameGeometry()
            pg = panel.frameGeometry()
            win.grab().save(shot_file)
            try:
                from PyQt6.QtWidgets import QScrollArea as _SA

                for sa in win.findChildren(_SA):
                    print(
                        "settings-shot: 常规页滚动条 max=%d"
                        % sa.verticalScrollBar().maximum(),
                        flush=True,
                    )
            except Exception:
                pass
            print(
                "settings-shot: win=(%d,%d) %dx%d panel=(%d,%d) %dx%d overlap=%s file=%s"
                % (
                    wg.x(), wg.y(), wg.width(), wg.height(),
                    pg.x(), pg.y(), pg.width(), pg.height(),
                    wg.intersects(pg), shot_file,
                ),
                flush=True,
            )
            # 再切到「任务栏」页截一张
            tab_task = getattr(panel, "_settings_tab_task", None)
            stack = getattr(panel, "_settings_stack", None)
            if tab_task is not None and stack is not None:
                ensure = getattr(panel, "_settings_ensure_task", None)
                if callable(ensure):
                    ensure()
                tab_task.setChecked(True)
                stack.setCurrentIndex(1)
                QTimer.singleShot(500, lambda: _grab_tab(win, wg))
                return
            win.close()
            QTimer.singleShot(200, panel.close)
            QTimer.singleShot(500, app.quit)

        def _grab_tab(win, wg):
            task_file = os.path.join(str(app_dir()), "详细设置_任务栏.png")
            win.grab().save(task_file)
            print(
                "settings-shot: 任务栏页 %dx%d file=%s" % (wg.width(), wg.height(), task_file),
                flush=True,
            )
            # 再滚到底截一张，快捷方式那几行在最下面
            try:
                from PyQt6.QtWidgets import QScrollArea

                seen = 0
                for area in win.findChildren(QScrollArea):
                    bar = area.verticalScrollBar()
                    bar.setValue(bar.maximum())
                    seen += 1
                print("settings-shot: 滚动区 %d 个已滚到底" % seen, flush=True)
                QApplication.processEvents()
            except Exception as exc:  # noqa: BLE001
                print("settings-shot: 滚动失败 %r" % (exc,), flush=True)
            QTimer.singleShot(300, lambda: _grab_bottom(win))

        def _grab_bottom(win):
            try:
                win.grab().save(os.path.join(str(app_dir()), "详细设置_任务栏_底部.png"))
                print("settings-shot: 任务栏页底部已截图", flush=True)
            except Exception:
                pass
            win.close()
            QTimer.singleShot(200, panel.close)
            QTimer.singleShot(500, app.quit)

        QTimer.singleShot(1500, _open)

    if "--settings-bottom-shot" in sys.argv:
        # 自检用：把「详细设置」常规页滚到底，截「按钮顺序与备注」那一段
        from PyQt6.QtCore import QTimer
        from PyQt6.QtWidgets import QScrollArea

        out = os.path.join(str(app_dir()), "设置_按钮备注.png")
        holder = {}

        def _open_bottom():
            panel.open_settings()
            holder["win"] = getattr(panel, "_settings_win", None)
            QTimer.singleShot(900, _scroll)

        def _scroll():
            win = holder.get("win")
            if win is None:
                print("bottom-shot: 窗口没建出来", flush=True)
                QTimer.singleShot(200, app.quit)
                return
            for area in win.findChildren(QScrollArea):
                bar = area.verticalScrollBar()
                bar.setValue(bar.maximum())
            QApplication.processEvents()
            QTimer.singleShot(400, _grab)

        def _grab():
            win = holder.get("win")
            try:
                win.grab().save(out)
                print(f"bottom-shot: {out}", flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"bottom-shot: 截图失败 {exc!r}", flush=True)
            win.close()
            QTimer.singleShot(200, panel.close)
            QTimer.singleShot(500, app.quit)

        QTimer.singleShot(1500, _open_bottom)

    if "--pin-click-test" in sys.argv:
        # 自检用：模拟点一下任务栏小按钮，之后每 300ms 报一次还在不在
        from PyQt6.QtCore import QTimer

        def _pin_state(tag):
            pins = list(getattr(panel, "_taskbar_pins", []) or [])
            vis = [p for p in pins if p.isVisible()]
            print(
                "pin-click-test: %-6s 小按钮 %d/%d 可见%s geo_miss=%s 全屏=%s"
                % (
                    tag,
                    len(vis),
                    len(pins),
                    "".join(
                        "%s%s" % (
                            p.key,
                            "✓" if p.isVisible() else "✗",
                        )
                        for p in pins
                    ),
                    getattr(panel, "_geo_miss", "?"),
                    panel._foreground_fullscreen(),
                ),
                flush=True,
            )
            return pins

        def _click():
            pins = _pin_state("点击前")
            target = next((p for p in pins if p.isVisible()), None)
            if target is None:
                print("pin-click-test: 没有可见的小按钮", flush=True)
                QTimer.singleShot(200, panel.close)
                QTimer.singleShot(400, app.quit)
                return
            print(
                "pin-click-test: 点 key=%s geo=%s"
                % (target.key, target.geometry().getRect()),
                flush=True,
            )
            # 不动真设备：把下发链路临时换成只打印
            original = panel._toggle
            panel._toggle = lambda s: print("pin-click-test: 触发 siid %s" % s, flush=True)
            try:
                from PyQt6.QtTest import QTest

                QTest.mouseClick(target, Qt.MouseButton.LeftButton)
            except Exception as exc:  # noqa: BLE001
                print("pin-click-test: 点击失败 %r" % (exc,), flush=True)
            panel._toggle = original
            for i in range(1, 13):
                QTimer.singleShot(300 * i, lambda i=i: _pin_state("+%dms" % (300 * i)))
            QTimer.singleShot(300 * 13, lambda: (panel.close(), app.quit()))

        QTimer.singleShot(1800, _click)

    if "--remarks-test" in sys.argv:
        # 自检用：备注和按钮名到底谁跟谁走（跑完还原配置，不改用户的东西）
        from PyQt6.QtCore import QTimer

        def _remarks_check():
            items = [it for it in panel.tile_list if int(it.get("siid") or 0) > 0]
            if len(items) < 2:
                print("remarks-test: 配置里按钮不到两路，测不了", flush=True)
                QTimer.singleShot(200, panel.close)
                QTimer.singleShot(400, app.quit)
                return
            sa = int(items[0]["siid"])
            sb = int(items[1]["siid"])
            snap = {s: dict(panel._find(s)) for s in (sa, sb)}
            a = panel._find(sa)
            print(
                "remarks-test: 起点 siid %d name=%r note=%r"
                % (sa, a.get("name"), a.get("note")),
                flush=True,
            )
            ch, fo = panel._apply_remarks({sa: "测试备注A"})
            a = panel._find(sa)
            print(
                "remarks-test: 没单独改过名 → 存备注 name=%r note=%r changed=%d followed=%d"
                % (a.get("name"), a.get("note"), ch, fo),
                flush=True,
            )
            b = panel._find(sb)
            b["name"] = "单独名B"
            ch2, fo2 = panel._apply_remarks({sb: "测试备注B"})
            b = panel._find(sb)
            print(
                "remarks-test: 单独改过名 → 只存备注 name=%r note=%r changed=%d followed=%d"
                % (b.get("name"), b.get("note"), ch2, fo2),
                flush=True,
            )
            print(
                "remarks-test: 下拉写法 %r / %r"
                % (tile_combo_label(a), tile_combo_label(b)),
                flush=True,
            )
            # 再验一条：面板上改名，任务栏那一颗上的字不能跟着变
            tb_before = panel._taskbar_label(str(sa))
            panel._find(sa)["name"] = "面板改名X"
            panel._taskbar_items()
            tb_after = panel._taskbar_label(str(sa))
            print(
                "remarks-test: 面板改名 → 任务栏 %r / %r %s"
                % (
                    tb_before,
                    tb_after,
                    "没跟着变" if tb_before == tb_after else "!!! 跟着变了",
                ),
                flush=True,
            )
            for s, old in snap.items():
                cur = panel._find(s)
                if cur is not None:
                    cur.clear()
                    cur.update(old)
            save_config(panel.cfg)
            print("remarks-test: 已还原", flush=True)
            QTimer.singleShot(200, panel.close)
            QTimer.singleShot(400, app.quit)

        QTimer.singleShot(1200, _remarks_check)

    if "--tile-test-shot" in sys.argv:
        # 自检用：把「按钮测试与备注」小窗开出来截一张
        from PyQt6.QtCore import QTimer

        out = os.path.join(str(app_dir()), "按钮测试与备注.png")
        holder = {}

        def _open_test_dlg():
            holder["dlg"] = panel._tile_test_dialog(None)
            QTimer.singleShot(800, _grab_test_dlg)

        def _grab_test_dlg():
            dlg = holder.get("dlg")
            if dlg is None:
                print("tile-test-shot: 窗口没建出来", flush=True)
                QTimer.singleShot(200, app.quit)
                return
            try:
                dlg.grab().save(out)
                g = dlg.frameGeometry()
                scr = QGuiApplication.primaryScreen()
                area = scr.availableGeometry() if scr is not None else None
                print(
                    "tile-test-shot: %dx%d at=(%d,%d) screen=%sx%s file=%s"
                    % (
                        dlg.width(),
                        dlg.height(),
                        g.x(),
                        g.y(),
                        area.width() if area else "?",
                        area.height() if area else "?",
                        out,
                    ),
                    flush=True,
                )
            except Exception as exc:  # noqa: BLE001
                print(f"tile-test-shot: 截图失败 {exc!r}", flush=True)
            dlg.close()
            QTimer.singleShot(200, panel.close)
            QTimer.singleShot(500, app.quit)

        QTimer.singleShot(1500, _open_test_dlg)

    if "--choose-shot" in sys.argv:
        # 自检用：把「认出这些开关」的勾选单开出来截一张（不联网，喂假清单）
        from PyQt6.QtCore import QTimer
        from PyQt6.QtWidgets import QApplication as _SA, QDialog as _SD

        out = os.path.join(str(app_dir()), "认出这些开关.png")

        def _open_choose():
            QTimer.singleShot(800, _grab_choose)
            panel._choose_channels_dialog(None, [2, 3, 4, 6, 7, 8, 9, 10])

        def _grab_choose():
            dlg = None
            for widget in _SA.topLevelWidgets():
                if (
                    isinstance(widget, _SD)
                    and widget.windowTitle() == "认出这些开关"
                    and widget.isVisible()
                ):
                    dlg = widget
            if dlg is None:
                print("choose-shot: 窗口没弹出来", flush=True)
                QTimer.singleShot(200, app.quit)
                return
            dlg.grab().save(out)
            print(
                "choose-shot: %dx%d file=%s" % (dlg.width(), dlg.height(), out), flush=True
            )
            dlg.reject()

        def _bye():
            panel.close()
            QTimer.singleShot(300, app.quit)

        QTimer.singleShot(1200, _open_choose)
        QTimer.singleShot(2200, _bye)

    if "--menu-shot" in sys.argv:
        # 自检用：真的把菜单弹出来，看它落在哪（Qt 自己的坐标，不受缩放干扰）
        from PyQt6.QtCore import QTimer

        holder = {}

        def _show():
            menu = panel._settings_menu()
            menu.ensurePolished()
            hint = menu.sizeHint()
            start = panel.mapToGlobal(panel.rect().center())
            menu.popup(panel._menu_pos(hint.width(), hint.height(), start))
            holder["menu"] = menu
            QTimer.singleShot(800, _report)

        def _report():
            menu = holder.get("menu")
            if menu is None:
                app.quit()
                return
            mg = menu.geometry()
            pg = panel.frameGeometry()
            print(
                "menu-shot: menu=(%d,%d) %dx%d panel=(%d,%d) %dx%d overlap=%s"
                % (
                    mg.x(), mg.y(), mg.width(), mg.height(),
                    pg.x(), pg.y(), pg.width(), pg.height(),
                    mg.intersects(pg),
                ),
                flush=True,
            )
            menu.close()
            QTimer.singleShot(200, panel.close)
            QTimer.singleShot(500, app.quit)

        QTimer.singleShot(1500, _show)

    if "--menu-test" in sys.argv:
        # 自检用：设置菜单不管从哪弹，都不能压在面板上
        from PyQt6.QtCore import QTimer

        def _check():
            menu = panel._settings_menu()
            menu.ensurePolished()
            hint = menu.sizeHint()
            geo = panel.frameGeometry()
            cases = {
                "panel_right_click": panel.mapToGlobal(panel.rect().center()),
                "tray_corner": QCursor.pos(),
            }
            for name, start in cases.items():
                pos = panel._menu_pos(hint.width(), hint.height(), start)
                rect = QRect(pos.x(), pos.y(), hint.width(), hint.height())
                print(
                    "menu-test: %s start=%d,%d menu=%d,%d %dx%d overlap=%s"
                    % (
                        name, start.x(), start.y(), pos.x(), pos.y(),
                        hint.width(), hint.height(), rect.intersects(geo),
                    ),
                    flush=True,
                )
            menu.deleteLater()
            QTimer.singleShot(200, panel.close)
            QTimer.singleShot(600, app.quit)

        QTimer.singleShot(1500, _check)

    if "--ratio-dialog-test" in sys.argv:
        # 自检用：在按钮样式窗口里选「自定义比例」并填 7:3，点确定后看配置里有没有只写到这个按钮
        from PyQt6.QtCore import QTimer

        shot_file = os.path.join(str(app_dir()), "按钮样式_比例.png")

        def _drive_ratio():
            from PyQt6.QtWidgets import (
                QApplication as _QApp,
                QComboBox,
                QDialogButtonBox,
                QLineEdit as _LE,
            )

            for widget in _QApp.topLevelWidgets():
                try:
                    if not (
                        widget.isVisible()
                        and str(widget.windowTitle()).startswith("按钮样式")
                    ):
                        continue
                    for combo in widget.findChildren(QComboBox):
                        idx = combo.findData("custom")
                        if idx >= 0:
                            combo.setCurrentIndex(idx)
                            break
                    for edit in widget.findChildren(_LE):
                        if "宽:高" in str(edit.placeholderText()):
                            edit.setText("7:3")
                            break
                    _QApp.processEvents()
                    widget.grab().save(shot_file)
                    box = widget.findChild(QDialogButtonBox)
                    for btn in box.buttons():
                        if btn.text() == "确定":
                            btn.click()
                except Exception as exc:
                    print("ratio-drive error:", exc, flush=True)

        QTimer.singleShot(2400, _drive_ratio)
        panel._tile_text_dialog(6)
        import json as _json

        with open(os.path.join(str(app_dir()), "config.json"), encoding="utf-8") as fh:
            disk = _json.load(fh)
        got = [
            (t.get("siid"), t.get("shape"), t.get("custom_ratio"))
            for t in disk.get("tiles", [])
        ]
        print("ratio-dialog saved:", got, flush=True)
        print("ratio-dialog px:", panel._cell_px(panel._find(6) or {}), flush=True)
        print("ratio-dialog shot:", shot_file, flush=True)
        QTimer.singleShot(300, app.quit)

    if "--text-dialog-test" in sys.argv:
        # 自检用：打开按钮样式窗口，改形状/大小/字号后点「确定」，看是否真的落到配置里
        index = sys.argv.index("--text-dialog-test")
        shot_file = os.path.join(str(app_dir()), "按钮样式窗口.png")
        if index + 1 < len(sys.argv) and not sys.argv[index + 1].startswith("--"):
            shot_file = sys.argv[index + 1]
        from PyQt6.QtCore import QTimer

        def _open_text_dialog():
            from PyQt6.QtWidgets import (
                QApplication as _QApp,
                QComboBox,
                QDialogButtonBox,
                QSpinBox,
            )

            def _drive():
                for widget in _QApp.topLevelWidgets():
                    try:
                        if widget.isVisible() and str(widget.windowTitle()).startswith("按钮样式"):
                            spins = widget.findChildren(QSpinBox)
                            combos = widget.findChildren(QComboBox)
                            if spins:
                                spins[0].setValue(23)  # 字号 23 px
                            if combos:
                                idx = combos[0].findData("rect")  # 形状 -> 横向长方形
                                if idx >= 0:
                                    combos[0].setCurrentIndex(idx)
                            if len(combos) > 1:
                                combos[1].setCurrentText("130 %")  # 大小，手填自定义值
                                combos[1].lineEdit().editingFinished.emit()
                            _QApp.processEvents()
                            widget.grab().save(shot_file)
                            panel.grab().save(os.path.join(str(app_dir()), "按钮样式_预览.png"))
                            dlg_geo = widget.geometry()
                            pan_geo = panel.frameGeometry()
                            now = panel._find(6)
                            print(
                                "dialog=", dlg_geo.getRect(),
                                "panel=", pan_geo.getRect(),
                                "overlap=", dlg_geo.intersects(pan_geo),
                                "preview=", now.get("shape"), now.get("scale"), now.get("font_size"),
                                flush=True,
                            )
                            box = widget.findChild(QDialogButtonBox)
                            for btn in box.buttons():
                                if btn.text() == "确定":
                                    btn.click()
                    except Exception as exc:
                        print("drive error:", exc, flush=True)

            QTimer.singleShot(2500, _drive)
            panel._tile_text_dialog(6)
            import json as _json

            with open(os.path.join(str(app_dir()), "config.json"), encoding="utf-8") as fh:
                disk = _json.load(fh)
            saved = [
                (t.get("shape"), t.get("scale"), t.get("font_size"))
                for t in disk.get("tiles", [])
                if int(t.get("siid", -1)) == 6
            ]
            print("after_ok=", saved, flush=True)
            os._exit(0)

        QTimer.singleShot(2500, _open_text_dialog)

    if "--color-dialog-test" in sys.argv:
        # 自检用：打开取色器，看是否激活、是否压在面板上
        index = sys.argv.index("--color-dialog-test")
        shot_file = os.path.join(str(app_dir()), "取色器窗口.png")
        if index + 1 < len(sys.argv) and not sys.argv[index + 1].startswith("--"):
            shot_file = sys.argv[index + 1]
        from PyQt6.QtCore import QTimer

        def _open_picker():
            from PyQt6.QtGui import QColor as _QColor
            from PyQt6.QtWidgets import QApplication as _QApp

            def _snap_picker():
                for widget in _QApp.topLevelWidgets():
                    try:
                        if widget.isVisible() and widget.metaObject().className().startswith("QColorDialog"):
                            widget.grab().save(shot_file)
                            dlg_geo = widget.geometry()
                            pan_geo = panel.frameGeometry()
                            print(
                                "picker_visible=", widget.isVisible(),
                                "active=", widget.isActiveWindow(),
                                "dialog=", dlg_geo.getRect(),
                                "panel=", pan_geo.getRect(),
                                "overlap=", dlg_geo.intersects(pan_geo),
                                flush=True,
                            )
                    except Exception:
                        pass
                os._exit(0)

            QTimer.singleShot(2500, _snap_picker)
            panel._ask_color_dialog(_QColor("#FFD93D"), "文字颜色 · 自检")

        QTimer.singleShot(2500, _open_picker)

    if "--style-demo" in sys.argv:
        # 自检用：给两个按钮设不同字号/字体/颜色，验证单按钮文字样式
        from PyQt6.QtCore import QTimer

        def _style_demo():
            for siid, px, fam, col in (
                (6, 22, "SimHei", "#FFD93D"),
                (8, 9, "", "#22D3EE"),
            ):
                if siid in panel.buttons:
                    panel.set_tile_font(siid, px)
                    panel.set_tile_family(siid, fam)
                    panel.set_tile_color(siid, col)

        QTimer.singleShot(2500, _style_demo)

    if "--shot-themes" in sys.argv:
        index = sys.argv.index("--shot-themes")
        outdir = sys.argv[index + 1] if index + 1 < len(sys.argv) else "."
        from PyQt6.QtCore import QTimer
        import copy as _copy

        delay = 20000
        if "--shot-delay" in sys.argv:
            i2 = sys.argv.index("--shot-delay")
            if i2 + 1 < len(sys.argv):
                try:
                    delay = int(float(sys.argv[i2 + 1]) * 1000)
                except ValueError:
                    pass

        def _snap_all():
            saved = _copy.deepcopy(panel.cfg)
            for key, _label in THEME_ORDER:
                panel.set_theme(key)
                QApplication.processEvents()
                panel.repaint()
                QApplication.processEvents()
                path = os.path.join(outdir, f"theme_{key}.png")
                panel.grab().save(path)
                print("saved", path, flush=True)
            panel.cfg.clear()
            panel.cfg.update(saved)
            save_config(panel.cfg)
            os._exit(0)

        QTimer.singleShot(delay, _snap_all)

    if "--resize-test" in sys.argv:
        from PyQt6.QtCore import QEvent, QPointF, QTimer
        from PyQt6.QtGui import QMouseEvent

        def _resize_probe():
            # 模拟把鼠标压在右下角再往右下拖 90 像素，看 scale 和窗口尺寸是否真的变
            before = (panel.width(), panel.height(), round(panel.scale, 3))
            x, y = panel.width() - 6, panel.height() - 6
            origin = panel.mapToGlobal(panel.rect().topLeft())
            press = QMouseEvent(
                QEvent.Type.MouseButtonPress,
                QPointF(x, y),
                QPointF(origin.x() + x, origin.y() + y),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(panel, press)
            edge = panel._resize_edge
            move = QMouseEvent(
                QEvent.Type.MouseMove,
                QPointF(x + 90, y),
                QPointF(origin.x() + x + 90, origin.y() + y),
                Qt.MouseButton.NoButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(panel, move)
            release = QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                QPointF(x + 90, y),
                QPointF(origin.x() + x + 90, origin.y() + y),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(panel, release)
            after = (panel.width(), panel.height(), round(panel.scale, 3))
            print(f"edge={edge} before={before} after={after}", flush=True)
            os._exit(0)

        QTimer.singleShot(3000, _resize_probe)

    if "--fs-guard-test" in sys.argv:
        # 自检用：前台进入全屏时，任务栏小按钮应该自己收起来
        from PyQt6.QtCore import QTimer

        def _fs_tick(n=0):
            pins = getattr(panel, "_taskbar_pins", []) or []
            shown = sum(1 for p in pins if p.isVisible())
            print(
                "fs-guard: %ds fs=%s 小按钮可见=%d/%d"
                % (n, panel._foreground_fullscreen(), shown, len(pins)),
                flush=True,
            )
            if n >= 11:
                os._exit(0)
            QTimer.singleShot(1000, lambda: _fs_tick(n + 1))

        QTimer.singleShot(1500, _fs_tick)

    if "--dialog-test" in sys.argv:
        from PyQt6.QtCore import QTimer

        QTimer.singleShot(3000, panel._ask_grid)

        def _shot_dialog():
            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                screen.grabWindow(0).save(str(app_dir() / "dialog_test.png"))
            os._exit(0)

        QTimer.singleShot(9000, _shot_dialog)

    # 界面卡死自救：25 秒没心跳就落栈退出，服务会重新拉起面板
    if not any(a.startswith("--") for a in sys.argv[1:]):
        _install_ui_watchdog()
    return app.exec()


def first_run_setup(cfg: dict) -> bool:
    """第一次用（配置里还没账户）：先把账号 ID、通行证、设备号填上。

    返回 True 表示填好了继续启动，False 表示用户选择退出。
    """
    from PyQt6.QtCore import QThread, Qt, pyqtSignal
    from PyQt6.QtGui import QGuiApplication
    from PyQt6.QtWidgets import (
        QDialog,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QListWidget,
        QListWidgetItem,
        QPushButton,
        QVBoxLayout,
    )

    dlg = QDialog()
    dlg.setWindowTitle("首次使用 · 填米家账户")
    dlg.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
    dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    lay = QVBoxLayout(dlg)
    lay.setContentsMargins(18, 16, 18, 14)
    lay.setSpacing(8)

    head = QLabel(
        "这个面板要读米家里那台插排的状态，先把下面三样填上。\n"
        "这些信息只存在本机的 config.json 里，程序不会发到别的地方。"
    )
    head.setWordWrap(True)
    lay.addWidget(head)

    steps = QLabel(
        "怎么取：浏览器（建议无痕窗口）打开 i.mi.com 登录小米账号 → F12 → "
        "应用 / Application → Cookie → https://account.xiaomi.com\n"
        "· userId 那一行 → 账号 ID\n"
        "· passToken 那一行（很长）→ 通行证；这是登录凭据，别外发\n"
        "· 设备号不用手抄：点「从账号里挑…」，读出设备清单后选插排那一台"
    )
    steps.setStyleSheet("color:#7C8698; font-size:11px;")
    steps.setWordWrap(True)
    steps.setMinimumWidth(560)
    lay.addWidget(steps)

    def add_field(caption, value, placeholder, button=None):
        line = QHBoxLayout()
        line.setSpacing(8)
        cap = QLabel(caption)
        cap.setFixedWidth(66)
        edit = QLineEdit(str(value or ""))
        edit.setPlaceholderText(placeholder)
        edit.setMinimumWidth(360)
        line.addWidget(cap)
        line.addWidget(edit, 1)
        if button is not None:
            line.addWidget(button)
        lay.addLayout(line)
        return edit

    uid_edit = add_field("账号 ID", cfg.get("user_id"), "userId，一串数字")
    tok_edit = add_field("通行证", cfg.get("pass_token"), "passToken，很长的一串")
    pick_btn = QPushButton("从账号里挑…")
    pick_btn.setFixedWidth(110)
    did_edit = add_field("设备号", cfg.get("did"), "did，点右边从账号里挑", pick_btn)

    status = QLabel("填好点下面「保存并启动」。")
    status.setStyleSheet("color:#7C8698; font-size:11px;")
    status.setWordWrap(True)
    lay.addWidget(status)

    save_btn = QPushButton("保存并启动")
    quit_btn = QPushButton("退出")
    save_btn.setFixedWidth(120)
    quit_btn.setFixedWidth(88)
    btn_line = QHBoxLayout()
    btn_line.addStretch(1)
    btn_line.addWidget(quit_btn)
    btn_line.addWidget(save_btn)
    lay.addLayout(btn_line)

    class _Picker(QThread):
        done = pyqtSignal(object, str)

        def __init__(self, uid, token):
            super().__init__()
            self.uid = uid
            self.token = token

        def run(self):
            try:
                from cloud import MiCloudClient

                client = MiCloudClient(self.uid, self.token, "0")
                self.done.emit(client.device_list(), "")
            except Exception as exc:  # noqa: BLE001
                self.done.emit(None, str(exc))

    holder = {}

    def on_devices(items, error):
        pick_btn.setEnabled(True)
        pick_btn.setText("从账号里挑…")
        if error:
            status.setText("没读到设备列表：" + str(error)[:140])
            return
        items = items or []
        if not items:
            status.setText("这个账号下没读到设备，检查一下登录的是不是有插排的那个账号。")
            return
        if len(items) == 1:
            did_edit.setText(items[0]["did"])
            status.setText("就一台设备，已填入：%s" % (items[0].get("name") or items[0]["did"]))
            return

        choose = QDialog(dlg)
        choose.setWindowTitle("挑插排那一台")
        cl = QVBoxLayout(choose)
        cl.setContentsMargins(14, 12, 14, 12)
        lst = QListWidget(choose)
        lst.setMinimumWidth(480)
        for item in items:
            lst.addItem(
                QListWidgetItem(
                    "%s · %s · %s · %s"
                    % (
                        item.get("name") or "未命名设备",
                        item.get("model") or "-",
                        "在线" if item.get("online") else "离线",
                        item.get("did"),
                    )
                )
            )
        lst.setCurrentRow(0)
        cl.addWidget(lst)
        ok_btn = QPushButton("就是这台")
        cl.addWidget(ok_btn)
        chosen = {"did": ""}

        def take():
            row = lst.currentRow()
            if 0 <= row < len(items):
                chosen["did"] = items[row]["did"]
            choose.accept()

        ok_btn.clicked.connect(take)
        if choose.exec() == QDialog.DialogCode.Accepted and chosen["did"]:
            did_edit.setText(chosen["did"])
            status.setText("设备号已填入，点「保存并启动」。")
        else:
            status.setText("没选设备，可以再点一次「从账号里挑…」。")

    def do_pick():
        uid = uid_edit.text().strip()
        token = tok_edit.text().strip()
        if not uid or not token:
            status.setText("先填「账号 ID」和「通行证」，才能读设备列表。")
            return
        pick_btn.setEnabled(False)
        pick_btn.setText("读取中…")
        status.setText("正在读设备列表，网慢的话要几秒…")
        thread = _Picker(uid, token)
        thread.done.connect(on_devices)
        holder["thread"] = thread
        thread.start()

    pick_btn.clicked.connect(do_pick)

    accepted = {"ok": False}

    def do_save():
        uid = uid_edit.text().strip()
        token = tok_edit.text().strip()
        did = did_edit.text().strip()
        missing = [
            name
            for name, value in (("账号 ID", uid), ("通行证", token), ("设备号", did))
            if not value
        ]
        if missing:
            status.setText("还差：" + "、".join(missing))
            return
        cfg["user_id"] = uid
        cfg["pass_token"] = token
        cfg["did"] = did
        save_config(cfg)
        accepted["ok"] = True
        dlg.accept()

    save_btn.clicked.connect(do_save)
    quit_btn.clicked.connect(dlg.reject)

    dlg.adjustSize()
    screen = QGuiApplication.primaryScreen()
    if screen is not None:
        area = screen.availableGeometry()
        dlg.move(
            area.left() + max(0, (area.width() - dlg.width()) // 2),
            area.top() + max(0, (area.height() - dlg.height()) // 2),
        )
    dlg.show()
    dlg.raise_()
    dlg.activateWindow()
    dlg.exec()

    thread = holder.get("thread")
    if thread is not None:
        try:
            thread.wait(2000)
        except Exception:
            pass
    return bool(accepted["ok"])


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    if os.environ.get("MISTRIP_FAULT"):
        # 排查原生崩溃用：把 C 层和 Python 栈都落到文件里
        import faulthandler

        try:
            _fh = open(os.path.join(str(app_dir()), "fault.txt"), "w", encoding="utf-8")
            faulthandler.enable(_fh, all_threads=False)
        except Exception:
            pass

    args = {a.lower() for a in sys.argv[1:]}
    if "--service-run" in args:
        mod = service_module()
        if mod is None:
            return 1
        return mod.run_service()
    if "--service-install" in args:
        mod = service_module()
        if mod is None:
            return 1
        ok, msg = mod.install(mod.service_command_line())
        mod.log(f"安装服务 ok={ok} {msg}")
        print(msg)
        return 0 if ok else 1
    if "--service-uninstall" in args:
        mod = service_module()
        if mod is None:
            return 1
        ok, msg = mod.uninstall()
        mod.log(f"卸载服务 ok={ok} {msg}")
        print(msg)
        return 0 if ok else 1
    if "--service-status" in args:
        mod = service_module()
        if mod is None:
            print("服务模块不可用")
            return 1
        code, text = mod.state()
        print(f"已安装={mod.installed()} 状态={text}（{code}）")
        return 0
    if "--autostart-on" in args:
        set_autostart(True)
        print(f"已开启开机自启：{autostart_command()}")
        return 0
    if "--autostart-off" in args:
        set_autostart(False)
        print("已关闭开机自启")
        return 0
    if "--list" in args:
        return cmd_list()
    if "--version" in args:
        text = f"{APP_NAME} {APP_VERSION}（{APP_DATE}）"
        try:
            if sys.stdout is not None:
                print(text)
            else:
                # 打包成窗口程序后没有控制台，用消息框把版本号显出来
                import ctypes

                ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x00000040)
        except Exception:
            pass
        return 0
    if "--probe" in args:
        return cmd_probe()
    if "-h" in args or "--help" in args:
        print(__doc__)
        return 0
    return run_gui()


if __name__ == "__main__":
    sys.exit(main())

