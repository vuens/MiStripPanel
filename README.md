# 显示器电源面板 · MiStripPanel

放在 Windows 桌面上的小悬浮面板，用来一键开关米家「显示器插排」（带独立开关的插排）。
每一路插孔、总开关、指示灯都能单独摆一个按钮，也能把它们挂到任务栏上。

不经过 Home Assistant，直接用小米账号直连米家云：`passToken → ssecurity + serviceToken → api.io.mi.com miotspec`。

- 版本：**2.0.0**（Tauri 2 + Rust，正式版）
- 平台：Windows 10 / 11
- 许可：MIT

## 目录结构

```
MiStripPanel/
├─ src/                Rust 后端：IPC 命令、窗口、托盘、热键、轮询、单实例、自启/服务
├─ ui/                 前端（无框架，原生 HTML/CSS/JS，编译期嵌进 exe）
├─ icons/              应用图标（png/ico 一套）
├─ Cargo.toml          版本号唯一来源（<version>）
├─ tauri.conf.json     窗口与打包配置
├─ build.ps1           打包：编译 + 拼 release\MiStripPanel-<版本>-win64\（-Zip 再压包并扫隐私串）
└─ MiStripPanel-py/    旧 Python 版源码（1.1.1，**已冻结**，只留档不再更新）
```

## 下载即用

GitHub：[Releases](https://github.com/vuens/MiStripPanel/releases) · Gitee：[发行版](https://gitee.com/vuens/MiStripPanel/releases)

下载 `MiStripPanel-<版本>-win64.zip`，解压到任意文件夹，双击 `MiStripPanel.exe`。
国内下载走 Gitee 会快很多。

程序是单文件绿色版，不写注册表（只有主动勾选「开机自启」「以系统服务启动」时才会写）。
详细用法见包里的 `使用说明.txt`。

## 第一次使用

启动会要求填三样东西（只存在本机程序目录的 `config.json` 里，不会上传到别处）：

1. **账号 ID** —— 小米账号的 userId
2. **通行证** —— passToken，登录凭据，别外发
3. **设备号** —— did，点「从账号里挑…」读设备列表，选插排那一台

拿前两样：浏览器无痕窗口打开 `i.mi.com` 登录 → F12 → 应用 / Application → 存储 → Cookie → `https://account.xiaomi.com`
· `userId` 那一行就是账号 ID
· `passToken` 那一行就是通行证

## 主要功能

- 面板按钮：单击开关某一路；右键改名、改插孔号、闪烁识别、隐藏、改样式、移动
- 按钮备注与按钮名分开：备注写「这个孔接的是什么」，按钮字默认跟备注，单独改过之后两者脱钩
- 任务栏小按钮：把某几路挂到开始按钮右边，名字与面板独立；全屏视频/游戏时自动收起，不挡画面
- 按钮测试与备注窗：自动识别这台设备有几路，逐路断电闪一下，让你认出哪个孔是哪路
- 呼出快捷键三段轮：叫到最上层 → 取消总在最前 → 收起
- 快捷方式按钮：把某个目录（默认桌面）里的快捷方式挂成面板按钮，双击照原程序打开
- 深色/浅色多套配色、面板缩放、透明度、按钮形状（方形/圆形/长条/竖排）、自定义行列
- 开机自启与守护服务：面板被关掉/崩了，5 秒内拉回来；托盘「退出」会写暂停标记，本次开机不再拉起

## 从源码构建

```powershell
git clone https://github.com/vuens/MiStripPanel.git   # 或 https://gitee.com/vuens/MiStripPanel.git
cd MiStripPanel
cargo build --release        # 出 target\release\MiStripPanel.exe（前端资源已内嵌）
.\build.ps1                  # 或：拼 release\MiStripPanel-<版本>-win64\
.\build.ps1 -Zip             # 再压 zip，并解包扫本机路径/凭据
```

> 改了 `ui\` 下的 html/css/js **必须重新编译**（必要时 touch 一下 `src\main.rs`），否则跑的还是旧页面：前端资源是编译期嵌进二进制的。

版本号只有一处：`Cargo.toml` 的 `version`。打包脚本读它写进发布目录名与 zip 名；界面上的版本也来自 `CARGO_PKG_VERSION`。

## 命令行

```text
MiStripPanel.exe                 启动面板
MiStripPanel.exe --list          打印每一路的当前状态
MiStripPanel.exe --probe         逐路断电 4 秒再恢复，用来认出哪一路是哪台显示器
MiStripPanel.exe --version       显示版本
MiStripPanel.exe --settings      直接打开详细设置
MiStripPanel.exe --service-install / --service-uninstall / --service-status   守护服务
```

## 旧版（Python 1.1.1，最终版）

`MiStripPanel-py/` 是上一代 Python + PyQt6 实现，功能对得上但不再加功能、不修 bug，1.1.1 就是它的最终版。

最终版成品直接下（解压双击 `MiStripPanel.exe`，41 MB）：

- GitHub：[MiStripPanel-1.1.1-win64.zip](https://github.com/vuens/MiStripPanel/releases/download/v1.1.1/MiStripPanel-1.1.1-win64.zip)
- Gitee（国内更快）：[MiStripPanel-1.1.1-win64.zip](https://gitee.com/vuens/MiStripPanel/releases/download/v1.1.1/MiStripPanel-1.1.1-win64.zip)

只想跑源码：进 `MiStripPanel-py/`，`python -m venv .venv` → `pip install -r requirements.txt` → `python panel.py`；
自己打包用同目录的 `build.ps1`。它与本版共用同一份 `config.json` 字段，装到同一个目录可以互相接手。

## 已知限制

- 只支持 Windows（用了任务栏窗口定位、服务、UAC 等 Win32 能力）
- 没做数字签名，个别杀软会对无签名 exe 误报，加信任即可，或自行用源码构建
- 任务栏小按钮用 Win32 定位，第三方任务栏工具（Start11 等）重排任务栏时会自己重新对位

## 许可

MIT，见 [LICENSE](LICENSE)。
