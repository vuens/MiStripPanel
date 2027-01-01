> **已冻结（1.1.1）**：这是上一代 Python + PyQt6 实现，功能已与新版对齐，之后不再更新、不再修 bug。
> 新功能与新修复只进仓库根目录的正式版（Tauri 2 + Rust）。本目录仅作源码留档与对照。
> 这一版当年的完整 README 原文另存为 `README-旧版.md`（功能、主题、格子、按钮样式的细节都在里面）。
# 显示器电源面板 · MiStripPanel

一个放在 Windows 桌面上的小悬浮面板，用来一键开关米家「显示器插排」（带独立开关的插排）。
每一路插孔、总开关、指示灯都能单独摆一个按钮，也能把它们挂到任务栏上。

不经过 Home Assistant，直接用小米账号直连米家云：`passToken → ssecurity + serviceToken → api.io.mi.com miotspec`。

- 版本：**1.1.1（最终版）**
- 平台：Windows 10 / 11
- 许可：MIT

## 下载即用（最终版成品）

- GitHub：[MiStripPanel-1.1.1-win64.zip](https://github.com/vuens/MiStripPanel/releases/download/v1.1.1/MiStripPanel-1.1.1-win64.zip)
- Gitee（国内更快）：[MiStripPanel-1.1.1-win64.zip](https://gitee.com/vuens/MiStripPanel/releases/download/v1.1.1/MiStripPanel-1.1.1-win64.zip)

解压到任意文件夹，双击 `MiStripPanel.exe`。1.1.1 之后不再出新的 Python 版，新功能只进仓库根目录的正式版。

## 下载即用（Release 页）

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
- 任务栏小按钮：把某几路挂到开始按钮右边，名字与面板独立；全屏视频时自动收起，不挡画面
- 按钮测试与备注窗：自动识别这台设备有几路，逐路断电闪一下，让你认出哪个孔是哪路；不存在的路可以不列
- 呼出快捷键三段轮：叫到最上层 → 取消总在最前 → 收起
- 深色/浅色多套配色、面板缩放、透明度、按钮形状（方形/圆形/长条/竖排）、自定义行列

## 从源码运行

```powershell
git clone https://github.com/vuens/MiStripPanel.git   # 或 https://gitee.com/vuens/MiStripPanel.git
cd MiStripPanel
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python panel.py
```

## 自己打包

```powershell
.\build.ps1        # 出 dist\MiStripPanel.exe
.\build.ps1 -Zip   # 再出 release\MiStripPanel-<版本>-win64\ 和同名 zip
```

版本号只有一处：`panel.py` 顶部的 `APP_VERSION` / `APP_DATE`。打包脚本会读它，写进 exe 属性、发布目录名和 zip 名，
界面上也能看到（详细设置标题右边、右键菜单最后一行、托盘菜单最后一行）。

## 命令行

```text
MiStripPanel.exe                 启动面板
MiStripPanel.exe --list          打印每一路的当前状态
MiStripPanel.exe --probe         逐路断电 4 秒再恢复，用来认出哪一路是哪台显示器
MiStripPanel.exe --version       显示版本
MiStripPanel.exe --service-install / --service-uninstall / --service-status   守护服务
```

## 已知限制

- 只支持 Windows（用了 `winreg`、任务栏窗口定位等 Win32 能力）
- 没做数字签名，个别杀软会对 PyInstaller 单文件 exe 误报，加信任即可，或自行用源码打包
- 任务栏小按钮用 Win32 定位，第三方任务栏工具（Start11 等）重排任务栏时会自己重新对位

## 许可

MIT，见 [LICENSE](LICENSE)。
