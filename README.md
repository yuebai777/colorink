# Colorink

[![Documentation](https://img.shields.io/badge/官方文档-在线使用手册-3eaf7c?style=for-the-badge&logo=gitbook&logoColor=white)](https://yuebai777.github.io/colorink/)
[![Latest Release](https://img.shields.io/github/v/release/yuebai777/colorink?style=for-the-badge&color=orange)](https://github.com/yuebai777/colorink/releases/latest)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg?style=for-the-badge)](LICENSE)

> 📖 **官方在线文档 & 图文使用手册**：**[https://yuebai777.github.io/colorink/](https://yuebai777.github.io/colorink/)**  
> 专为画师与设计师打造，覆盖 3 分钟快速上手、像素放大镜手势、LAB 和弦与 SAI 中间色混色、按软件独立外观、多区域硬件灰度滤镜，以及 CSP / Photoshop / PhotoCraft / SAI2 / 优动漫同步教程。

基于 PyQt6 的 Windows 桌面取色器与调色工作台，集全局像素放大镜、六大高精度色空间、SAI 风格中间色混色、多区域硬件 OKLCh 灰度滤镜与毫秒级绘画软件同步于一体。

当前版本：**v1.8.29**

[📖 在线文档](https://yuebai777.github.io/colorink/) · [⬇️ 软件下载](https://yuebai777.github.io/colorink/download/) · [💬 QQ 交流群](#交流群) · [✨ 功能特性](#功能特性) · [⌨️ 快捷键速查](#快捷键可在设置中修改) · [🏆 爱发电赞助](#支持作者)

<p align="center">
  <img src="docs/public/shots/hero-stage.webp" alt="Colorink 桌面色彩工作台界面概览" width="760" />
</p>

## 交流群

遇到问题、想反馈建议，或跟其他画师交流调色工作流？欢迎扫码加入 QQ 交流群：

<p align="center">
    <img src="docs/public/community-qrcode.jpg" alt="Colorink QQ 交流群" width="220" title="扫描加入 Colorink QQ 交流群">
</p>

群号：**1108560464**（也欢迎在 **[在线反馈与路线图](https://yuebai777.github.io/colorink/feedback/)** 免登录提交建议与投票）

## 下载

最新版下载页：**https://yuebai777.github.io/colorink/download/** ｜ **[GitHub Releases](https://github.com/yuebai777/colorink/releases/latest)**

- **`Colorink-Setup.exe`（Windows 安装版，推荐）**：基于 Inno Setup 6，可选当前用户免管理员权限或全机器安装，支持快捷方式、干净卸载与应用内静默自动更新；
- **`Colorink.exe`（单文件绿色版）**：单个 EXE 双击即用，免安装免解压；
- **`Colorink-Onedir.zip`（目录绿色版）**：解压目录运行，冷启动更快。

> 如果 Windows 弹出「Windows 已保护你的电脑」，点击「更多信息」→「仍要运行」即可。

### 环境要求

- Windows 10 或 Windows 11（64 位）
- 无需安装 Python 或任何其它运行库（发布版已内置 Rust DComp 灰度引擎与全部依赖）

## 功能特性

- **全局像素放大镜与多像素采样**
  - 任意位置按 `Ctrl+Alt+Q` 离屏定格呼出，零窗口自身干扰，完美适配多显示器与混合 DPI 缩放；
  - 支持 `2×~20×` 滚轮缩放、`1 / 2 / 3`（或 `R`）切换 `1×1 / 3×3 / 5×5` 多像素均值采样、`Alt` 冻结动态画面、`Shift` 锁轴、`Ctrl` 连续取色，以及 `H` 键开关无焦点快捷键提示浮层；
  - 确认取色后瞬时 flush 写入绘画软件并等待按键物理抬起再交还上下文，落笔第一笔零色偏、不吃首击。
- **五大色彩模块、LAB 环形色盘与和弦配色**
  - 主窗口的标签栏支持滚轮切页和拖动排序，可在 `HSV / VHSV / HLS / RGB / LCH (OKLCh)` 色轮间切换。主取色区可在色轮与 LAB 视图之间切换。浮窗里的色轮不再内嵌 LAB，需要在浮窗的**模块库 → 取色**中单独添加 **LAB 视图**或 **OKLab 视图**；
  - **LAB 与 OKLab 同显**：主窗口中，两种视图默认共用取色区，可通过顶部标签切换。在**编辑工作区**中，将任一视图的抓手或**模块库 → 取色**中的对应卡片拖到**历史颜色**下缘或取色区边缘，即可独立停靠，与另一视图同时显示。将独立视图拖回顶部标签栏即可合并；
  - 内置五种调和配色骨架（互补、补色分割、类似色、三色、矩形），副锚点逆向联动 + 5px 数位板防抖 + sRGB 有效色域边界吸附；
  - **Float RGB 高精度色彩桥梁**：未截断浮点 RGB（精度约 `1.05e-9`），六大色空间收敛为单一不可变快照，彻底消除往返转换导致的色相漂移。
- **SAI 风格中间色混色 · 新旧颜色对比 · 跨空间 SV Lock**
  - **中间色混色面板**：最多 20 行，端点油漆桶注色 + 中央吸管采样，支持 `sRGB / OKLab / LAB / OKLCh` 插值及平滑 / `2–32` 阶梯分段双模式；
  - **新旧颜色对比与一键还原**：色轮模式自动滑出 30% 无接缝月牙对比区，无环模式支持矩形斜切对比，悬停点击一键精准还原调整前原色；
  - **SV Lock 跨色空间明度/饱和度锁定**：在 `OKLCh / CIE LCh / HSV / VHSV / HSL` 空间锁住视觉明度与饱和度，扫动色相不破坏素描关系；
  - **内嵌实时色值读数 & 画下一笔后记录历史**：色盘底部直接显示并循环切换 `RGB / HSV / HLS / LAB / OKLab / OKLCh / HEX`（右键无焦点复制）；历史色板支持 **SAI2 风格「画下一笔后记录」**，试色不污染历史网格。
- **模块化自由面板、半透明悬浮与按软件独立外观**
  - **独立浮窗**：在主窗口选择 **编辑工作区 → 模块库 → ＋ 新建浮窗**，空浮窗和它的编辑器会一起打开。点击可用模块，或将它拖入浮窗；拖到窗口外松手只会取消，不会新建浮窗。灰色带锁表示其他窗口正在使用该模块，或为方便撤销而暂时保留它。要移到别处，先在原窗口移除并点**完成**，再到目标窗口添加；
  - **按窗口编辑**：点击浮窗左上角的重叠窗口图标，重新编辑该窗口的**模块库、翻面组、布局、预设**。所有浮窗共用一套独立于主窗口的预设库，应用时只改变当前浮窗；
  - **色轮元素**：在**编辑工作区 → 模块库**中点击目标色轮卡片的调整图标，在预览中开关双色槽、上一色对比、SV 锁定按钮和颜色数值。每个色轮独立保存这些设置，移到其他窗口后仍然保留；
  - **停靠与分组**：在左侧主窗口拖动抓手改位置，模块仍在原组的原面。在右侧**翻面组**板上把模块拖到另一组，会将它从原组移出，不会复制。板内行号表示各面的排列顺序，不代表停靠位置；
  - **翻面组**：把三个色轮放在正面、三组滑块放在背面，只需一个按钮就能整组切换。可建多组，互不影响。主窗口和浮窗都在左上角的工作区图标旁显示 **⇄** 按钮。正反面都有模块的组默认各有一个，可在**翻面组**中逐组设置是否**显示按钮**。空间不足时，组名缩为编号，放不下的按钮收进 **•••** 菜单；
  - **翻面快捷键**：在**设置 → 快捷键 → 指定组翻面**中为每组单独设键，或用**翻转当前组**切换鼠标所在的组；
  - **0%~100% 画布半透明悬浮**：仅底板与外框变透，色盘与滑条始终 100% 实色纯净；支持 **CSP 式笔尖临时弹出/弹回** 与 **绘画软件展开菜单自动避让**；
  - **按绘画软件独立外观 & 定格全屏取色点**：可为 CSP / Photoshop / SAI2 / 优动漫 / PhotoCraft 分别配置专属主题配色、滑块/边框风格与屏幕取色点，切换软件自动换肤；取色主题支持多屏原生 DPI 定格放大镜逐像素微调并一键重同步。
- **多区域硬件 OKLCh 灰度滤镜**
  - **DComp（默认推荐）**：基于 Rust `dcomp_filter.dll` 零分配 DirectComposition 硬件加速，延迟 `<1ms`，支持 **OKLCh 感知等明度** 与 BT.709 Luma，支持指定单屏或**最多 64 个自定义局部灰度区域**，鼠标与数位板完全穿透，黑白状态下直接作画；
  - **Mag（兼容后端）**：Windows 系统放大镜颜色矩阵灰度，全屏生效，兼容性最高；DComp 因 HDR 或驱动受限时明确提示并可切换至 Mag。
- **五大绘画软件毫秒级双向同步**
  - **自动识别（Auto，推荐）**：前台切换软件时毫秒级自动切换同步通道；
  - **CLIP STUDIO PAINT（Companion 手机模式，推荐）**：官方 TCP 协议（`5.5–7.5ms`），自动避让扫码、断线无焦点重连、空闲心跳复位，支持前景 / 背景 / 原生透明色橡皮，兼容 v1.x–v5.x 全版本；
  - **Adobe Photoshop（统一用户级 CEP 桥）**：免管理员安装与自动 `PlayerDebugMode`，走原生 **ActionManager `photoshopPicker` 通道（25ms）** 彻底保护 WinTab 首笔压感，支持多实例 PID 路由与一键移除；
  - **PhotoCraft（ArtCraft 套件）**：官方本机回环控制协议（`photocraft-control-v1` + `HMAC-SHA256`），免插件免提权，支持浮点前景/背景双槽原子同步、零撤销污染、一键启用/安全重启与自动主题联动；
  - **PaintTool SAI 2 / 优动漫 PAINT (UDM)**：零插件内存同步；SAI2 自动识别 `HSV / VHSV / HSL` 面板并全量刷新色轮渐变；UDM 4.0 Pro/EX 支持主副双色槽、活动槽位与透明色板双向同步。
- **抗休眠全局热键、三形态更新与工程稳健性**
  - 自研抗休眠 Win32 低级钩子传输层，休眠/锁屏/UAC 后自动恢复；支持鼠标侧键与数位笔按键，默认排除任务栏/托盘防遮挡菜单；
  - 设置中心（46+ 中英双语悬停提示）、HKCU 免 UAC 开机自启、三形态（`installer` / `onedir` / `onefile`）SHA-256 校验自动更新、原子配置保护与一键「复制诊断信息」。

## 界面预览

| 色彩引擎与 LAB 调和 | 混色 · 月牙对比 · SV Lock |
| :---: | :---: |
| ![色彩引擎与 LAB 色盘](docs/public/shots/color-engine.webp) | ![中间色混色与月牙对比](docs/public/shots/mixer-compare-svlock.webp) |
| **按软件独立外观 & 取色点** | **多区域硬件 OKLCh 灰度滤镜** |
| ![按绘画软件独立外观](docs/public/shots/per-app-appearance.webp) | ![多区域硬件灰度滤镜](docs/public/shots/grayscale-regions.webp) |
| **独立浮窗与专用编辑器** | **翻面组的正面与背面** |
| ![同一浮窗内的两个色轮与双列模块库](docs/public/shots/workspace-float-wheels.png) | ![翻面组板中的模块顺序与整组切换效果](docs/public/shots/workspace-flips.png) |

## 从源码运行（给开发者）

需要安装 Python 3.10+：

```bash
git clone https://github.com/yuebai777/colorink.git
cd colorink
pip install -r requirements.txt
python main.py
```

或双击 `run.bat`（以 `pythonw` 无控制台窗口启动）。

## 快捷键（可在设置中修改）

| 功能 | 默认热键 |
|------|------|
| 全屏像素放大镜取色 | `Ctrl + Alt + Q` |
| 移到鼠标位置 | `Ctrl + Alt + J` |
| 显示 / 隐藏窗口 | `Ctrl + Alt + Y` |
| 显示 / 隐藏标题栏 | `Ctrl + Alt + K` |
| 全屏 / 单屏灰度滤镜 | `Ctrl + Alt + D` |
| 多区域局部灰度滤镜 | `Ctrl + Alt + G` |
| 切换标签页（悬停色轮或滑条区） | `Space`（可改绑鼠标侧键 / 中键） |
| 翻转当前组（指针处） | 默认未绑定，在 **设置 → 快捷键** 中指定 |
| 取色区翻面（全局快捷键，仅切换主取色区） | `Ctrl + Alt + L` |
| 强制打开设置（硬编码兜底） | `Ctrl + Alt + Shift + ,` |

> **提示**：
> - 在 **设置 → 快捷键 → 窗口控制** 中勾选「重新显示时移到鼠标位置」，即可用「显示 / 隐藏窗口」单键完成隐藏与在鼠标处呼出；窗口位置锁定时会在原位显示。若窗口已显示时想直接移到光标处，可使用「移到鼠标位置」快捷键。
> - 所有快捷键均可绑定鼠标侧键 / 中键或数位板笔按键，且默认排除任务栏与托盘区避免遮挡系统右键菜单；点击右侧 **清除** 或录制时按 `Delete` / `Backspace` 即可彻底解绑归还给绘画软件。
> - 主窗口与每个独立浮窗均可在 **设置 → 快捷键** 中绑定「笔尖临时弹出」热键，呼出调色后点击外部画布即自动收回。

## 打包（独立发布产物）

```bash
pip install pyinstaller
python build_pyqt.py
```

打包输出位于 `dist/` 目录：

- `dist/Installer/Colorink-Setup.exe`：Windows 安装程序（需已安装 Inno Setup 6，可用 `winget install JRSoftware.InnoSetup` 安装）
- `dist/Onedir/Colorink/`：目录绿色版（发布时打包为 `Colorink-Onedir.zip`）
- `dist/Onefile/Colorink.exe`：单文件绿色版

打包前会自动校验 `APP_VERSION`、Windows 文件版本与 `release_notes.md` 三者一致。CSP Companion 自动扫码依赖 `pyzbar`、`Pillow`、`mss`（发布包已内置，扫码不可用时亦可手动粘贴连接 URL）。

## 开发与测试

- 灰度 DComp 引擎源码位于 `native_dcomp/`（Rust），系统级回退引擎位于 `mag_overlay/`（C++）
- 自动化测试入口：`python -m pytest`（覆盖发布契约、窗口布局不变量、高精度色彩模型、按软件外观解析、边界吸附与面板拖拽回归等）
- 文档站源码位于 `docs/`（VitePress），本地预览：`npm run docs:dev`

## 支持作者

如果 Colorink 帮到了你，欢迎支持作者持续维护！可扫码请我喝杯咖啡 ☕，或前往 **爱发电** 赞助：

> 🏆 **[爱发电 · Colorink](https://afdian.com/a/touyimoyuebai)** —— https://afdian.com/a/touyimoyuebai

<img src="docs/public/buy-me-a-coffee.jpg" width="240" alt="请我喝杯咖啡" />

## License

[GPL-3.0](LICENSE) —— 使用、修改或分发本项目代码时，你的衍生作品也必须以 GPL-3.0 开源（copyleft）。

## 免责声明 / Disclaimer

- 本项目（Colorink）是一个独立的开源辅助工具，遵循 GNU General Public License v3.0 (GPL-3.0) 协议开源。
- 本项目及文档中提及的 Adobe Photoshop®、CLIP STUDIO PAINT®、PaintTool SAI®、PhotoCraft、Procreate® 等软件名称与商标，其著作权、商标权及其他知识产权均归各自的权利人所有。
- 本项目仅为提升绘画与设计工作流效率而通过公开系统 API 或兼容协议实现画笔颜色同步与辅助取色，与 Adobe、CELSYS、SYSTEMAX 等商业公司不存在任何从属、投资、合作、赞助或官方背书关系。
