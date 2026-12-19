# Adobe Photoshop (PS) 同步指南

针对 Adobe Photoshop，Colorink 打造了**免管理员提权的统一 CEP 扩展桥接方案**，全面走内置 **ActionManager `photoshopPicker` 通道**，在 **25ms** 级低延迟双向同步的同时彻底保护 WinTab 数位板压感与笔刷动态，支持从 CC 2015 到 Photoshop 2026+ 的全部版本。

![Photoshop 用户级统一 CEP 扩展桥与多实例 PID 路由](/shots/sync-photoshop.webp)

---

## 1. 核心技术特性

**用当前画笔擦除**　更新 CEP 扩展并重启 Photoshop 后，选中画笔工具，在允许透明像素的普通图层上点击 Colorink 的棋盘格。顶部的画笔模式会变为「清除」。再点棋盘格、点击前景或背景色块，或选取新颜色，就能恢复先前的画笔模式，例如「正片叠底」。切换模式的指令已在 Photoshop CC 2019 和 2020 验证。

新版 Colorink 启动时会自动升级已安装的旧版同步扩展。如果 Photoshop 已经加载了旧版扩展，首次点击棋盘格时会提示你重启 Photoshop。你可以继续取色，等保存作品后再完全退出并重新打开 Photoshop。只关闭画布不会重新加载扩展。你也可以在「设置 → 同步」查看扩展状态。

- **ActionManager 内置取色通道，彻底保护 WinTab 压感**：通过 Photoshop 原生 `setd`（`FrgC` / `BckC`，声明来源为 `photoshopPicker`）与 `Exch` 事件写色，被 Photoshop 视为内置拾色器操作，根治传统脚本赋值导致的**切色后第一笔丢压感或笔刷动态异常**；
- **当前用户目录安装，免管理员 UAC**：扩展全自动部署至当前用户目录（`%APPDATA%\Adobe\CEP\extensions`），同时自动写入 `PlayerDebugMode=1`（覆盖 CSXS.9 ~ CSXS.16），无需手动改注册表、无需管理员权限；
- **全版本全类型通吃 + 多实例 PID 路由**：支持正版订阅版、绿色便携版与精简版；电脑同时运行多个 Photoshop 版本时，可自动跟随当前前台窗口或按进程 PID 指定目标；
- **25ms 高速轮询，不卡外设**：关闭后台定时器降频（`--disable-background-timer-throttling`），与 **TourBox** 旋钮控制器、**Coolorus** 色盘等第三方扩展并行不冲突；
- **前景 / 背景色虚拟激活槽双向同步（与 SAI2 / PhotoCraft / CSP 体验统一）**：点击 Colorink 的背景色块会立即把该色换入 PS 画笔前景色作画、原前景色自动泊入 PS 背景色；在 PS 中按 `X` 互换前/背景色时，Colorink 仅切换激活槽高亮框，**绝不互换 Colorink 两个色块的位置**，也不破坏对比月牙或污染历史记录。

---

## 2. 部署与连接步骤（一键自动搞定）

### 第一步：一键部署 CEP 扩展
1. 打开 Colorink，进入 **设置 → 同步**；
2. 同步目标选择 **Photoshop**（安装完毕后推荐切回 **自动识别**）；
3. 点击界面中的 **【安装 Photoshop CEP 扩展】** 按钮；
4. 提示安装成功后，点击 **【重启 Photoshop】**（或手动重启一次 Photoshop）。

### 第二步：开启同步
1. 启动 Photoshop 并**新建或打开一张画布**；
2. 回到 Colorink，设置页顶部状态将变为绿色的 **「Photoshop 已连接」**；
3. 此时无论用 `Ctrl + Shift + 1` 像素放大镜取色，还是拖动色轮/滑条/混色面板，Photoshop 前景色都会实时联动！

---

## 3. 一键卸载与清理

如果以后不再需要使用 Photoshop 同步：
1. 打开 Colorink **设置 → 同步 → Photoshop**；
2. 点击 **【移除扩展】** 按钮；
3. Colorink 会完整清理用户目录下的 CEP 扩展文件，不留残留。

---

## 4. 常见排错与注意事项

### 1. 安装扩展重启后依然显示「未连接」？
- **必须先打开画布（关键）**：Photoshop 在没有任何文档的欢迎界面下不响应外部颜色写入，请务必先**新建或打开一张画布**再测试；
- **扩展加载权限**：在 Photoshop 菜单栏检查 **编辑 → 首选项 → 增效工具（插件）**，确保允许载入扩展面板；
- 如仍异常，点击同步页右上角 **「复制诊断信息」** 即可查看详细的 CEP 握手与端口日志。

### 2. 权限一致性
如果你习惯用「以管理员身份运行」启动 Photoshop，请确保 Colorink 同样以管理员身份运行（更推荐两者均以普通用户权限运行），否则 Windows UIPI 安全隔离会拦截本地进程通信。
