# PhotoCraft 同步指南

针对原生 Rust 开源图像编辑器 **PhotoCraft**（ArtCraft 套件），Colorink 直接接入其官方本机回环控制协议（`photocraft-control-v1`），无需安装插件、无需内存扫描、无需管理员权限，即可实现浮点级双向双槽同步与明暗主题联动。

![PhotoCraft 本机安全控制协议与一键启用同步桥](/shots/sync-photocraft.webp)

---

## 1. 核心特性

**用当前画笔擦除**　在允许透明像素的图层上选中画笔，点击 Colorink 的棋盘格即可切到「清除」。再点棋盘格、点击任一色块或选色即可恢复绘画。此功能通过本机控制通道调用 PhotoCraft 的默认画笔快捷键（清除为 `Alt+Shift+R`），并回读工具状态。已在 0.24.6 验证。旧版或自定义快捷键可能影响切换。

- **官方安全协议，免提权**：仅连接 `127.0.0.1` 本机回环端口，使用 `HMAC-SHA256` 挑战-响应握手验证（令牌从不明文传输）；
- **前景 / 背景双色槽活动映射（点哪颗直接用哪颗画画）**：
  - Colorink 调色或全局取色后通过 `tools.setColors` 瞬时写入（支持高精度浮点 RGB，切换软件时前景/背景一次原子写入）；
  - 在 Colorink 点击背景色块时，会自动把该色槽切到 PhotoCraft 的**活动前景色**（画笔立刻用背景色绘画，右侧颜色面板也自动保持在当前活动色槽），原前景色暂存到 PhotoCraft 背景色；切回前景色块时再原子切回，Colorink 自身两颗色块位置始终稳定不跳动；
  - 在 PhotoCraft 中吸管取色、改色板或按 `X` 互换前景/背景色，Colorink 自动同步更新颜色或移动活动色槽高亮框（与 CSP / 优动漫一致），并录入历史色板；
- **零撤销历史污染，无画布也可用**：设置颜色不会在 PhotoCraft 中产生多余的 Undo 历史记录，未打开文档时同样可实时同步；
- **数位板落笔与流畅度优化**：
  - 检测到正在画布落笔时自动暂停状态轮询，并根据文档复杂度自适应调节回读频率；
  - 集成数位板焦点保护（兼容 Windows Ink 与 WinTab），取色后第一笔不丢压感；
- **外观与交互细节全覆盖**：支持自动识别前台切换（Auto 模式）、仅在绘画软件前台显示、画笔预设选择器/右键菜单打开时自动隐藏，并支持**自动匹配 PhotoCraft 明暗主题**或为其配置独立软件外观覆盖。

---

## 2. 快速启用（一键搞定）

### 独立安装 / 便携版 PhotoCraft（默认模式）

1. 打开 Colorink，进入 **设置 → 同步**；
2. 同步目标选择 **自动识别**（推荐）或 **PhotoCraft**；
3. 若提示尚未启用本地控制通道，点击 **【启用同步桥】**（Colorink 会自动安全修改 PhotoCraft 的 `config.toml`，将 `[integrations]` 下的 `connectAgents` 设为 `true`，保留原有全部设置）；
4. 如 PhotoCraft 正在运行，点击 **【重启 PhotoCraft】**（Colorink 会先发送正常关闭请求，如有未保存文档 PhotoCraft 会弹出保存提示，不会强杀丢失作品）。重启后标题栏即显示 **`Colorink (PhotoCraft ✓)`**！

> [!TIP] 便携版自动识别
> 便携版（`photocraft.exe` 同目录含 `portable.txt` 或 `PhotoCraft.portable`）会自动识别 `PhotoCraftData` 配置目录，无需任何手动路径配置。

### 已启用 ArtCraft Launcher（AI-MCP 开关）

如果本机在 `%LOCALAPPDATA%\ArtCraft\flags.toml` 中开启了 `AI-MCP = true`，PhotoCraft 会以 ArtCraft Launcher 的总开关为准：

1. 打开 **ArtCraft Launcher → Settings → AI agents**；
2. 开启 **Let AI agents use Craft apps**；
3. 无需重启 PhotoCraft，约 2 秒内 Colorink 即可自动连上。

---

## 3. 关闭同步桥

如需停止 PhotoCraft 的本地控制通道：

1. 进入 Colorink **设置 → 同步 → PhotoCraft**；
2. 点击 **【关闭同步桥】**，Colorink 会将 `config.toml` 中的 `connectAgents` 恢复为 `false`；
3. 重启 PhotoCraft 后控制服务即完全停止。
