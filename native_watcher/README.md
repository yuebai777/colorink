# ColorinkWatcher

在 Windows 上使用 Rust MSVC 工具链和 Windows SDK 编译。版本资源跟随仓库根目录的 `file_version_info.txt`。从本目录执行以下命令。

```powershell
cargo test --locked
cargo clippy --locked --all-targets -- -D warnings
cargo rustc --release --locked -- -C target-feature=+crt-static
```

构建产物为 `target/release/ColorinkWatcher.exe`。发布时静态链接运行库，避免助手占用单文件版临时目录里的 `VCRUNTIME140.dll`，导致主程序退出时无法清理目录。不要将构建目录注册成启动项。助手仅识别相对于 `Colorink.exe` 的两个固定位置。

- 安装版和目录版使用 `_internal/watcher/ColorinkWatcher.exe`。
- 单文件版使用 `Colorink.watcher/ColorinkWatcher.exe`。主程序改名后需先改回 `Colorink.exe`。

## 启动与交接

- 无参数时读取 `%APPDATA%\Colorink\hotkey-config.json` 的三个字段，要求 `schemaVersion` 为 10，`openAtLogin` 为 false，`drawingStartupPaths` 为非空的本机绝对路径数组。没有可用文件时退出。助手不修改配置、注册表或用户选择的程序。共享路径与错误配置样例见 `path_cases.json`。
- 会话互斥量为 `Local\ColorinkWatcher_v1`。等待时立即检查一次，随后约每两秒按文件名筛选。只核对候选进程的会话、用户 SID 和完整路径。命中时重读设置，确认进程仍存活，最多一次运行同目录树下的 `Colorink.exe --from-drawing-app`。新进程环境带 `PYINSTALLER_RESET_ENVIRONMENT=1`。
- 主程序取得锁并完成校验后，置位手动复位事件 `Local\ColorinkMainReady_v1` 并持有至退出。手动启动也要发此信号。助手启动主程序后，等待该事件或子进程退出，最长约 120 秒。失败后静默结束，不自动重试。
- 交接时主程序先创建未置位的 `Local\ColorinkWatcherReady_<PID>`，启动助手并传 `--after-exit <PID>`。助手核对原进程所属账户、会话和路径，按 PID 和创建时间记录同会话同名进程。若有实例无法查询，拒绝确认，主程序保留。确认后忽略旧的主程序就绪事件，等待原进程退出，最长 60 秒。随后跳过交接时已在运行的实例。
- 助手监听 `Local\ColorinkWatcherStop_v1` 和 `Local\ColorinkWatcherStop_v1_<PID>`。后者使用助手自己的十进制 PID。更新或卸载先核对进程完整路径，再置位该副本专用事件。所有信号只传状态。

## 隔离验证

原生测试只使用测试进程、一次性配置和独立命名事件。仓库根目录的 `python tools/release/check_drawing_startup.py` 使用临时目录和替身程序，涉及正式会话事件，仅在没有真实助手或主程序的隔离会话内单独执行。加 `--measure` 可采样等待开销和触发延迟。加 `--existing-sai` 可只读检查已打开的 SAI2 能否触发替身主程序。替身测试不能证明真实绘画输入和应用焦点行为。
