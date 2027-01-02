"""Tiny source-as-key translation layer for Colorink.

The Chinese UI string is itself the translation key; ``tr()`` returns the
English equivalent when the active language is English, and otherwise returns
the source text unchanged. This means untranslated strings never blank out —
they simply fall back to Chinese — and there is only one catalog to maintain
(the ``_EN`` dict).

Avoids Qt's QTranslator (which needs compiled .qm files) in favor of a plain
dict, but keeps the same live-switch pattern: call :func:`set_language` and the
registered listeners re-apply their text.
"""

import locale
import os
import sys

LANG_ZH = "zh"
LANG_EN = "en"
DEFAULT_LANGUAGE = LANG_ZH

_current_language: str | None = None
_listeners: list = []

# English catalog: Chinese source text → English translation.
_EN: dict[str, str] = {
    # Photoshop pen settings advisory
    "Photoshop 压感设置建议…": (
        "Photoshop pen pressure tips…"
    ),
    "{product} 压感设置可能不匹配": (
        "Possible pen settings mismatch in {product}"
    ),
    "请核对 {product} 的压感设置": "Check pen settings for {product}",
    "PS 已配置为 WinTab。未能确认数位板驱动的 Windows Ink 设置，请在驱动中核对。": (
        "Photoshop is set to WinTab. Colorink couldn't verify the Windows Ink setting. Check it in your tablet driver."
    ),
    "PS 已配置为 WinTab，数位板驱动配置中开启了 Windows Ink。": (
        "Photoshop is set to WinTab and your tablet driver's settings show Windows Ink is on."
    ),
    "PS 已配置为 Windows Ink，数位板驱动配置中关闭了 Windows Ink。": (
        "Photoshop is set to Windows Ink and your tablet driver's settings show Windows Ink is off."
    ),
    "压感正常可忽略。右键 Colorink 托盘图标查看「Photoshop 压感设置建议」。": (
        "If pressure works, ignore this. Right-click the Colorink tray icon for Photoshop pen pressure tips."
    ),
    "压感正常无需修改。若首笔无压感或无法落笔，请先保存作品，优先检查 PS 专属的驱动设置。": (
        "If pressure works, no changes are needed. If the first stroke is missing or has no pressure, save your work and check your driver's Photoshop profile first."
    ),
    "在数位板驱动中为 {product} 开启 Windows Ink，再重启 PS 测试。": (
        "Enable Windows Ink for {product} in the tablet driver, then restart Photoshop and test."
    ),
    "保留 WinTab 时，在数位板驱动中为 {product} 关闭 Windows Ink，再重启 PS 测试。": (
        "To keep WinTab, turn off Windows Ink for {product} in the tablet driver, then restart Photoshop and test."
    ),
    "若改用 Windows Ink，请在驱动中开启该选项。退出 PS，备份该版本的 PSUserConfig.txt，仅移除 UseSystemStylus 0 这一行，再重启 PS 测试。": (
        "To use Windows Ink, enable it in the tablet driver. Quit Photoshop, back up this version's PSUserConfig.txt, remove only the UseSystemStylus 0 line, then restart Photoshop and test."
    ),
    "Colorink 未修改任何设置。若无改善，请恢复原设置。": (
        "Colorink has not changed your settings. Restore them if the issue persists."
    ),
    # First-run guide
    "新手引导": "Getting started",
    "重新打开新手引导": "Reopen getting started",
    "跳过引导": "Skip setup",
    "上一步": "Back",
    "下一步": "Next",
    "保存并开始": "Save and start",
    "保存更改": "Save changes",
    "使用习惯": "Preferences",
    "常用快捷键": "Shortcuts",
    "认识工作区": "Finding your way",
    "欢迎使用 Colorink": "Welcome to Colorink",
    "选择画画时的面板行为。移到选项上可查看演示。": (
        "Choose how the panel behaves. Hover over an option to see a demo."
    ),
    "切到浏览器等其他软件时隐藏面板": "Hide the panel when you switch to another app",
    "调色后，快捷键仍由绘画软件响应": "Shortcuts still go to your drawing app",
    "自动避让绘画软件菜单": "Hide the panel for menus",
    "打开菜单时隐藏，关闭后恢复": "Hide while a menu is open and return when it closes",
    "隐藏后再呼出，面板出现在鼠标或笔尖附近": "Restore the hidden panel near the cursor or pen tip",
    "登录 Windows 或退出 Colorink 后，助手会在后台等待。下次打开所选软件时，Colorink 会一起启动。": (
        "A helper waits after you sign in or quit Colorink. Colorink starts the next time you open a selected app."
    ),
    "切回支持的绘画软件时，面板会自动出现。暂时找不到面板时，可从系统托盘打开设置。": (
        "The panel returns when you switch back to a supported drawing app. You can always open Settings from the system tray."
    ),
    "例如，在 Colorink 中调色后，按 B 仍能切换到 Photoshop 的画笔工具。": (
        "For example, after adjusting a color in Colorink, press B to switch to the Brush tool in Photoshop."
    ),
    "展开绘画软件的下拉菜单或右键菜单时，面板会暂时隐藏，方便你选择菜单项。": (
        "The panel steps aside so you can see the items in a dropdown or right-click menu."
    ),
    "用快捷键隐藏面板，再次呼出时它会移到笔尖附近。继续移动笔尖，面板会留在原地。": (
        "Hide the panel with its shortcut, then bring it back at the pen tip. It stays there as you move the pen."
    ),
    "移到任意一行查看演示。点击按键框可录制键盘、鼠标侧键或数位笔按键，按 Esc 取消。": (
        "Hover over a row to preview it. Click a shortcut to record a key, mouse side button or pen button. Press Esc to cancel."
    ),
    "移到鼠标或笔尖位置": "Move to cursor or pen tip",
    "显示 / 隐藏面板": "Show / hide panel",
    "全屏黑白滤镜": "Full-screen grayscale",
    "在「设置 → 灰度滤镜」中框选一个或多个区域。开启区域灰度后，框内变成黑白，框外保留彩色。": (
        "Select one or more areas in Settings → Grayscale filter. Turn on region grayscale to see "
        "only those areas in black and white. Everything else stays in color."
    ),
    "笔尖临时弹出面板": "Pop up panel at pen tip",
    "请按键…": "Press a key…",
    "按下快捷键，移动放大镜查看细节，点击屏幕上的颜色即可取样。": (
        "Press the shortcut, move the magnifier to inspect the pixels, then click to sample a color."
    ),
    "面板显示时也能直接移到笔尖附近，同时开启「重新显示时移到鼠标位置」。": (
        "Move the panel to the pen tip even when visible. This also turns on “Move to cursor when showing”."
    ),
    "按一次收起面板，给画布腾出空间。再按一次，面板重新出现。": (
        "Press once to clear space on the canvas. Press again to bring the panel back."
    ),
    "按一次用黑白画面检查明暗关系，再按一次恢复彩色。画作本身的颜色不会改变。": (
        "Check light and shadow in grayscale. Press again to restore color. The artwork itself stays unchanged."
    ),
    "绑定后按一下，在笔尖旁临时调色。再按一次或点击面板外，面板就会回到原位或重新隐藏。": (
        "After binding, press once to adjust colors at the pen tip. Press again or click outside to return or hide the panel."
    ),
    "记住这三个入口": "Three places to know",
    "随时可以调整布局和偏好设置。": "You can change your layout and preferences at any time.",
    "主窗口左上角，紧挨着菜单的双框图标": "The overlapping squares next to the top-left menu",
    "点击主窗口左上角的菜单按钮": "Click the menu at the top left of the panel",
    "系统托盘": "System tray",
    "在 Windows 任务栏右侧找到 Colorink 图标": "Find Colorink on the right of the Windows taskbar",
    "点击双框图标进入「编辑工作区」，可以添加模块、创建浮窗或拖动模块调整布局。": (
        "Click the overlapping squares to edit your workspace. Add modules, create floating windows or drag modules into place."
    ),
    "点击左上角的菜单按钮打开设置。在「系统」中可以重新打开新手引导。": (
        "Open Settings from the top-left menu. Go to System to run this guide again."
    ),
    "右键点击托盘图标，可以显示面板、编辑工作区或打开设置。图标也可能收在向上的小箭头里。": (
        "Right-click the tray icon to show the panel, edit the workspace or open Settings. Look under the up arrow if the icon is hidden."
    ),
    "已裁切、缩放和调色。改编照片沿用原授权。": (
        "Cropped, resized and color adjusted. Adapted photo under the same license."
    ),
    "未能完整还原启动设置。请在「设置 → 系统」检查启动项。": (
        "Startup settings could not be fully restored. Check Settings → System."
    ),
    "完成后可在「设置 → 系统」重新打开引导。": "Reopen this guide in Settings → System.",
    "未保存的更改将被放弃。": "Unsaved changes will be discarded.",
    # ── Navigation / sections ──
    "快捷键": "Hotkeys",
    "界面": "Interface",
    "窗口": "Window",
    "取色器": "Picker",
    "色环": "Color wheel",
    "LAB": "LAB",
    "滑块": "Sliders",
    "滤镜": "Filter",
    "同步": "Sync",
    "软件": "Software",
    "系统": "System",
    "关于": "About",
    # ── Cards ──
    "全局热键": "Global hotkeys",
    "外观": "Appearance",
    "灰度滤镜": "Grayscale filter",
    "全局屏幕取色": "Global screen eyedropper",
    "吸管放大镜倍率": "Eyedropper magnifier zoom",
    "按下「全局取色」快捷键取色时，鼠标跟随放大镜的默认缩放倍率（取色时也可滚轮调节 2× ~ 20×）": "Default zoom factor of the cursor-following magnifier when picking colors via the global hotkey (also adjustable from 2× to 20× with the mouse wheel)",
    "快捷开关": "Quick toggle",
    "开关全屏灰度": "Toggle fullscreen",
    "开关区域灰度": "Toggle region",
    "立即开启或关闭全屏灰度滤镜": "Toggle the fullscreen grayscale filter immediately",
    "立即开启或关闭窗口化区域灰度滤镜": "Toggle the windowed region grayscale filter immediately",
    "全屏灰度滤镜作用于整个屏幕；区域灰度滤镜以无边框穿透窗口呈现，仅对上方设定的窗口区域生效。": "Fullscreen grayscale covers the whole display; region grayscale uses a frameless click-through window over the configured region above.",
    "行为": "Behavior",
    "窗口行为": "Window behavior",
    "语言": "Language",
    "界面语言": "Interface language",
    "滑块显示与顺序": "Slider visibility & order",
    "颜色历史": "Color history",
    "色环与 LAB": "Wheel & LAB",
    "高级": "Advanced",
    "同步与版本": "Sync & version",
    "复制诊断信息": "Copy diagnostics",
    "把版本、同步状态与最近日志复制到剪贴板，"
    "用于排查同步 / 崩溃问题": "Copy version, sync state and recent logs to "
    "the clipboard for troubleshooting sync / crash issues",
    "已复制 ✓": "Copied ✓",
    "配置管理": "Config management",
    # ── Title-bar / tray ──
    "跟随鼠标": "Follow mouse",
    "无焦点选色模式": "No-focus pick mode",
    "编辑工作区": "Edit workspace",
    "编辑工作区：添加模块、拖动布局或切换预设": "Edit workspace: add modules, arrange panels or switch presets",
    "打开设置": "Open settings",
    "显示/隐藏": "Show / hide",
    "显示标题栏": "Show title bar",
    "显示窗口边框": "Show window border",
    "退出": "Quit",
    "完全退出（暂停联动）": "Quit and pause automatic startup",
    "设置": "Settings",
    # ── Hotkeys ──
    "鼠标左键": "Left click",
    "鼠标右键": "Right click",
    "鼠标中键": "Middle click",
    "鼠标侧键1": "Mouse 4",
    "鼠标侧键2": "Mouse 5",
    "窗口控制": "Window controls",
    "窗口位置已锁定，只能在原位显示。可在「窗口」中解除锁定。": "Position locked. The window stays in place until unlocked under Window.",
    "显示 / 隐藏窗口": "Show / hide window",
    "移到鼠标位置": "Move to cursor",
    "不隐藏窗口，直接移到光标处": "Move straight to cursor without hiding",
    "重新显示时移到鼠标位置": "Move to cursor when showing",
    "按 {key} 隐藏，再按一次在鼠标处显示。": "Press {key} to hide, then again to show at the cursor.",
    "重新显示窗口时会自动移到鼠标位置。": "The window moves to the cursor whenever it is shown again.",
    "未勾选时原位显隐；勾选后按 {key} 在鼠标处显隐。": "Restores in place. Check to show at the cursor with {key}.",
    "未勾选时原位显隐；勾选后重新显示时移到鼠标处。": "Restores in place. Check to move to the cursor when shown.",
    "指定组翻面": "Flip a specific group",
    "无需悬停，只翻转对应的组。": "Flip only this group, without hovering.",
    "在「编辑工作区 → 翻面组」中添加模块后，即可为每组单独设键。": "Add modules in Edit workspace → Faces to assign a shortcut to each group.",
    "浮窗 {number}": "Float {number}",
    "翻面与标签页": "Faces and tabs",
    "翻转当前组": "Flip group",
    "切换标签页": "Cycle tabs",
    "主取色区翻面": "Flip main picker",
    "切换色轮标签": "Cycle wheel tabs",
    "切换滑条标签": "Cycle slider tabs",
    "全局": "Global",
    "指针处": "Hover",
    "取色与灰度": "Picking and grayscale",
    "快捷键选项": "Shortcut options",
    "鼠标按键在任务栏、托盘和系统菜单上不触发快捷键。": "Ignore mouse shortcuts over the taskbar, tray and system menus.",
    "随时打开设置：Ctrl+Alt+Shift+,（不可更改）": "Always open Settings: Ctrl+Alt+Shift+, (fixed)",
    "清除": "Clear",
    "清除「{action}」快捷键": "Clear the shortcut for {action}",
    "快捷键冲突：{key} 已用于 {slots}。请清除或更换重复的按键。": "Shortcut conflict: {key} is assigned to {slots}. Clear or reassign the duplicate keys.",
    "按快捷键将面板移到笔尖，再按一次或点击外部即可返回。": "Show the panel at the pen tip. Press again or click outside to send it back.",
    "浮窗可跟随全局标签切换快捷键，也可单独设键。": "Floating windows can use the global tab shortcuts or their own.",
    "在模块库中新建浮窗后，可在这里设置它的弹出快捷键。": "Create a floating window in Modules to assign its pop-up shortcut here.",
    "显示或隐藏窗口；勾选下方「重新显示时移到鼠标位置」后，隐藏再按即可在鼠标处显示": "Show or hide the window. Check 'Move to cursor when showing' below to restore at the cursor.",
    "无论窗口当前是否已显示，按一次直接移到鼠标或笔尖位置（无需先隐藏），并开启「重新显示时移到鼠标位置」": "Move the window straight to the cursor or pen tip without hiding it first, and enable 'Move to cursor when showing'.",
    "勾选后，按「显示 / 隐藏窗口」或从托盘恢复窗口时，自动移到鼠标位置": "Automatically move the window to the cursor when restoring via Show / hide window or the system tray.",
    "翻转指针所在的整组模块。指向主窗口中未分组的取色区时，切换色轮和 LAB 视图。无需聚焦窗口。": "Flip the group under the pointer. Over an ungrouped picker in the main window, switch between the wheel and LAB. No focus required.",
    "无论指针在哪里，都只切换主窗口的色轮和 LAB 视图。": "Switch between the wheel and LAB in the main window only, wherever the pointer is.",
    "全局取色": "Pick color",
    "隐藏界面": "Hide window",
    "隐藏窗口": "Hide window",
    "随鼠标移动": "Follow mouse",
    "启用": "Enable",
    "黑白滤镜": "Grayscale filter",
    "标题栏显隐": "Toggle title bar",
    "标题栏显示/隐藏": "Toggle title bar",
    "排除任务栏与托盘区域": "Exclude taskbar and tray areas",
    "鼠标键热键在任务栏 / 托盘 / 系统菜单区域内不触发，避免原生右键菜单被覆盖":
        "Mouse-button hotkeys do not fire over the taskbar, tray icons, or system "
        "menus, so native right-click menus open normally",
    "兜底热键：Ctrl+Alt+Shift+, 随时打开设置（不可解绑）":
        "Fallback hotkey: Ctrl+Alt+Shift+, opens settings at any time (cannot be unbound)",
    "勾选后，绑定到鼠标按键的全局热键在任务栏、托盘图标及系统弹出菜单上"
    "不会触发，让系统原生右键菜单正常弹出；键盘热键不受影响":
        "When enabled, global hotkeys bound to mouse buttons do not fire over the "
        "taskbar, tray icons, or system popup menus, so native right-click menus "
        "open normally; keyboard hotkeys are unaffected",
    # ── Appearance ──
    "背景主题": "Background theme",
    "背景 自动（匹配CSP）": "Auto (match CSP)",
    "背景 取色": "Eyedropper",
    "背景 灰": "Gray",
    "背景 白": "White",
    "背景 黑": "Black",
    "主题颜色": "Theme color",
    "自动（匹配 CSP）": "Auto (match CSP)",
    "取色": "Eyedropper",
    "滑条样式": "Slider style",
    "滑块样式": "Slider style",
    "边框样式": "Border style",
    "跟随滑块样式": "Match slider style",
    "字体大小": "Font size",
    "界面缩放": "UI scale",
    "色盘渲染": "Color picker rendering",
    "自动选择（推荐）": "Automatic (recommended)",
    "GPU 硬件加速": "GPU acceleration",
    "CPU 兼容模式": "CPU compatibility mode",
    "自动模式会分别测试不同色盘的绘制速度。GPU 持续过慢或不可用时，会切换到 CPU。": "Automatic mode benchmarks each type of picker and switches to the CPU if the GPU stays slow or becomes unavailable.",
    "正在检测 GPU，暂用 CPU": "Checking GPU availability. Using CPU for now.",
    "GPU 不可用，已切换到 CPU": "GPU unavailable. Switched to CPU.",
    "当前使用 CPU": "Using CPU",
    "GPU 加速已启用": "GPU acceleration enabled",
    "已启用自动加速，按色盘类型、大小和负载选择 CPU 或 GPU": "Automatic acceleration is on. CPU or GPU use depends on picker type, size and load.",
    "部分色盘暂用 CPU，稍后自动恢复 GPU 检测": "Some pickers are temporarily using the CPU. The GPU will be checked again shortly.",
    "背景不透明度": "Background opacity",
    "框色": "Frame color",
    "底色": "Canvas color",
    "边框颜色": "Border color",
    "背景颜色": "Background color",
    "滤镜目标屏幕": "Target screen",
    "黑白模式": "Grayscale mode",
    "作用屏幕": "Target screen",
    "灰度模式": "Grayscale mode",
    "OKLCh (感知均匀)": "OKLCh (perceptual)",
    "Luma (BT.709 标准)": "Luma (BT.709)",
    "渲染后端 (高级)": "Render backend (advanced)",
    "渲染方式": "Render backend",
    "DComp 呈现方式": "DComp presentation",
    "标准分层 (GDI 兼容，默认)": "Layered GDI (compatible, default)",
    "显存直通 (DirectComposition SwapChain)": "DirectComposition SwapChain (GPU)",
    "标准分层 (GDI 兼容，默认)：兼容性最稳；\n显存直通 (DirectComposition SwapChain)：纯 GPU 合成呈现，当分层 GDI 在特定驱动或数位板下出现异常时可切换尝试。": (
        "Layered GDI (compatible, default): widest compatibility.\n"
        "DirectComposition SwapChain (GPU): pure GPU presentation; try this if layered GDI misbehaves with a driver or tablet."
    ),
    "系统 Luma (Mag)": "System Luma (Mag)",
    "任务栏图标": "Taskbar icon",
    "固定窗口大小": "Lock window size",
    "锁定窗口位置": "Lock window position",
    "开机自启动": "Start on login",
    "随绘画软件启动": "Start with drawing apps",
    "系统与环境": "System preferences",
    "在任务栏显示独立图标；关闭后仅保留系统托盘图标": "Show Colorink in the taskbar. Turn off for tray only.",
    "开机登录系统后自动在后台启动 Colorink": "Start Colorink in the background when you sign in.",
    "打开所选绘画软件时自动启动 Colorink": "Start Colorink when you open a selected drawing app.",
    "管理软件 ({n})": "Edit apps ({n})",
    "点主窗口的 × 或选择「退出」后，助手会继续等待。要暂停联动，请在托盘菜单中选择「完全退出（暂停联动）」。": (
        "The helper keeps waiting after you click × or choose Quit. To pause it, choose Quit and pause automatic startup in the tray menu."
    ),
    "自动启动仅适用于 Windows 打包版。": "Automatic startup requires a packaged Windows build.",
    "请将主程序改回 Colorink.exe 后再启用联动。": "Rename the app back to Colorink.exe to enable this option.",
    "Windows 启动路径过长。请将 Colorink 移到路径较短的文件夹。": "The Windows startup path is too long. Move Colorink to a shorter path.",
    "助手缺失或损坏。请重新安装完整的 Colorink。": "The helper is missing or damaged. Reinstall the full Colorink package.",
    "无法安装助手。请检查 Colorink 所在文件夹是否允许写入。": "Could not install the helper. Check write access to the Colorink folder.",
    "无法保存配置。请检查磁盘空间和写入权限。": "Could not save settings. Check free space and write access.",
    "无法更新 Windows 启动项，请检查系统启动设置后重试。": "Could not update Windows startup. Check startup settings and try again.",
    "无法停止助手，请重新登录 Windows 后重试。": "Could not stop the helper. Sign in to Windows again and retry.",
    "未能完整还原。当前显示已保存的设置，请点击恢复自启动并检查任务管理器。": (
        "Rollback failed. Saved settings are shown. Use Restore autostart and check Task Manager."
    ),
    "开启后将关闭随绘画软件启动，并清空已选软件。继续吗？": "This turns off Start with drawing apps and clears your selection. Continue?",
    "配置已导入。已保留本机的随绘画软件启动设置。": "Settings imported. Your local drawing app startup settings were kept.",
    "恢复默认设置将关闭随绘画软件启动，并清空已选软件。继续吗？": (
        "Resetting all settings turns off Start with drawing apps and clears your selection. Continue?"
    ),
    "自动 (Auto)": "Auto",
    "切换 Colorink 显示的语言": "Choose the language for Colorink.",
    "关于与更新": "About and updates",
    "启动自动检查更新": "Check for updates on startup",
    "启动软件时在后台检查 GitHub 最新版本": "Check GitHub for the latest release in the background.",
    "退出并等待绘画软件": "Quit and wait for drawing apps",
    "助手未能启动，Colorink 将继续运行。请检查「随绘画软件启动」设置，或在托盘菜单中选择「完全退出（暂停联动）」。": (
        "The helper could not start. Colorink will stay open. Check Start with drawing apps in Settings or choose Quit and pause automatic startup in the tray menu."
    ),
    "开机自启动和随绘画软件启动设置冲突，已保留开机自启动。": (
        "Both startup modes were selected. Colorink kept Start on login."
    ),
    "无法同步 Windows 启动设置，请在设置中检查自启动选项。": (
        "Could not update Windows startup settings. Check the startup options in Settings."
    ),
    "登录 Windows 或退出 Colorink 后，助手会在后台等待。下次打开任一所选软件时，Colorink 会自动启动。已在运行的软件不会触发重启。": (
        "A helper waits after you sign in or quit Colorink. The next time you open a selected app, Colorink starts automatically. "
        "Apps already running when you quit won't restart Colorink."
    ),
    "确认后将关闭「开机自启动」。": "Confirming will turn off Start on login.",
    "单文件版会在 Colorink 旁创建助手文件。": "The single-file edition adds a helper file next to Colorink.",
    "从正在运行的软件选择": "Choose from running apps",
    "刷新": "Refresh",
    "浏览并选择 .exe": "Browse for .exe",
    "自定义或改名的软件仅用于启动。前台显隐和颜色同步仍限于原本支持的软件。": (
        "Custom or renamed apps only trigger startup. Automatic visibility and color sync still require a supported app."
    ),
    "正在查找绘画软件…": "Looking for drawing apps…",
    "取消勾选即可移除软件。": "Uncheck an app to remove it.",
    "未找到正在运行的绘画软件。请打开软件后刷新，或浏览选择改名版等程序。": (
        "No running drawing apps found. Open an app and refresh, or browse for a renamed or unlisted program."
    ),
    "位置已变更，请重新选择": "Location changed. Select the app again.",
    "已选择 {n} 个软件": "Selected apps: {n}",
    "关闭联动": "Disable startup",
    "确认": "Confirm",
    "程序文件 (*.exe)": "Applications (*.exe)",
    "请选择本机的绘画程序 .exe 文件。不能选择快捷方式、Colorink 或助手。": (
        "Select a local drawing app .exe. Shortcuts, Colorink and its helper cannot be selected."
    ),
    "仅在画图软件前台时显示": "Show only in drawing app foreground",
    "仅在绘画软件前台时显示": "Show only when drawing app is in foreground",
    "下拉菜单展开时自动隐藏": "Auto-hide when dropdown menu opens",
    "绘画软件展开顶部菜单或右键下拉菜单时临时隐藏面板，关闭菜单后自动恢复":
        "Temporarily hide the panel while a drawing app menu or dropdown is open, and restore it when closed",
    "开启后，在 CSP 等绘画软件点开顶部下拉菜单、右键菜单或下拉列表时自动隐藏色环与浮窗，避免遮挡菜单项":
        "When enabled, automatically hides the color wheel and floating panels while a menu bar dropdown, context menu, or dropdown list is open in CSP or other drawing apps so menu items are not covered",
    "取色时保持绘画软件激活": "Keep the drawing app active while picking",
    "绘画软件不在前台时自动隐藏悬浮面板": "Auto-hide the floating panel when the drawing app is not in the foreground",
    "在 Colorink 中调整颜色后，键盘快捷键仍然作用于绘画软件。": "After you adjust a color in Colorink, keyboard shortcuts still go to your drawing app.",
    "选择灰度滤镜作用在哪个屏幕，默认作用于全部屏幕": "Choose which screen the grayscale filter applies to (default: all screens)",
    "自动匹配绘画软件主题": "Auto: match drawing app theme",
    "按绘画软件独立外观": "Per-app appearance",
    "为每个内置绘画软件单独覆盖主题颜色、滑块样式和边框样式；关闭时完全跟随全局设置": "Override the theme color, slider style and border style for each built-in drawing app; when off, everything follows the global settings",
    "配置对象": "Configure",
    "选择要单独配置的绘画软件；带 ● 的软件已有覆盖": "Choose the drawing app to configure; a ● marks apps that already have overrides",
    "全局默认": "Global default",
    "恢复跟随全局": "Reset to global",
    "清除该绘画软件的所有独立外观覆盖，恢复跟随全局设置": "Clear every appearance override for this drawing app and follow the global settings again",
    "跟随全局（{val}）": "Follow global ({val})",
    # ── Picker ──
    "取色放大倍率": "Picker zoom",
    "前背景色位置": "Preview position",
    "前景/背景色位置": "Foreground/background position",
    "左上角": "Top-left",
    "左下角": "Bottom-left",
    "色彩空间模块": "Color space module",
    "色环模块": "Wheel module",
    "显示模块切换按钮": "Show module switch button",
    "显示色环模块切换按钮": "Show wheel module switch",
    "在色环区域显示色环模块切换按钮": "Show the wheel module switch button on the wheel",
    "显示色环模块标签栏": "Show wheel module tab bar",
    "当前模块": "This module",
    "显示色轮 / LAB 切换键": "Show wheel / LAB switch",
    "浮窗与停靠面板": "Floating and docked panels",
    "随主取色器一起隐藏": "Hide with the main picker",
    "关闭主窗口的色轮或 LAB 时，同时隐藏对应的浮窗和停靠面板。重新开启后恢复原位。": (
        "Hide matching floating and docked panels when the main wheel or LAB view is off. "
        "They return to their previous positions when you turn it back on."
    ),
    "显示模块标签栏": "Show module tab bar",
    "在取色区顶部显示色环模块 / LAB 模式标签栏，可拖拽标签排序":
        "Show the wheel module / LAB mode tab bar above the picker; drag tabs to reorder",
    "标签栏显示的模块": "Modules shown as tabs",
    "显示 LAB 视图形状按钮": "Show LAB shape toggle",
    "在 LAB 区域显示方形/圆形切换按钮": "Show the square/circle shape toggle in the LAB area",
    "显示 LAB 调和按钮": "Show LAB harmony toggle",
    "在 LAB 区域显示互补/近似/三等分等调和模式按钮": "Show the harmony-mode toggle (complementary/analogous/triadic...) in the LAB area",
    "显示 LAB 背景灰白网格": "Show LAB checkerboard background",
    "在 LAB 区域背景显示灰白透明度网格": "Show the checkerboard background in the LAB area",
    "RGB 滑条": "RGB sliders",
    "HSV 滑条": "HSV sliders",
    "VHSV 滑条": "VHSV sliders",
    "HLS 滑条": "HLS sliders",
    "LAB 滑条": "LAB sliders",
    "OKLab 滑条": "OKLab sliders",
    "OKLCh 滑条": "OKLCh sliders",
    "RGB 滑块": "RGB sliders",
    "HSV 滑块": "HSV sliders",
    "VHSV 滑块": "VHSV sliders",
    "HLS 滑块": "HLS sliders",
    "LAB 滑块": "LAB sliders",
    "OKLab 滑块": "OKLab sliders",
    "OKLCh 滑块": "OKLCh sliders",
    "上移": "Move up",
    "下移": "Move down",
    "在滑块顺序中上移": "Move up in slider order",
    "在滑块顺序中下移": "Move down in slider order",
    "显示颜色历史": "Show color history",
    "画下一笔后记录": "Record after brush stroke",
    "像 SAI2 一样，选色后直到在画布落笔绘制才加入历史记录": "Like SAI2, add the selected color to history only after drawing a stroke on the canvas",
    "历史列数": "Columns",
    "历史行数": "Rows",
    "颜色组": "Color groups",
    "暂无颜色组": "No groups yet",
    "新建颜色组": "New color group",
    "颜色组菜单": "Color group menu",
    "组显示方式": "Display mode",
    "平铺（同时显示）": "Stacked (show all)",
    "颜色组管理": "Manage color groups",
    "组名称": "Group name",
    "显示组标题": "Show group title",
    "+ 空白格": "+ Spacer",
    "粘贴 HEX": "Paste HEX",
    "已添加": "Added",
    "个颜色": "color(s)",
    "删除此颜色组": "Delete group",
    "隐藏此组": "Hide group",
    "空组": "Empty",
    "列": "cols",
    "行": "rows",
    "显示与排列": "Display & layout",
    "+ 新建": "+ New",
    "导入…": "Import…",
    "导出全部…": "Export all…",
    "导出此组…": "Export group…",
    "双击重命名": "Double-click to rename",
    "双击重命名 · 右键菜单": "Double-click to rename · Right-click menu",
    "双击重命名 · 点击折叠 · 右键菜单": "Double-click to rename · Click arrow to collapse · Right-click menu",
    "双击组名重命名 · 点击箭头或空白折叠 · 右键菜单": "Double-click name to rename · Click arrow or blank area to collapse · Right-click menu",
    "暂无颜色组，点击「+ 新建」或「导入…」": "No groups yet. Click '+ New' or 'Import…'",
    "点击创建第一个颜色组并存入当前色": "Click to create your first group and save the current color",
    "点 + 存色，或在编辑工作区建组": "Click + to save, or manage groups in Edit Workspace",
    "平铺模式可同时查看所有颜色组；下拉或标签模式更省高度": "Stacked mode shows all groups together; dropdown/tabs save vertical height",
    "组切换栏样式": "Group switcher style",
    "下拉列表": "Dropdown",
    "横向标签": "Tabs",
    "每行列数": "Columns",
    "可见行数": "Visible rows",
    "允许重复颜色": "Allow duplicate colors",
    "关闭时重复添加会自动高亮已有色块；组内固定高度滚动避免面板跳动": "When off, adding an existing color highlights it; fixed rows scroll internally to avoid layout jumps",
    "颜色组顶部切换栏样式：下拉列表更省宽度，横向标签切换更快": "Switcher style: dropdown saves width, tabs switch faster",
    "颜色组网格每行显示的色块列数（3 ~ 24）": "Number of swatch columns per row (3 to 24)",
    "颜色组固定可见行数（1 ~ 48），超出时在面板内滚动以避免布局跳动": "Fixed visible rows (1 to 48); extra swatches scroll inside the panel",
    "开启后允许同一颜色组内重复存入相同颜色": "Allow storing duplicate colors in the same group",
    "将当前前景色添加到此颜色组": "Add the current foreground color to this group",
    "点击 + 创建颜色组": "Click + to create a group",
    "点击 + 存入当前色": "Click + to save color",
    "输入颜色组名称": "Enter group name",
    "输入颜色备注（留空清除）": "Enter color label (blank to clear)",
    "粘贴 HEX 列表，如 #F3D2C1 #5A94E2": "Paste HEX colors, e.g. #F3D2C1 #5A94E2",
    "从历史颜色创建": "Create from history",
    "粘贴 HEX 创建": "Create from HEX list",
    "复制组": "Duplicate group",
    "清空颜色": "Clear colors",
    "删除颜色组": "Delete group",
    "用当前色替换": "Replace with current color",
    "填充当前色": "Fill with current color",
    "添加空白格（分隔）": "Add empty spacer",
    "在此后插入空白格": "Insert spacer after",
    "再插一个空白格": "Insert another spacer",
    "删除空白格": "Delete spacer",
    "空白格（分隔）· 右键可填充当前色或删除": "Empty spacer · Right-click to fill or delete",
    "编辑名称": "Edit name",
    "移到其他组": "Move to group",
    "添加到颜色组": "Add to color group",
    "新建颜色组并添加…": "New group & add…",
    "已删除": "Deleted",
    "已清空": "Cleared",
    "已导入": "Imported",
    "已导出": "Exported",
    "个颜色组": "color group(s)",
    "导入色板": "Import palettes",
    "导出色板": "Export palettes",
    "导入色板 (.ase / .aco / .cls)…": "Import palette (.ase / .aco / .cls)…",
    "导出当前组 (.ase / .aco / .cls)…": "Export current group (.ase / .aco / .cls)…",
    "导出全部颜色组…": "Export all color groups…",
    "所有支持的色板 (*.ase *.aco *.cls *.gpl *.json);;Adobe 色板交换 (*.ase);;Photoshop 色板 (*.aco);;CLIP STUDIO PAINT 色板 (*.cls);;GIMP 色板 (*.gpl);;Colorink 色板 (*.json)": (
        "All supported palettes (*.ase *.aco *.cls *.gpl *.json);;"
        "Adobe Swatch Exchange (*.ase);;"
        "Photoshop Swatches (*.aco);;"
        "CLIP STUDIO PAINT Color Set (*.cls);;"
        "GIMP Palette (*.gpl);;"
        "Colorink Palettes (*.json)"
    ),
    "Adobe 色板交换 (*.ase);;Photoshop 色板 (*.aco);;CLIP STUDIO PAINT 色板 (*.cls);;GIMP 色板 (*.gpl);;Colorink 色板 (*.json)": (
        "Adobe Swatch Exchange (*.ase);;"
        "Photoshop Swatches (*.aco);;"
        "CLIP STUDIO PAINT Color Set (*.cls);;"
        "GIMP Palette (*.gpl);;"
        "Colorink Palettes (*.json)"
    ),
    "撤销": "Undo",
    "重命名": "Rename",
    "删除": "Delete",
    "中间色": "Color mixer",
    "显示中间色": "Show color mixer",
    "在主界面显示类似 SAI 的双色中间色混色条": "Show SAI-style two-color intermediate mixing bars in the main window",
    "中间色行数": "Mixer rows",
    "混色条粗细": "Bar height",
    "混色条间距": "Bar spacing",
    "混色色彩空间": "Mixing space",
    "渐变阶梯数": "Gradient steps",
    "阶梯分段": "Stepped gradient",
    "关闭时为连续平滑渐变；开启后按下方阶梯数等距分段": "Off = smooth continuous gradient; on = divide into equal steps below",
    "拖动或使用右侧数字框调整中间色混色条行数（1 ~ 20 行）": "Drag or enter the number of color mixer rows (1 to 20)",
    "输入或调整中间色混色条行数（1 ~ 20 行）": "Enter or adjust the number of color mixer rows (1 to 20)",
    "拖动或使用右侧数字框调整单条混色条的高度/粗细（12 ~ 28 px）": "Drag or enter the height/thickness of each mixer bar (12 to 28 px)",
    "输入或调整单条混色条的高度/粗细（12 ~ 28 px）": "Enter or adjust the height/thickness of each mixer bar (12 to 28 px)",
    "拖动或使用右侧数字框调整相邻混色条之间的间距（0 ~ 16 px）": "Drag or enter the spacing between mixer bars (0 to 16 px)",
    "输入或调整相邻混色条之间的间距（0 ~ 16 px）": "Enter or adjust the spacing between mixer bars (0 to 16 px)",
    "关闭时为连续平滑渐变；开启后按设定阶梯数分段显示": "Off = smooth continuous gradient; on = stepped bands",
    "拖动或使用右侧数字框调整渐变阶梯数（2 ~ 32 阶）": "Drag or enter the number of gradient steps (2 to 32)",
    "输入或调整渐变阶梯数（2 ~ 32 阶）": "Enter or adjust the number of gradient steps (2 to 32)",
    "LAB图模式": "LAB view mode",
    "LAB 视图模式": "LAB view mode",
    "LAB 色彩空间": "LAB color space",
    "OKLab 色彩空间": "OKLab color space",
    "显示 LAB 亮度滑条": "Show LAB lightness slider",
    "显示 LAB 亮度滑块": "Show LAB lightness slider",
    "LAB 视图形状": "LAB shape",
    "方形": "Square",
    "圆形": "Circular",
    "LAB 调和模式": "LAB harmony mode",
    "互补": "Complementary",
    "补色分割": "Split complementary",
    "近似": "Analogous",
    "三等分": "Triadic",
    "矩形": "Rectangle",
    "水平翻转色环": "Flip wheel horizontally",
    "滚轮单次步长": "Scroll step",
    "滑块滚轮步长": "Slider wheel step",
    "同空间滑条间距": "Same-space spacing",
    "同色空间滑块间距": "Same color-space spacing",
    "不同空间间距": "Different-space spacing",
    "不同色空间滑块间距": "Between color-space spacing",
    "上下边距": "Top & bottom margins",
    # ── Software ──
    "同步软件": "Sync software",
    "同步目标": "Sync target",
    "CSP 智能手机 (R)": "CSP Smartphone (R)",
    "CSP Companion（手机）": "CSP Companion (phone)",
    "未连接": "Not connected",
    "重新连接": "Reconnect",
    "断开": "Disconnect",
    "连接智能手机": "Connect smartphone",
    "CSP 版本": "CSP version",
    "SAI2 版本": "SAI2 version",
    "SAI2 面板模式": "SAI2 panel mode",
    "SAI2 颜色面板的显示模式，用于让 SAI 的色轮跟着变色；auto 会自动识别（推荐），识别不出来时可按 SAI 里实际的模式手动指定":
        "Which colour-panel mode SAI is showing, used to make SAI's own colour "
        "wheel follow the colour. auto detects it (recommended); pick the mode "
        "manually when detection is not possible",
    "SAI 界面刷新": "SAI UI refresh",
    "重绘色块（推荐）": "Repaint swatch (recommended)",
    "色块 + 笔刷预览": "Swatch + brush preview",
    "写入颜色后顺便刷新 SAI 自己的画笔色块，让 SAI 界面上的颜色跟着变":
        "After a colour write, also refresh SAI's own brush swatch so the "
        "colour shown inside SAI follows along",
    "写入颜色后重绘 SAI 的画笔色块，让它跟着变色。纯重绘请求，不向 SAI 发送任何鼠标消息，"
    "不影响绘画。":
        "Repaints SAI's brush swatch after a colour write so it follows the "
        "colour. A pure redraw request: no mouse message is sent to SAI and "
        "drawing is unaffected.",
    "额外让笔刷预览也跟着变色——它是缓存位图，只有点击才会用新颜色重画。"
    "点击会顺带切换预览背景（浅色→粉→黑），所以每次连发三下走完一轮，"
    "背景回到原样。仍属于向 SAI 注入输入，如遇异常改回「重绘色块」。":
        "Also keeps the brush preview in colour — it is a cached bitmap, so "
        "only a click redraws it. That click also cycles the preview "
        "background (light, pink, black), so three are posted at once to "
        "complete the cycle and leave the background as it was. This is still "
        "synthetic input into SAI; switch back to \"Repaint swatch\" if "
        "anything misbehaves.",
    "不刷新 SAI 界面：颜色照常写入，但 SAI 的色块与笔刷预览仍显示旧颜色。":
        "Leaves SAI's UI untouched: the colour is still written, but SAI's "
        "swatch and brush preview keep showing the previous colour.",
    "UDM 版本": "UDM version",
    "PS 版本": "PS version",
    "Photoshop 版本": "Photoshop version",
    "重新检测": "Re-detect",
    "重启 Photoshop": "Restart Photoshop",
    "未设定": "Not set",
    "设定": "Set",
    "未绑定": "Unbound",
    # ── CSP version options ──
    "auto（自动检测）": "auto (detect)",
    "CSP 4.x（仅主色）": "CSP 4.x (main only)",
    "CSP 5.0（仅主色）": "CSP 5.0 (main only)",
    "CSP Companion（手机）·推荐": "CSP Companion (phone) · recommended",
    # ── About / update ──
    "当前版本": "Current version",
    "检查更新": "Check for updates",
    "关于作者": "About the author",
    "查看源码": "View source",
    "打开 GitHub 上的项目源码仓库": "Open the project source repository on GitHub",
    "导出配置": "Export settings",
    "导入配置": "Import settings",
    "恢复默认": "Reset to defaults",
    "启动时自动检查更新": "Check for updates on startup",
    "检查中...": "Checking...",
    "已是最新版本": "Up to date",
    "发现新版本": "New version available",
    "下载到本地": "Download locally",
    "下载更新 ({flavor})": "Download update ({flavor})",
    "下载 {flavor} 版（切换）": "Download {flavor} version (switch)",
    "下载 {flavor}（切换）": "Download {flavor} (switch)",
    "安装版": "Installer",
    "单文件版": "Onefile",
    "目录版": "Onedir",
    "前往下载": "Open download page",
    "稍后": "Later",
    "下载中": "Downloading",
    "测速中...": "Testing speed...",
    "切换线路...": "Switching...",
    "下载失败": "Download failed",
    "下载完成": "Download complete",
    "打开所在文件夹": "Open folder",
    "立即运行": "Run now",
    "关闭": "Close",
    "Colorink 更新": "Colorink update",
    "发现新版本 {latest}，点击查看下载": "New version {latest} available — click to view",
    # ── Sponsor honour roll ──
    "鸣谢赞助者": "Thanks to our sponsors",
    "查看支持过 Colorink 的赞助者名单": "See who has supported Colorink",
    "鸣谢 · 赞助者名单": "Thanks · Sponsor list",
    "Colorink 完全免费开源。感谢以下朋友的支持，让这个项目走得更远。":
        "Colorink is free and open source. Thanks to these friends for "
        "keeping it going.",
    "共 {n} 位赞助者": "{n} sponsors in total",
    # A second key exists only because English needs a singular form. Chinese
    # has no plural rule, so its own side of the pair is never rendered (the
    # dialog prefers the unmarked key outside English) — it is spelled out for
    # whoever reads this table, not for the user.
    "共 {n} 位赞助者（单数）": "{n} sponsor in total",
    "还没有赞助记录 —— 你可以成为第一位 ☕": "No sponsors yet — be the first ☕",
    "前往爱发电赞助": "Sponsor on Afdian",
    # ── Companion / sync status ──
    "● 已连接": "● Connected",
    "○ 已保存 — 等待 CSP...": "○ Saved — waiting for CSP...",
    "○ 未设置": "○ Not set",
    "手机": "Phone",
    "{name} 已连接": "{name} connected",
    "{name} 未连接": "{name} not connected",
    "自动识别：": "Auto: ",
    "当前跟随 {name}（已连接）": "Following {name} (connected)",
    "当前跟随 {name}（未连接）": "Following {name} (not connected)",
    "等待同步扩展响应": "Waiting for the sync extension",
    "Photoshop 同步扩展已连接。": "Photoshop sync extension connected.",
    "Photoshop 仍在使用旧版同步扩展，暂时无法切换到「清除」。请先保存作品，再完全退出并重新打开 Photoshop。": (
        "Photoshop is still using an older sync extension. To enable Clear mode, "
        "save your work, then quit and reopen Photoshop."
    ),
    "Photoshop 已连接，但同步扩展版本不一致。请保存文档并重启 Photoshop。": (
        "Photoshop is connected, but the sync extension version differs. Save your work and restart Photoshop."
    ),
    "已部署 Photoshop 同步扩展，正在等待响应。如果一直未连接，请保存文档并重启 Photoshop。": (
        "Waiting for the installed Photoshop sync extension to respond. "
        "If it stays disconnected, save your work and restart Photoshop."
    ),
    "当前同步：{name} {version}": "Syncing: {name} {version}",
    # ── Theme status ──
    "自动匹配画图软件主题": "Auto: match drawing app theme",
    "自动匹配：{dark}主题": "Auto: {dark} theme",
    "取色主题：从屏幕两个位置取色": "Eyedropper: pick from two screen points",
    "固定主题：{name}": "Fixed theme: {name}",
    "预览：{app} 独立外观 · {theme}": "Preview: {app} appearance · {theme}",
    "独立外观：{app} · {theme}": "App appearance: {app} · {theme}",
    "{theme} · 当前绘画软件：{app}": "{theme} · Active app: {app}",
    "深色": "Dark",
    "浅色": "Light",
    "黑": "Black",
    "白": "White",
    "灰": "Gray",
    # ── CSP ability / tooltips ──
    "CSP 5.0 内存模式仅支持主色同步；CSP 5.1 不再内存同步，请改用手机（Companion）模式。": "CSP 5.0 memory mode only syncs the main color; CSP 5.1 memory sync is removed — use the phone (Companion) mode instead.",
    "CSP 4.x 内存模式仅支持主色同步；CSP 5.1 不再内存同步，请改用手机（Companion）模式。": "CSP 4.x memory mode only syncs the main color; CSP 5.1 memory sync is removed — use the phone (Companion) mode instead.",
    "自动检测 CSP 版本：内存模式仅 4.x/5.0 主色同步；检测为 5.1 时不再内存同步，请改用手机（Companion）模式。": "Auto-detect CSP version: memory mode only syncs the main color on 4.x/5.0; detected 5.1 no longer uses memory sync — use the phone (Companion) mode instead.",
    "自动检测 CSP 主版本；内存模式仅 4.x/5.0 支持主色同步。检测为 CSP 5.1 时不再内存同步，请改用手机（Companion）模式。": "Auto-detect the CSP major version; memory mode only syncs the main color on 4.x/5.0. Detected CSP 5.1 no longer uses memory sync — use the phone (Companion) mode instead.",
    "CSP 4.x 内存模式仅支持主色同步（依赖内存扫描，可能随 CSP 更新失效）。": "CSP 4.x memory mode only syncs the main color (depends on memory scanning, can break on CSP updates).",
    "CSP 5.0 内存模式仅支持主色同步（依赖内存扫描，可能随 CSP 更新失效）。": "CSP 5.0 memory mode only syncs the main color (depends on memory scanning, can break on CSP updates).",
    "内存模式仅支持 CSP 4.x/5.0 主色同步；CSP 5.1 已移除内存同步，请改用手机（Companion）模式": "Memory mode only supports CSP 4.x/5.0 main-color sync; CSP 5.1 memory sync is removed — use the phone (Companion) mode instead",
    "CSP 内存同步仅 4.x/5.0 主色，依赖内存扫描、易随 CSP 更新失效；CSP 5.1 已移除内存同步。手机（Companion）模式连接稳定、支持前景/背景与透明，推荐使用。": "CSP memory sync is main-color-only on 4.x/5.0, relies on memory scanning and can break on CSP updates; CSP 5.1 memory sync is removed. The phone (Companion) mode is stable and supports foreground/background and transparency — recommended.",
    "2024 年后的 SAI2 版本地址偏移不同，自动检测失败时可手动指定": "SAI2 builds after 2024 use different address offsets; specify manually if auto-detection fails",
    # ── Ringless / layout ──
    "隐藏色环并放大取色切片": "Hide wheel & enlarge color slice",
    "控制栏位置": "Control bar position",
    "上方": "Top",
    "下方": "Bottom",
    "左侧": "Left",
    "右侧": "Right",
    # ── Misc tooltips ──
    "把当前设置保存为 JSON 文件": "Save current settings as a JSON file",
    "从 JSON 文件恢复设置": "Restore settings from a JSON file",
    "恢复全部设置为出厂默认值": "Reset all settings to defaults",
    "隐藏后按住 Alt 用左键拖动主窗口，可通过快捷键或托盘恢复标题栏": (
        "When hidden, hold Alt and left-drag to move the main window. Restore the title bar via hotkey or tray menu."
    ),
    "显示或隐藏主窗口与浮窗外边框（不影响分组框与滑块边框样式）": (
        "Show or hide the outer frame around the main window and floating panels "
        "(group frames and slider borders remain styled)"
    ),
    "关闭后隐藏主窗口与浮窗外边框；隐藏标题栏时顶部也不会保留边框": (
        "Hide the outer border on the main window and floating panels; "
        "no top border remains even when the title bar is hidden"
    ),
    "开启后不能拖动窗口": "The window cannot be dragged while enabled",
    "开机后自动启动 Colorink（仅当前用户，不需要管理员权限）": "Start Colorink automatically at login for the current user (no admin rights required)",
    "画图软件不在前台时自动隐藏悬浮面板": "Auto-hide the floating panel when the drawing app is not in the foreground",
    "开启后不会抢占画图软件的键盘焦点，适合边画边选色": "Does not steal keyboard focus from the drawing app — ideal for picking while drawing",
    "在色环区域显示色彩空间模块切换按钮": "Show the color space module switch button on the wheel",
    "选择黑白滤镜作用在哪个屏幕，默认作用于全部屏幕": "Choose which screen the grayscale filter applies to (default: all screens)",
    "OKLCh 更接近人眼感知；Luma 是标准亮度转换": "OKLCh is closer to human perception; Luma is the standard luminance conversion",
    "绘画软件标题栏/边框的深色": "Dark color of the drawing app title bar/border",
    "绘画软件画布区域的浅色": "Light color of the drawing app canvas area",
    "绘画软件标题栏/边框的颜色": "Color of the drawing app title bar or border",
    "绘画软件面板/界面的背景颜色": "Background color of the drawing app panels or UI",
    "从已设定的取色点立即同步颜色": "Sync colors immediately from the configured pick point",
    "从已保存坐标重新采样颜色": "Re-sample color from the saved screen coordinate",
    "从已保存坐标 ({x}, {y}) 重新采样颜色": "Re-sample color from saved point ({x}, {y})",
    "请先点击「取色」设定屏幕采样点": "Click \"Eyedropper\" first to choose a screen point",
    "点击后定格屏幕并显示放大镜与提示：左键确认，方向键微调，右键或 Esc 取消": "Freezes the screen with a magnifier and guide: left-click to confirm, arrow keys to nudge, right-click or Esc to cancel",
    "点击「取色」定格屏幕并显示放大镜与提示；「同步」可从已保存坐标重新取色": "Click \"Eyedropper\" to freeze the screen and pick with a magnifier; \"Sync\" re-samples the saved point",
    "当前颜色：{color}": "Current color: {color}",
    "已保存采样点 ({x}, {y})，当前颜色 {color}": "Saved point ({x}, {y}), current color {color}",
    "尚未设定屏幕采样点": "No screen sample point set yet",
    "点击绘画软件的标题栏或边框区域": "Click the drawing app's title bar or border",
    "点击绘画软件的面板或界面背景区域": "Click the drawing app's panel or UI background",
    "正在选取：{target}": "Picking: {target}",
    "{guidance} · 左键确认 · 滚轮缩放 · 方向键微调 · 右键取消": "{guidance} · Left-click confirm · Wheel zoom · Arrows nudge · Right-click cancel",
    "取消 (Esc)": "Cancel (Esc)",
    "当前点": "Current",
    "背景点": "Bg point",
    "边框点": "Border point",
    "另一取色点": "Other point",
    # ── Dialogs ──
    "配置已导出到：\n{path}": "Settings exported to:\n{path}",
    "导出失败：{e}": "Export failed: {e}",
    "配置文件格式不正确": "Invalid settings file format",
    "读取失败：{e}": "Read failed: {e}",
    "配置已导入并生效。": "Settings imported and applied.",
    "确定要恢复所有设置为默认值吗？": "Reset all settings to defaults?",
    "设置已恢复为默认值。": "Settings reset to defaults.",
    "JSON 文件 (*.json)": "JSON file (*.json)",
    "程序 (*.exe)": "Program (*.exe)",
    "更新包 (*.exe *.zip)": "Update package (*.exe *.zip)",
    "已下载到:\n{path}": "Downloaded to:\n{path}",
    "这是安装程序。点击「立即运行」将启动安装向导。": "This is the Windows installer. Click \"Run now\" to start the setup wizard.",
    "这是 onefile 版。请先退出当前 Colorink，再运行该文件以切换。": "This is the onefile version. Quit Colorink first, then run this file to switch.",
    "这是 onedir 版。请先退出当前 Colorink，解压 zip 后运行其中的 Colorink.exe 以切换。": "This is the onedir version. Quit Colorink first, extract the zip, then run Colorink.exe inside it to switch.",
    "保存安装包": "Save installer",
    "未检测到运行中的 Photoshop 进程": "No running Photoshop process detected",
    "将关闭并重新启动 Photoshop：\n{path}\n\n未保存的更改可能会丢失，是否继续？": "Photoshop will be closed and restarted:\n{path}\n\nUnsaved changes may be lost. Continue?",
    "启动失败：{e}": "Failed to start: {e}",
    "绿色版 Photoshop": "Portable Photoshop",
    "检测到绿色版（便携版）Photoshop：它未注册 COM 自动化接口，无法直接同步颜色。\n\nColorink 已自动部署同步脚本（脚本桥），重启 Photoshop 后即可同步前景 / 背景色。\n是否现在重启 Photoshop？": "Detected a portable Photoshop: it does not register a COM automation interface, so colors cannot sync directly.\n\nColorink deployed a script bridge automatically; restart Photoshop to sync foreground/background colors.\nRestart Photoshop now?",
    "已连接（脚本桥），但 Photoshop 内运行的仍是旧版同步面板：拖动颜色可能跳动。请重启 Photoshop 一次后点击右侧按钮。": "Connected (script bridge), but Photoshop is still running an old sync panel; colors may jump while dragging. Restart Photoshop once, then click the button.",
    "绿色版 Photoshop 已连接（脚本桥）：前景 / 背景色双槽同步已启用。": "Portable Photoshop connected (script bridge): foreground/background dual-slot sync enabled.",
    "检测到绿色版 Photoshop：已自动部署同步脚本，重启 Photoshop（绿色版）后生效；之后在 PS 中有操作时颜色即会同步。": "Portable Photoshop detected: the sync script was deployed automatically and takes effect after restarting Photoshop; colors will sync on subsequent actions in PS.",
    "切换界面语言": "Switch the UI language",
    "更新内容:": "What's new:",
    "可一键下载安装包，或前往 GitHub 页面。": "Download the installer directly, or open the GitHub page.",
    # ── Crash prompt ──
    "检测到 Colorink 上次运行发生异常。": "Colorink did not close cleanly last time.",
    "已保存错误日志，可复制或打开查看：": "An error log was saved — you can copy or open it:",
    "复制错误信息": "Copy error details",
    "打开日志文件": "Open log file",
    # ── Slider themes / hotkey capture / preview context menu ──
    "默认": "Default",
    "类 CSP": "CSP-like",
    "类 SAI": "SAI-like",
    "类 PS": "PS-like",
    "请按键，左键取消": "Press a key, left click cancels",
    "请按键盘...": "Press a key...",
    "复制 RGB": "Copy RGB",
    "复制 HEX": "Copy HEX",
    "复制 HSL": "Copy HSL",
    "复制 OKLCh": "Copy OKLCh",
    "复制 LAB": "Copy LAB",
    "更新并重启": "Update & restart",
    "系统 Luma (Mag) 作用于全部屏幕": "System Luma (Mag) applies to all screens",
    "点击后窗口隐藏3秒，移鼠标到目标位置": "Hides the window for 3 seconds, then move the mouse to the target",
    # Long tooltips
    "鼠标悬停在有标签页的色轮/LAB区域或滑条分组上时，按此键/鼠标键切换到下一个标签页（循环切换）；"
    "支持键盘、鼠标按键或数位板笔按键；无需激活 Colorink 窗口":
        "While hovering a tabbed wheel/LAB pane or slider tab stack, press this key/mouse button "
        "to advance to the next tab. Supports keyboard, mouse buttons and pen buttons. No focus "
        "required.",
    # ── Settings hover tooltips ──
    "设置全局取色快捷键；按快捷键后在屏幕任意位置取色": "Set the global color-pick hotkey; pressing it picks a color anywhere on the screen",
    "设置开关全屏灰度滤镜的快捷键": "Set the hotkey that toggles the fullscreen grayscale filter",
    "选择界面主题：自动匹配绘画软件、屏幕取色或固定灰/白/黑": "Choose the UI theme: auto-match the drawing app, eyedropper, or fixed gray/white/black",
    "选择窗口边框、分组框与数值框的外观样式；「跟随滑块样式」会自动匹配当前滑块主题": "Choose the window frame, group frame and value-box look; \"Match slider style\" follows the active slider theme",
    "选择色彩滑块的外观样式": "Choose the visual style of the color sliders",
    "减小界面字体大小": "Decrease the UI font size",
    "增大界面字体大小": "Increase the UI font size",
    "拖动调整窗口背景与边框的不透明度（0% = 完全透明，"
    "100% = 完全不透明），拖动时实时预览；0% 时窗口仍可拖动、"
    "点击不会穿透到画布；滑块、色轮与色块始终保持不透明":
        "Drag to set how opaque the window background and frame are "
        "(0% = invisible, 100% = fully opaque), previewed live while "
        "dragging. At 0% the window can still be dragged and clicks never "
        "fall through to the canvas. Sliders, the wheel and the swatches "
        "always stay opaque",
    "拖动调整整个窗口的缩放比例（松开后生效）": "Drag to adjust the window scale (applies on release)",
    "在任务栏显示 Colorink 图标；关闭后只保留托盘图标": "Show a Colorink icon in the taskbar; when off, only the tray icon remains",
    "锁定后窗口不能手动缩放": "Locks the window so it cannot be resized manually",
    "减小取色放大镜倍率": "Decrease the picker magnifier zoom",
    "增大取色放大镜倍率": "Increase the picker magnifier zoom",
    "选择前景/背景色块在窗口中的显示位置": "Choose where the foreground/background swatches appear in the window",
    "切换色轮使用的色彩空间模块（HSV / VHSV / HLS / RGB / LCH）": "Switch the wheel's color-space module (HSV / VHSV / HLS / RGB / LCH)",
    "显示/隐藏颜色历史区域": "Show/hide the color history area",
    "开启后像 SAI2 一样，调色、吸色或浏览历史色块不会立即写入历史，直到在画布上真正画下一笔才记录该颜色":
        "When enabled (SAI2-style), adjusting, eyedropping, or browsing history swatches will not add to history until you draw a stroke on the canvas",
    "颜色历史网格的列数": "Number of columns in the color history grid",
    "颜色历史网格的行数": "Number of rows in the color history grid",
    "显示/隐藏中间色混色条区域": "Show/hide the intermediate color mixer bars",
    "减少中间色混色条行数": "Decrease the number of color mixer rows",
    "增加中间色混色条行数（最多 20 行）": "Increase the number of color mixer rows (up to 20)",
    "选择两端颜色的插值混色空间（sRGB / OKLab / LAB / OKLCh）": "Choose the interpolation color space between endpoints (sRGB / OKLab / LAB / OKLCh)",
    "减少渐变阶梯数（降至连续平滑渐变）": "Decrease gradient steps (down to smooth continuous gradient)",
    "增加渐变阶梯数（2 ~ 32 阶）": "Increase gradient steps (2 to 32 steps)",
    "切换 LAB 视图的色彩空间：LAB 或 OKLab（更接近人眼感知）": "Switch the LAB view's color space: LAB or OKLab (closer to human perception)",
    "LAB 色彩平面的显示形状：方形或圆形": "Display shape of the LAB color plane: square or circular",
    "选择 LAB 视图的调和模式（互补 / 近似 / 三等分等）": "Choose the LAB harmony mode (complementary / analogous / triadic...)",
    "显示/隐藏 LAB 区域的亮度滑块": "Show/hide the LAB area's lightness slider",
    "水平镜像色环（颜色排列左右翻转）": "Mirror the wheel horizontally (colors flip left-right)",
    "减小滑块滚轮步长（每次滚动改变的值）": "Decrease the slider wheel step (change per scroll tick)",
    "增大滑块滚轮步长（每次滚动改变的值）": "Increase the slider wheel step (change per scroll tick)",
    "减小同一色彩空间内滑块之间的间距": "Decrease spacing between sliders in the same color space",
    "增大同一色彩空间内滑块之间的间距": "Increase spacing between sliders in the same color space",
    "减小不同色彩空间滑块之间的间距": "Decrease spacing between sliders of different color spaces",
    "增大不同色彩空间滑块之间的间距": "Increase spacing between sliders of different color spaces",
    "选择颜色同步到哪个绘画软件（支持自动识别前台软件 / CSP / SAI2 / UDM / Photoshop / 手机 Companion）": "Choose which painting software to sync colors with (Supports auto-detect foreground app / CSP / SAI2 / UDM / Photoshop / phone Companion)",
    "选择颜色同步到哪个绘画软件（CSP / SAI2 / UDM / Photoshop / 手机 Companion）": "Choose which painting software to sync colors with (CSP / SAI2 / UDM / Photoshop / phone Companion)",
    "选择 UDM 版本；自动检测失败时可手动指定": "Choose the UDM version; set manually if auto-detection fails",
    "选择 Photoshop 版本；自动检测失败时可手动指定": "Choose the Photoshop version; set manually if auto-detection fails",


    "重新连接手机 Companion 模式；未保存会话时按钮会改为「连接智能手机」": "Reconnect the phone Companion mode; the button shows \"Connect smartphone\" when no session is saved",
    "断开当前手机 Companion 连接": "Disconnect the current phone Companion session",
    "重新检测 Photoshop 实例和同步桥状态": "Re-detect Photoshop instances and the sync-bridge status",
    "确认并重启 Photoshop，让已部署的同步桥生效": "Confirm and restart Photoshop so the deployed sync bridge takes effect",
    "检查 GitHub 上是否有新版本": "Check GitHub for a new version",
    "查看作者信息和项目主页": "Open the author info and project page",
    "启动后自动在后台检查更新（结果通过托盘通知显示）": "Check for updates in the background on startup (shown as a tray notification)",
    "显示/隐藏 RGB 滑块": "Show/hide the RGB sliders",
    "显示/隐藏 HSV 滑块": "Show/hide the HSV sliders",
    "显示/隐藏 VHSV 滑块": "Show/hide the VHSV sliders",
    "显示/隐藏 HLS 滑块": "Show/hide the HLS sliders",
    "显示/隐藏 LAB 滑块": "Show/hide the LAB sliders",
    "显示/隐藏 OKLab 滑块": "Show/hide the OKLab sliders",
    "显示/隐藏 OKLCh 滑块": "Show/hide the OKLCh sliders",
    "隐藏色环并放大取色切片，界面更紧凑；可继续选择控制栏位置和前景/背景色位置": "Hides the hue ring and enlarges the color slice for a compact layout; you can also choose the control-bar position and foreground/background placement",
    "隐藏色环后控制栏显示在上方还是下方": "Place the control bar at the top or bottom after the ring is hidden",
    "控制栏中前景/背景色块放在左侧还是右侧": "Place the foreground/background swatches on the left or right of the control bar",
    "关闭设置窗口": "Close the settings window",
    # ── Update errors (translated at the UI boundary via {detail}) ──
    "跳过此版本": "Skip this version",
    "GitHub 返回 HTTP {detail}，请稍后重试": "GitHub returned HTTP {detail}; try again later",
    "网络异常：{detail}": "Network error: {detail}",
    "获取更新失败：{detail}": "Update check failed: {detail}",
    "下载失败：{detail}": "Download failed: {detail}",
    "下载不完整：{detail}": "Incomplete download: {detail}",
    "保存失败：{detail}": "Save failed: {detail}",
    "校验失败：下载文件与发布校验和不一致": "Checksum mismatch: the downloaded file does not match the published checksum",
    "GitHub API 限流 (403)。未认证请求每小时仅 60 次，可稍后重试或设置 COLORINK_GITHUB_TOKEN 提升配额。": "GitHub API rate limit (403). Unauthenticated requests are capped at 60/hour; retry later or set COLORINK_GITHUB_TOKEN.",
    "未在 GitHub 上找到发布信息 (404)": "No release found on GitHub (404)",
    "GitHub 响应解析失败": "Failed to parse the GitHub response",
    "未在响应中找到版本号": "No version tag found in the response",
    # ── Region grayscale filter ──
    "区域灰度滤镜": "Region Grayscale Filter",
    "切换区域灰度滤镜": "Toggle Region Grayscale Filter",
    "框选灰度区域...": "Select Grayscale Region...",
    "重置灰度区域为最大化": "Reset Grayscale Region to Maximized",
    "窗口区域": "Window Region",
    "默认最大化": "Default (Maximized)",
    "框选区域": "Select Region",
    "重置最大化": "Reset to Maximized",
    "复位色图标签顺序": "Reset wheel tab order",
    "拖拽框选灰度区域 · 双击或按空格恢复最大化 · 右键/ESC 取消": "Drag to select grayscale region · Double-click or Space to maximize · Right-click/ESC to cancel",
    "设置开关窗口/区域灰度滤镜的快捷键（默认最大化无边框窗口，支持框选局部灰度区域）": "Set the shortcut to toggle the window/region grayscale filter (frameless maximized window by default, or a custom selected region)",
    "在屏幕上拖拽框选灰度滤镜生效区域；框选时双击或按空格可恢复默认最大化": "Drag on screen to select the active grayscale region; double-click or press Space while selecting to restore default maximized mode",
    "将区域灰度滤镜重置为默认最大化无边框窗口（铺满屏幕且不显示任务栏图标）": "Reset the region grayscale filter to a frameless maximized window covering the screen without a taskbar icon",
    "恢复自启动": "Restore autostart",
    "重新启用被 Windows 任务管理器禁用的开机自启动项": "Re-enable the autostart entry disabled by Windows Task Manager",
    "已被 Windows 启动管理禁用，当前不会随开机启动": "Disabled by Windows Startup Manager; Colorink will not start on login",
    "已被 Windows 启动管理禁用，请运行打包版并点击恢复或在任务管理器中重新启用": "Disabled by Windows Startup Manager; run the packaged build to restore it or re-enable it in Task Manager",
    "当前为源码运行模式，开机自启动仅在打包版中可用": "Running from source; start on login is only available in packaged builds",
    "显示颜色数值": "Show color values",
    "在色轮与 LAB 视图显示当前颜色数值（点击可切换 RGB / HSV / HLS / LAB / OKLab / OKLCh / HEX）": "Show current color values in the wheel and LAB view (click to cycle RGB / HSV / HLS / LAB / OKLab / OKLCh / HEX)",
    "左键点击切换格式 · 右键选择或复制": "Left-click to cycle format · Right-click to choose or copy",
    "复制 {value}": "Copy {value}",
    "任意位置全局切换主色轮/LAB标签页，并同步勾选「跟随全局色轮标签快捷键」的浮窗；无需聚焦本窗口": (
        "Cycle the main window’s wheel or LAB tabs from anywhere. Floating windows with “Follow global wheel tab shortcut” enabled also cycle their tabs."
    ),
    "任意位置全局切换主窗口滑条/面板标签页，并同步勾选「跟随全局滑条标签快捷键」的浮窗；无需聚焦本窗口": (
        "Globally cycle main slider/panel tab stacks and any floating slider windows opted into following it, without focusing this window"
    ),
    "浮窗快捷键": "Floating Window Hotkeys",
    "跟随全局色轮标签快捷键": "Follow global wheel tab shortcut",
    "跟随全局滑条标签快捷键": "Follow global slider tab shortcut",
    "本浮窗标签切换": "Cycle tabs in this window",
    "切换到下一个标签页": "Switch to next tab",
    "本浮窗快捷键设置...": "Floating window hotkeys...",
    "关闭 LAB 浮窗": "Close LAB float",
    "此浮窗没有色图页": "No colour map in this window",
    "在屏幕上拖拽框选一个或多个灰度区域；支持拖动边框调整、删除与多区管理": "Drag on screen to select one or more grayscale regions; supports resizing, deleting, and multi-region editing",
    "清空所有自定义区域，将区域灰度滤镜重置为默认最大化无边框窗口": "Clear all custom regions and reset the region grayscale filter to a frameless maximized window",
    "立即开启或关闭区域灰度滤镜": "Toggle the region grayscale filter immediately",
    "滤镜开关与状态": "Filter Toggles & Status",
    "渲染设置": "Rendering Settings",
    "区域灰度范围": "Region Grayscale Scope",
    "全屏灰度滤镜": "Fullscreen Grayscale Filter",
    "● 已开启": "● Active",
    "未开启": "Inactive",
    "开启全屏灰度": "Enable Fullscreen",
    "关闭全屏灰度": "Disable Fullscreen",
    "开启区域灰度": "Enable Region",
    "关闭区域灰度": "Disable Region",
    "作用于所选屏幕全屏 · 快捷键：{key}": "Covers selected screen(s) · Shortcut: {key}",
    "伪全屏覆盖所选屏幕（底部留极窄边缘防卡顿） · 快捷键：{key}": "Pseudo-fullscreen on selected screen(s) (thin bottom strip uncovered for smoothness) · Shortcut: {key}",
    "无边框穿透窗口 ({scope}) · 快捷键：{key}": "Frameless click-through ({scope}) · Shortcut: {key}",
    "当前范围": "Active Scope",
    "+ 框选 / 编辑": "+ Add / Edit",
    "重选": "Reselect",
    "启用或暂时停用此灰度区域": "Enable or temporarily disable this grayscale region",
    "在屏幕上重新拖拽框选此区域": "Redraw this region on screen",
    "删除此灰度区域": "Delete this grayscale region",
    "区域 {idx}": "Region {idx}",
    "起点 ({x}, {y}) · {screen}": "Origin ({x}, {y}) · {screen}",
    "显示器 {idx}": "Display {idx}",
    "跨 {count} 个显示器": "Across {count} displays",
    "桌面外区域": "Off-screen region",
    "共 {total} 个区域（已启用 {active} 个）": "{total} regions ({active} enabled)",
    "共 {total} 个区域（已全部停用，暂按默认最大化）": "{total} regions (all disabled, using maximized)",
    "未设定局部区域：区域灰度将以默认最大化无边框窗口覆盖目标屏幕。\n点击「框选区域」可在屏幕上拖拽框选一个或多个局部灰度区域。": (
        "No custom regions set: region grayscale covers the target screen as a frameless maximized window.\n"
        "Click \"Select Region\" to drag and select one or more grayscale regions on screen."
    ),
    "系统 Mag 模式仅支持 BT.709 Luma 亮度并作用于全部屏幕；区域灰度同步使用 Windows 放大镜窗口。": (
        "System Mag mode only supports BT.709 Luma across all screens; region grayscale uses Windows Magnifier windows."
    ),
    "全屏灰度使用 GPU 兼容模式；区域灰度优先使用 DComp 显存直通（不可用时自动回退至 Mag 窗口）。": (
        "Fullscreen grayscale uses GPU-compatible OpenGL; region grayscale prefers DComp passthrough (falls back to Mag windows if unavailable)."
    ),
    "DComp 显存直通提供零拷贝低延迟的 OKLCh / Luma 渲染；配置局部区域后将按桌面坐标跨屏生效。": (
        "DComp passthrough delivers zero-copy low-latency OKLCh / Luma rendering; custom regions apply across displays by desktop coordinates."
    ),
    "已框选 {count} 个区域": "{count} region(s) selected",
    "请拖拽框选灰度区域": "Drag to select grayscale region(s)",
    "左键拖拽添加 · 拖动边框调整 · 右键区域删除": "Drag to add · Drag border to resize · Right-click region to delete",
    "重新框选区域 #{idx}": "Reselect Region #{idx}",
    "拖拽框选新区域 · ESC 取消": "Drag to select new region · ESC to cancel",
    "完成 ({count})": "Done ({count})",
    "完成": "Done",
    "清空": "Clear",
    "恢复最大化": "Maximize",
    "取消": "Cancel",
    # ── CSP Companion reconnect & QR auto-hide ──
    "连接 / 重连 CSP 智能手机...": "Connect / Reconnect CSP Smartphone...",
    "CSP 智能手机需要重新连接": "CSP Smartphone Reconnection Needed",
    "CSP 智能手机连接": "CSP Smartphone Connection",
    "CSP 智能手机连接已断开：请在 CSP 中点击「文件 → 连接智能手机」重新连接": (
        "CSP Smartphone connection lost: in CSP click File → Connect to smartphone to reconnect"
    ),
    "请在 CSP 中点击「文件 → 连接智能手机」重新打开二维码，点击此通知打开连接向导": (
        "In CSP click File → Connect to smartphone to reopen the QR code, then click here to reconnect"
    ),
    "○ 需要重新连接 — 请在 CSP 打开「文件 → 连接智能手机」": (
        "○ Reconnection needed — open File → Connect to smartphone in CSP"
    ),
    "<b style='font-size:13px;'>CSP 智能手机连接已断开，请重新连接</b>": (
        "<b style='font-size:13px;'>CSP Smartphone connection lost — please reconnect</b>"
    ),
    "在 <b>CLIP STUDIO PAINT</b> 顶部点击菜单 <b>文件 → 连接智能手机</b>": (
        "In <b>CLIP STUDIO PAINT</b>, click menu <b>File → Connect to smartphone</b>"
    ),
    "（弹出二维码窗口时，Colorink 若有遮挡会自动临时隐藏）": (
        "(If Colorink overlaps the QR dialog, it will temporarily hide automatically)"
    ),
    "二维码窗口弹出后将自动扫描重连，或点击下方 <b>自动扫描二维码</b>": (
        "Scanning and reconnecting starts automatically once the QR dialog opens, or click <b>Auto-scan QR code</b> below"
    ),
    "（也可手动粘贴二维码链接 URL）": "(Or paste the QR URL manually)",
    "<b style='font-size:13px;'>CSP 智能手机连接 — 操作步骤</b>": (
        "<b style='font-size:13px;'>CSP Smartphone Connection — Steps</b>"
    ),
    "打开 <b>CLIP STUDIO PAINT</b>": "Open <b>CLIP STUDIO PAINT</b>",
    "点击菜单 <b>文件 → 连接智能手机</b>": "Click menu <b>File → Connect to smartphone</b>",
    "（CSP 会弹出二维码窗口；扫描时 Colorink 会自动临时隐藏以避免遮挡）": (
        "(CSP opens a QR code dialog; Colorink hides temporarily while scanning so nothing is covered)"
    ),
    "点击下方 <b>自动扫描二维码</b>，": "Click <b>Auto-scan QR code</b> below,",
    "或手动粘贴二维码旁边的 URL": "or paste the companion URL manually",
    "<b>连接 URL</b>（可选，手动粘贴链接）：": "<b>Connection URL</b> (optional, paste manually):",
    "粘贴以 https://companion.clip-studio.com 开头的 URL": "Paste a URL starting with https://companion.clip-studio.com",
    "等待在 CSP 中打开「文件 → 连接智能手机」...": "Waiting for File → Connect to smartphone to open in CSP...",
    "自动扫描二维码": "Auto-scan QR code",
    "临时隐藏软件并截屏搜索 CSP 的二维码": "Temporarily hide Colorink and scan screen for CSP's QR code",
    "直接抓取 CSP 二维码窗口或临时隐藏软件截屏搜索": "Capture CSP's QR dialog directly or hide Colorink to scan the screen",
    "剪贴板导入": "Import Clipboard",
    "从剪贴板读取二维码截图或连接 URL": "Read a QR screenshot or companion URL from the clipboard",
    "检测到 CSP 二维码窗口一闪而过并已关闭（此现象属于 CSP 自身异常）：\n1. 检查后台托盘或手机端是否已自动连接（连接成功时 CSP 会自动关闭二维码）\n2. 临时关闭代理/VPN（如 Clash TUN）或安全软件拦截后重试\n3. 确认 CSP 已打开画布且处于工作室模式，或在 CSP「首选项 → 连接智能手机」中更换端口": (
        "CSP's QR dialog closed immediately (this occurs inside CSP itself):\n"
        "1. Check if Colorink in the tray or a phone already auto-connected (CSP auto-closes the QR dialog once connected)\n"
        "2. Temporarily disable proxy/VPN (e.g. Clash TUN) or security software blocking local ports\n"
        "3. Ensure a canvas is open in Studio Mode, or change the port in CSP Preferences → Connect to Smartphone"
    ),
    "已识别二维码，但连接被拒绝 — 请确认：\n1. CSP 的\"连接智能手机\"窗口仍保持打开（窗口关闭后 CSP 会立即停止配对监听，截图也会随之失效）\n2. 关闭代理/VPN（如 Clash TUN）并确认防火墙未阻止本地 TCP 连接": (
        "QR code decoded, but connection was refused — verify:\n"
        "1. CSP's \"Connect to smartphone\" window is still open (closing it stops CSP's pairing listener, invalidating screenshots)\n"
        "2. Disable proxy/VPN (e.g. Clash TUN) and ensure firewall allows local TCP"
    ),
    "✓ 已从剪贴板图片识别 CSP 服务器: {host}:{port}": "✓ Decoded CSP server from clipboard image: {host}:{port}",
    "剪贴板中未检测到 CSP 二维码图片或连接 URL": "No CSP QR code image or companion URL found in clipboard",
    "连接": "Connect",
    "✓ 重新连接成功！颜色同步已恢复": "✓ Reconnected! Color sync resumed",
    "✓ 连接成功！颜色同步已启动": "✓ Connected! Color sync started",
    "URL 格式不正确，请检查后重试": "Invalid URL format — check and try again",
    "请先扫描二维码或粘贴 URL": "Scan a QR code or paste a URL first",
    "正在连接 {host}:{port}...": "Connecting to {host}:{port}...",
    "连接重试中，请保持 CSP 二维码窗口打开...": "Retrying connection — keep CSP's QR dialog open...",
    "连接失败 — 请确认：\n1. CSP 正在运行且\"连接智能手机\"窗口已打开\n2. URL 完整且未过期（每次打开都会生成新的）\n3. 防火墙未阻止 TCP 连接": (
        "Connection failed — verify:\n"
        "1. CSP is running with \"Connect to smartphone\" open\n"
        "2. The URL is complete and not expired (each open generates a new one)\n"
        "3. Firewall is not blocking TCP"
    ),
    "重新扫描": "Rescan",
    "扫描中...": "Scanning...",
    "正在临时隐藏软件并扫描屏幕上的二维码...": "Temporarily hiding Colorink to scan screen for QR code...",
    "✓ 发现 CSP 服务器: {host}:{port}": "✓ Found CSP server: {host}:{port}",
    "已检测到「连接智能手机」窗口，等待二维码显示后重试...": "Detected \"Connect to smartphone\" dialog, retrying after QR renders...",
    "已检测到「连接智能手机」窗口，但未识别到二维码，请点击「重新扫描」": "Detected \"Connect to smartphone\" dialog, but QR code was not recognized — click \"Rescan\"",
    "未找到二维码 — 请确认 CSP 的\"连接智能手机\"窗口可见，\n或手动粘贴 URL 后点击\"连接\"": (
        "No QR code found — ensure CSP's \"Connect to smartphone\" dialog is visible,\n"
        "or paste the URL manually and click \"Connect\""
    ),
    "已检测到 CSP「连接智能手机」窗口，准备自动扫描...": "Detected CSP \"Connect to smartphone\" dialog, preparing auto-scan...",
    "✓ CSP 智能手机已连接": "✓ CSP Smartphone connected",
    "弹回时拦截外部点击（防止误画）": "Block outside clicks to prevent stray strokes",
    "点击面板外或在外部落笔时，面板立即弹回。松开鼠标或抬笔后，下一笔即可正常绘制。": (
        "Click or touch the pen down outside the panel to snap it back without drawing. "
        "Release the mouse button or lift the pen to draw the next stroke normally."
    ),
    "笔尖弹出面板 (CSP 模式)": "Pop-up Panels at Pen Tip (CSP Style)",
    "新建浮窗": "New floating window",
    "主窗口": "Main Window",
    "浮窗 · {title}": "Float · {title}",
    "在笔尖临时显示主窗口。再次按快捷键或点击窗口外，原本隐藏的窗口会重新隐藏，原本显示的窗口会返回原位。": (
        "Show the main window at the pen tip. Press again or click outside to hide it if it was hidden, or return it to its original position."
    ),
    "主窗口笔尖弹出": "Main Window Pen-Tip Pop-up",
    "标签切换": "Tab Switch",
    "笔尖弹出": "Pen-Tip Pop-up",
    "快捷键冲突": "Hotkey Conflict",
    "快捷键「{key}」已被「{owner}」占用。\n\n是否解绑「{owner}」并将此快捷键改绑到「{current}」？": (
        "Shortcut \"{key}\" is already assigned to \"{owner}\".\n\n"
        "Unbind \"{owner}\" and reassign it to \"{current}\"?"
    ),
    "当前功能": "Current Action",
    "替换绑定": "Replace Binding",
    "保留冲突": "Keep Conflict",
    "显示颜色对比": "Show color comparison",
    "调色时在当前色块右下露出上一色月牙用于对比；悬停显示 ↺，点击可切回上一色": (
        "Show a bottom-right crescent of the previous color while adjusting; hover for ↺ and click to revert"
    ),
    "太阳锁模式": "Sun lock mode",
    "裁剪色度条超色域区": "Clip out-of-gamut chroma",
    "开启时铺满当前可用色域；关闭时显示完整绝对范围与不可选灰区": (
        "Fill the reachable sRGB chroma range when on; "
        "show the full absolute range with a gray out-of-gamut region when off"
    ),
    "OKLCh 色图按实际色度显示 X 轴": "Use true numeric chroma on OKLCh X-axis",
    "开启后所有色相共用统一色度比例（有环与无环均生效）；关闭时按当前色相自动撑满": (
        "Share one fixed chroma-to-pixel scale across all hues in both ringed and ringless modes; "
        "auto-fit each hue to fill the view when off"
    ),
    "点亮太阳按钮后，换色相时尽量保持明暗和鲜艳程度不变。": (
        "Turn on the sun button to keep brightness and vividness steady as you change hue."
    ),
    "换色相时尽量保持明度和色度不变。": "Keep lightness and chroma as steady as possible when changing hue.",
    "换色相时保持亮度和饱和度不变。": "Keep value and saturation constant when changing hue.",
    "换色相时保持明度和饱和度不变。": "Keep lightness and saturation constant when changing hue.",
    "太阳锁{state}（{space}）": "Sun lock {state} ({space})",
    "已开启": "On",
    "已关闭": "Off",
    # ── PhotoCraft sync ──────────────────────────────────────────────────
    "已开启自动识别：在前台切换绘画软件时自动切换同步通道（支持 SAI2 / Photoshop / PhotoCraft / CLIP Studio Paint / UDM Paint，其中 CSP 优先使用手机模式）。若需指定具体软件的版本或高级选项，可临时切换到对应软件进行配置。": (
        "Auto-detect enabled: automatically switches sync channel when you switch foreground drawing apps "
        "(supports SAI2 / Photoshop / PhotoCraft / CLIP Studio Paint / UDM Paint; CSP prefers Companion mode). "
        "Switch temporarily to a specific app if you need to adjust its version or advanced options."
    ),
    "选择颜色同步到哪个绘画软件（支持自动识别前台软件 / CSP / SAI2 / UDM / Photoshop / PhotoCraft / 手机 Companion）": (
        "Choose which painting software to sync colors with "
        "(Auto-detect foreground / CSP / SAI2 / UDM / Photoshop / PhotoCraft / Companion)"
    ),
    "PhotoCraft 同步": "PhotoCraft Sync",
    "启用同步桥": "Enable Bridge",
    "重启 PhotoCraft": "Restart PhotoCraft",
    "关闭同步桥": "Disable Bridge",
    "启用并重启 PhotoCraft": "Enable & Restart PhotoCraft",
    "仅启用配置": "Enable Config Only",
    "稍后手动重启": "Restart Later",
    "PhotoCraft 已连接（控制协议{ver}）：前景 / 背景色双槽双向同步已启用。": (
        "PhotoCraft connected (control protocol{ver}): bidirectional foreground/background sync active."
    ),
    "检测到 PhotoCraft 本地控制通道，正在建立连接…": (
        "PhotoCraft local control channel detected, connecting…"
    ),
    "检测到 ArtCraft AI-MCP 已开启：请在 ArtCraft Launcher → 设置 → AI agents 中允许使用 Craft 应用（无需重启，约 2 秒内生效）。": (
        "ArtCraft AI-MCP flag is enabled: please turn on \"Let AI agents use Craft apps\" in "
        "ArtCraft Launcher → Settings → AI agents (no restart needed, takes effect within ~2s)."
    ),
    "PhotoCraft 已禁用外部控制（allowAgentControl=false）：点击下方「启用同步桥」恢复配置并重启 PhotoCraft 生效。": (
        "PhotoCraft has disabled external control (allowAgentControl=false): click \"Enable Bridge\" "
        "below and restart PhotoCraft to re-enable it."
    ),
    "已配置 PhotoCraft 本地控制通道，重启 PhotoCraft 后即可双向同步前景 / 背景色。": (
        "PhotoCraft local control channel configured; restart PhotoCraft to start bidirectional "
        "foreground/background color sync."
    ),
    "检测到 PhotoCraft 正在运行，尚未启用本地控制通道；点击下方「启用同步桥」一键配置并重启生效。": (
        "PhotoCraft is running without its local control channel enabled; click \"Enable Bridge\" "
        "below to configure and restart."
    ),
    "未检测到运行中的 PhotoCraft；已开启 ArtCraft AI-MCP，请在 ArtCraft Launcher 允许使用 Craft 应用并启动 PhotoCraft。": (
        "PhotoCraft is not running; ArtCraft AI-MCP is on — enable Craft apps in ArtCraft Launcher "
        "and launch PhotoCraft."
    ),
    "PhotoCraft 同步桥已就绪，启动 PhotoCraft 后将自动连接并同步前景 / 背景色。": (
        "PhotoCraft sync bridge is ready; launch PhotoCraft to connect and sync foreground/background colors automatically."
    ),
    "尚未启用 PhotoCraft 本地控制通道，点击下方「启用同步桥」一键配置（启动 PhotoCraft 后自动生效）。": (
        "PhotoCraft local control channel is not enabled yet; click \"Enable Bridge\" below "
        "(takes effect automatically next time PhotoCraft starts)."
    ),
    "PhotoCraft 控制通道未连接，请点击「重新检测」": (
        "PhotoCraft control channel not connected; click \"Re-detect\"."
    ),
    "写入 PhotoCraft 配置失败：{e}": "Failed to write PhotoCraft config: {e}",
    "修改 PhotoCraft 配置失败：{e}": "Failed to update PhotoCraft config: {e}",
    "未检测到运行中的 PhotoCraft 进程": "No running PhotoCraft process detected",
    "已为 PhotoCraft 配置本地控制通道，重启 PhotoCraft 后即可双向同步前景 / 背景色。\n\n重启时会先发送正常关闭请求，如有未保存的文档 PhotoCraft 会弹出保存提示。\n是否现在重启 PhotoCraft？": (
        "PhotoCraft local control channel is configured. Restart PhotoCraft to activate bidirectional "
        "foreground/background color sync.\n\nA graceful close request will be sent first so PhotoCraft "
        "can prompt you to save any unsaved documents.\nRestart PhotoCraft now?"
    ),
    "检测到 PhotoCraft 正在运行，但尚未启用本地控制通道（config.toml 中的 connectAgents）。\n\n是否由 Colorink 自动写入配置并重启 PhotoCraft，开启前景 / 背景色双向同步？\n（重启时会发送正常关闭请求，PhotoCraft 会提示保存未保存的文档。）": (
        "PhotoCraft is running, but its local control channel (connectAgents in config.toml) is not enabled yet.\n\n"
        "Let Colorink enable it and restart PhotoCraft for bidirectional foreground/background color sync?\n"
        "(A graceful close request will be sent so PhotoCraft prompts to save any unsaved work.)"
    ),
    "已为 PhotoCraft 启用本地控制通道，重启 PhotoCraft 后生效。\n\n重启时会先发送正常关闭请求，如有未保存的文档 PhotoCraft 会弹出保存提示。\n是否现在重启 PhotoCraft？": (
        "PhotoCraft local control channel enabled. Restart PhotoCraft for it to take effect.\n\n"
        "A graceful close request will be sent first so PhotoCraft prompts to save any unsaved documents.\n"
        "Restart PhotoCraft now?"
    ),
    "将关闭并重新启动 PhotoCraft：\n{path}\n\n重启时会先发送正常关闭请求（如有未保存文档会提示保存），是否继续？": (
        "PhotoCraft will be closed and restarted:\n{path}\n\n"
        "A graceful close request will be sent first (unsaved documents will prompt to save). Continue?"
    ),
    "PhotoCraft 尚未关闭（可能正在等待保存文档）。请保存并手动重启 PhotoCraft，配置已生效。": (
        "PhotoCraft has not closed yet (it may be waiting for you to save a document). "
        "Please save and restart PhotoCraft manually — the config change is already saved."
    ),
    "已关闭 PhotoCraft 本地控制通道配置（connectAgents = false）。\n\n如果 PhotoCraft 正在运行，重启 PhotoCraft 后将完全停止本地控制服务。": (
        "Disabled PhotoCraft local control channel config (connectAgents = false).\n\n"
        "If PhotoCraft is currently running, restart it to completely stop the local control server."
    ),
    "在 PhotoCraft 的 config.toml 中开启本地控制通道（connectAgents = true），重启 PhotoCraft 后生效": (
        "Enable PhotoCraft's local control channel (connectAgents = true) in config.toml; takes effect after restarting PhotoCraft"
    ),
    "重新检测 PhotoCraft 进程与本地控制通道连接状态": (
        "Re-detect the PhotoCraft process and local control channel connection status"
    ),
    "优雅关闭并重启 PhotoCraft（有未保存文档时会先提示保存），让本地控制通道生效": (
        "Gracefully close and restart PhotoCraft (prompts to save unsaved documents first) so the local control channel takes effect"
    ),
    "将 PhotoCraft 的 connectAgents 恢复为 false；如正在运行，重启 PhotoCraft 后停止控制服务": (
        "Revert PhotoCraft's connectAgents back to false; if running, restart PhotoCraft to stop the control server"
    ),
    # ── Color wheel reorganization & Eyedropper tab ──────────────────────
    "屏幕取色": "Eyedropper",
    "基础与布局": "Basics & layout",
    "隐藏外圈色环以放大取色切片，适合紧凑窗口": (
        "Hide the outer hue ring to enlarge the color slice for compact windows"
    ),
    "取色辅助": "Picking assists",
    "加宽前景色块": "Widen foreground swatch",
    "将前景色块加宽为长方形，方便对比取色前后的颜色": "Use a wider rectangle to compare the current and previous colors.",
    "前景色块最宽可达原来的两倍，背景色块和透明按钮大小不变": "Widen the foreground swatch up to twice its width. The background swatch and transparency button keep their size.",
    "模块标签栏": "Module tab bar",
    "点击选择顶部标签栏中的模块，至少保留一个。": "Choose the tabs to show. Keep at least one.",
    "点击选择顶部标签栏中的 LAB 模块，至少保留一个。": "Choose the LAB tabs to show. Keep at least one.",
    "至少保留一个模块；勾选后显示在取色区顶部标签栏": (
        "Keep at least one module checked; selected modules appear in the top tab bar"
    ),
    "默认采样范围": "Default sample size",
    "1×1（单像素）": "1×1 (single pixel)",
    "3×3（平均）": "3×3 (average)",
    "5×5（平均）": "5×5 (average)",
    "显示快捷操作提示": "Show shortcut hints",
    "取色时在屏幕左下角显示快捷键提示栏（取色中按 H 也可切换）": (
        "Show a shortcut hint bar in the bottom-left corner while picking (press H during picking to toggle)"
    ),
    "按下「全局取色」快捷键取色时生效，取色中也可直接滚轮调倍率或按 1/2/3 切换采样范围（快捷键可在「快捷键」页设置）": (
        "Applied when starting global color picking via hotkey; you can also scroll to adjust zoom or press 1/2/3 to change sample size while picking (configure the hotkey under Hotkeys)"
    ),
    "取色视窗快捷操作": "Eyedropper overlay shortcuts",
    "切换采样范围 1×1 / 3×3 / 5×5": "Switch sample size between 1×1 / 3×3 / 5×5",
    "Ctrl + 左键": "Ctrl + Left click",
    "连续取色（松开 Ctrl 退出）": "Pick multiple colors continuously (release Ctrl to exit)",
    "显示 / 隐藏左下角快捷操作提示": "Show / hide bottom-left shortcut hints",
    "右键 / Esc": "Right click / Esc",
    "取消并退出取色": "Cancel and exit picking",
    "设置全局屏幕取色时的默认像素采样范围（1×1 单像素或 3×3 / 5×5 区域平均）": (
        "Set the default pixel sampling area for global screen picking (1×1 single pixel or 3×3 / 5×5 average)"
    ),
    "开启后，全局屏幕取色时在屏幕左下角显示快捷操作提示栏": (
        "Show the shortcut hint overlay in the bottom-left corner during global screen picking"
    ),
    # ── Batch 2: swatch bar & picker visibility settings ─────────────────
    "前景/背景色条": "Foreground/background swatch bar",
    "取色区显示": "Picker visibility",
    "显示色轮": "Show color wheel",
    "在主窗口取色区显示色轮视图（关闭时保留已勾选的色轮模块记忆）": (
        "Show the color wheel in the main picker area (the checked wheel modules are remembered while it is off)"
    ),
    "显示 LAB / OKLab 视图": "Show LAB / OKLab view",
    "启用 LAB / OKLab 平面与明度条视图；仅关闭色轮时主窗口将直接停留在 LAB 视图": (
        "Enable the LAB / OKLab plane and lightness bar; with only the wheel off, the main window stays on the LAB view"
    ),
    "隐藏时同步作用于浮出/停靠面板": "Apply hiding to floating/docked panels",
    "关闭色轮或 LAB 时一并隐藏已浮出或停靠的对应面板（保留窗口位置与快捷键，重开后原位恢复）": (
        "Also hide the matching floating or docked panels when the wheel or LAB is turned off (window position and shortcuts are kept and restored in place when re-enabled)"
    ),
    "在取色区叠加前景/背景色块": "Overlay foreground/background swatches on the picker",
    "在色轮/LAB 画面角落或无色环顶栏显示前景/背景色块；可关闭后改用独立「前景/背景色条」面板自由摆放": (
        "Draw the foreground/background swatches in a corner of the wheel/LAB view or in a ringless top bar; turn this off to use the standalone Foreground/background swatch bar panel instead"
    ),
    "独立「前景/背景色条」面板可在「滑块 / 面板」页开启，自由停靠或浮出。": (
        "The standalone Foreground/background swatch bar can be enabled on the Sliders / Panels page and freely docked or floated."
    ),
    "显示独立前景/背景色条": "Show standalone foreground/background swatch bar",
    "作为独立面板显示前景/背景色、透明色、对比月牙、太阳锁与数值读数，支持自由拖拽停靠与浮出独立窗口": (
        "Show foreground/background colors, the transparent tile, compare crescent, Sun lock and numeric readout as a standalone panel that can be docked or floated in its own window"
    ),
    "LAB 视图与调和": "LAB view & harmony",
    "色彩滑块": "Color sliders",
    "排布模式": "Arrangement",
    "用标签切换滑块组": "Stack slider groups in tabs",
    "每次只显示一组滑块，节省垂直空间。": "Show one slider group at a time to save space.",
    "将多个色彩空间的滑块组转为 Tab 标签页叠放显示，节省垂直空间": (
        "Switch between slider groups using tabs to save vertical space."
    ),
    "独立窗口": "Floating windows",
    "浮出的面板：无": "No floating panels",
    "浮出的面板：": "Floating panels: ",
    "全部收回": "Dock all",
    "把所有浮出的面板收回主窗口 —— 拖到屏幕外找不着时用这个": (
        "Return all floating panels to the main window, including panels outside the screen."
    ),
    "间距": "Spacing",
    "同组滑块间距": "Between sliders",
    "面板间距": "Panel spacing",
    "已单独放置，移回主取色区后可选。": "Placed separately. Return it to the main picker to use it here.",
    "本次编辑": "Current edit",
    "复位到编辑前": "Reset to before edit",
    "恢复到进入编辑工作区之前的布局与设置（保留编辑模式，可撤销）": (
        "Restore the layout and settings from before entering edit mode (stays in edit mode, undoable)"
    ),
    # ── Backup restore & sync compatibility ──
    "升级前配置备份": "Pre-upgrade settings backup",
    "检测到升级新版工作区前的自动备份，可一键回退": (
        "An automatic backup taken before the workspace upgrade is available"
    ),
    "恢复工作区备份": "Restore workspace backup",
    "将配置恢复到升级新版工作区前的自动备份（恢复前会保留当前配置到 before-restore 目录）": (
        "Restore settings from the automatic pre-workspace backup (current settings are copied to before-restore)"
    ),
    "确定要将配置恢复到升级新版工作区前的备份吗？当前配置会另存到 before-restore 目录，重启 Colorink 后生效。": (
        "Restore settings from the backup created before upgrading to the new workspace? "
        "Your current settings will be saved to before-restore, and changes take effect after restart."
    ),
    "已恢复升级前配置备份，请重启 Colorink 使更改生效。重启前的更改不会保存。": (
        "Pre-upgrade backup restored. Restart Colorink to apply it. Changes made before restarting will not be saved."
    ),
    "恢复备份失败：{detail}": "Failed to restore backup: {detail}",
    "已验证：CSP v1.x – v5.x（手机 Companion 协议，推荐）": (
        "Verified: CSP v1.x – v5.x (Companion phone protocol, recommended)"
    ),
    "已验证：CSP 4.x / 5.0（内存同步；5.1+ 建议切换手机模式）": (
        "Verified: CSP 4.x / 5.0 (memory sync; Companion mode recommended for 5.1+)"
    ),
    "已验证：Photoshop CC / 2020 – 2026（用户级 CEP 桥 + ActionManager）": (
        "Verified: Photoshop CC / 2020 – 2026 (user-level CEP bridge + ActionManager)"
    ),
    "已验证：PhotoCraft（photocraft-control-v1 本机回环协议）": (
        "Verified: PhotoCraft (photocraft-control-v1 local loopback protocol)"
    ),
    "已验证：PaintTool SAI 2（32/64 位，含 2026.09.21 构建）": (
        "Verified: PaintTool SAI 2 (32/64-bit, including 2026.09.21 build)"
    ),
    "已验证：优动漫 PAINT 2.x – 4.x Pro / EX（动态解析）": (
        "Verified: UDM Paint 2.x – 4.x Pro / EX (dynamic resolution)"
    ),
    # ── Phase 1: picker overlay, readout input, mixer & harmony menus ──
    "滚轮": "Wheel",
    "调节放大倍率 (2×–20×)": "Adjust zoom (2×–20×)",
    "采样半径 1×1 / 3×3 / 5×5": "Sample radius 1×1 / 3×3 / 5×5",
    "循环切换采样半径": "Cycle sample radius",
    "左键": "Left click",
    "连取颜色（松开 Ctrl 退出）": "Multi-pick (release Ctrl to exit)",
    "按住冻结采样位置": "Hold to freeze sample position",
    "按住慢速精细移动": "Hold for slow precision move",
    "按住进入慢速精细移动": "Hold for slow precision movement",
    "冻结 / 解冻采样画面": "Toggle freeze / unfreeze sample view",
    "冻结 / 解冻屏幕画面": "Freeze / unfreeze screen frame",
    "按住锁定水平 / 垂直": "Hold to lock X / Y axis",
    "按住隐藏准星": "Hold to hide reticle",
    "方向键": "Arrows",
    "微移采样位置 (1px)": "Nudge sample position (1px)",
    "复制当前 HEX 色值": "Copy current HEX",
    "切换取入前景 / 背景槽": "Toggle FG / BG target slot",
    "显示 / 隐藏此提示": "Show / hide this hint",
    "右键": "Right click",
    "退出取色": "Exit picker",
    "冻结中": "Frozen",
    "画面冻结": "Frame frozen",
    "精细模式": "Precision",
    "水平锁定": "Lock X",
    "垂直锁定": "Lock Y",
    "隐藏准星": "No reticle",
    "连取中": "Multi-pick",
    "已复制": "Copied",
    "粘贴色值: {value}": "Paste color: {value}",
    "输入色值…": "Enter color…",
    "输入 HEX / RGB / HSV / HSL / LAB / OKLab / OKLCh": "HEX / RGB / HSV / HSL / LAB / OKLab / OKLCh",
    "交换左右端点": "Swap endpoints",
    "用前景 / 背景色填充": "Fill with FG / BG",
    "将此行色阶保存到颜色组": "Save ramp to color group",
    "重置此行": "Reset row",
    "混色色阶": "Mixer ramp",
    "将当前和弦保存为颜色组": "Save harmony to color group",
    "发送到中间色混色器": "Send to color mixer",
    "和弦配色": "Harmony palette",
    "界面动效": "UI animations",
    "标准": "Standard",
    "极速": "Fast",
    "无动效": "Off",
    "控制面板切换、弹出、自动显隐和状态反馈脉冲的动画速度；选「无动效」可禁用所有界面动效": "Adjust animation speed for panel switching, pop-ups, auto show/hide, and feedback pulses; select Off to disable all UI animations",
    "3 阶明度分层": "Value Posterize (3-step)",
    "5 阶明度分层": "Value Posterize (5-step)",
    "7 阶明度分层": "Value Posterize (7-step)",
    "饱和度热力图 (Chroma)": "Chroma Heatmap",
    "色盲模拟 · 红色盲 (Protan)": "CVD Simulation · Protanopia",
    "色盲模拟 · 绿色盲 (Deutan)": "CVD Simulation · Deuteranopia",
    "色盲模拟 · 蓝色盲 (Tritan)": "CVD Simulation · Tritanopia",
    "实时水平镜像": "Live Horizontal Mirror",
    "笔尖检视快选盘": "Pen-tip inspection quick picker",
    "在光标/笔尖处弹出无焦点检视滤镜快选盘，按分组一点直达任意检视模式并自动收起": "Open a non-activating grouped inspection filter picker at the cursor to jump directly to any mode and auto-close",
    "全屏默认模式": "Fullscreen default mode",
    "区域默认模式": "Region default mode",
    "设置开启区域检视滤镜时默认进入的模式，与全屏默认模式相互独立": "Default filter mode used when opening the region inspection filter, independent of fullscreen mode",
    "打开检视快选盘...": "Open inspection quick picker...",
    "全屏": "Fullscreen",
    "区域": "Region",
    "关闭滤镜": "Turn off",
    "明度灰度": "Value",
    "色彩检视": "Color",
    "构图检视": "Compose",
    "OKLCh 灰度": "OKLCh Gray",
    "Luma 灰度": "Luma Gray",
    "3 阶明度": "3-Step",
    "5 阶明度": "5-Step",
    "7 阶明度": "7-Step",
    "饱和度热力图": "Chroma Map",
    "红色盲": "Protan",
    "绿色盲": "Deutan",
    "蓝色盲": "Tritan",
    "水平镜像": "Mirror H",
    "仅 DComp 显存直通支持": "Requires DComp backend",
    "右键可设为当前范围默认模式": "Right-click to set as default for the active scope",
    "模式：{mode} · 伪全屏覆盖所选屏幕 · 快捷键：{key}": "Mode: {mode} · Pseudo-fullscreen on selected screen · Hotkey: {key}",
    "模式：{mode} · 无边框穿透窗口 ({scope}) · 快捷键：{key}": "Mode: {mode} · Click-through overlay ({scope}) · Hotkey: {key}",
    "OKLCh / Luma 为灰度模式；明度分层、饱和度热力图、色盲模拟与水平镜像仅 DComp 后端支持": "OKLCh and Luma are grayscale modes; Posterize, Chroma Heatmap, CVD simulation, and Mirror require the DComp backend",
    "DComp 显存直通提供零拷贝低延迟的 OKLCh / Luma 灰度与明度分层、饱和度热力图、色盲模拟、实时水平镜像；配置局部区域后将按桌面坐标跨屏生效。": "DComp GPU pass-through provides low-latency OKLCh/Luma grayscale, value posterize, chroma heatmap, CVD simulation, and horizontal mirror across monitors and custom regions.",
    "当前检视滤镜模式仅支持 DComp 显存直通后端，Windows Magnifier 仅支持 Luma 灰度。": "This inspection filter mode requires the DComp backend; Windows Magnifier only supports Luma grayscale.",
    "暖光冷影": "Warm light / cool shadow",
    "冷光暖影": "Cool light / warm shadow",
    "纯明暗（无色相偏移）": "Neutral (no hue shift)",
    "自定义角度": "Custom angle",
    "左键取色 · 双击重设基准色 · 右键切换预设或锁定": "Click to pick · Double-click to re-anchor · Right-click for presets or lock",
    "色相偏移预设": "Hue-shift preset",
    "色阶数量": "Ramp steps",
    "色相偏移角度": "Hue-shift angle",
    "锁定基准色": "Lock anchor color",
    "存为颜色组": "Save as color group",
    "发送两端到中间色": "Send endpoints to mixer",
    "明暗色阶": "Shading ramp",
    "调色盘": "Mixing pad",
    "调色盘配色": "Mixing pad palette",
    "颜料混色 (Pigment)": "Pigment (subtractive)",
    "点击四角填入前景色 · 拖动调色区混色 · 右键切换模式": "Click corners to fill FG · Drag pad to mix · Right-click for modes",
    "左键填入当前前景色": "Click to fill with active foreground color",
    "阶梯网格模式": "Stepped grid mode",
    "关闭时为连续平滑混色；开启后按网格阶梯分段": "Smooth continuous mixing when off; stepped grid cells when on",
    "网格阶梯数": "Grid steps",
    "重置四角默认配色": "Reset default corners",
    "从图片 / 剪贴板提取色板": "Extract palette from image / clipboard",
    "从图片 / 剪贴板提取色板…": "Extract palette from image / clipboard…",
    "从图片 / 剪贴板提取色板...": "Extract palette from image / clipboard...",
    "打开图片…": "Open image…",
    "打开图片": "Open image",
    "粘贴剪贴板图片": "Paste clipboard image",
    "色数": "Colors",
    "排序": "Sort",
    "按占比": "By weight",
    "按明度": "By lightness",
    "按色相": "By hue",
    "拖入图片文件、点击打开图片，或按 Ctrl+V 粘贴剪贴板图片": "Drop an image file, click Open image, or press Ctrl+V to paste from clipboard",
    "创建为颜色组": "Create color group",
    "填入中间色": "Send to mixer",
    "提取色板": "Extracted palette",
    "未读取到有效图片": "No valid image loaded",
    "无法打开该图片文件": "Could not open image file",
    "剪贴板色板": "Clipboard palette",
    "剪贴板中没有图片": "No image found in clipboard",
    "拖入色板": "Dropped palette",
    "撤销颜色编辑": "Undo color edit",
    "重做颜色编辑": "Redo color edit",
    "选择两端颜色的插值混色空间（sRGB / OKLab / LAB / OKLCh / 颜料混色）": "Choose interpolation color space (sRGB / OKLab / LAB / OKLCh / Pigment)",
    "不再自动弹出此提示（可在「设置 → 同步」中重新开启）": "Don't show this prompt automatically (can be re-enabled in Settings → Sync)",
    "自动弹出 CSP 手机连接向导": "Automatically prompt CSP Companion setup",
    "关闭后，启动软件或 CSP 手机连接断开时不再自动弹出连接向导；需要时仍可在此页面手动点击连接。": "When disabled, Colorink will not automatically pop up the setup or reconnect wizard on startup or disconnect; you can still connect manually here.",
    "忘记配对": "Forget Pairing",
    "清除已保存的 CSP 智能手机配对记录并断开连接": "Clear the saved CSP Companion pairing and disconnect",
    "连接 CSP 智能手机": "Connect CSP Smartphone",
    "重新连接 CSP 智能手机": "Reconnect CSP Smartphone",
}


def _win32_ui_lang_id() -> int | None:
    """Query Windows UI language ID without mutating process LC_ALL."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetUserDefaultUILanguage.argtypes = ()
        k32.GetUserDefaultUILanguage.restype = ctypes.c_uint16
        return int(k32.GetUserDefaultUILanguage())
    except Exception:
        return None


def _detect_language() -> str:
    """Detect a catalog language without mutating process-global LC_ALL."""
    lang_id = _win32_ui_lang_id()
    if lang_id is not None:
        primary = lang_id & 0x3FF
        if primary == 0x09:  # LANG_ENGLISH
            return LANG_EN
        if primary == 0x04:  # LANG_CHINESE
            return LANG_ZH
    try:
        lang, _enc = locale.getlocale()
    except Exception:
        lang = None
    if not lang:
        lang = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or ""
    if lang and lang.lower().startswith("en"):
        return LANG_EN
    return LANG_ZH


def resolve_language(config_value: str | None) -> str:
    """Map a config ``language`` value to a catalog code.

    Accepts ``"zh"`` / ``"en"`` directly; anything else (including ``"auto"``
    or ``None``) falls back to system-locale detection.
    """
    if config_value in (LANG_ZH, LANG_EN):
        return config_value
    return _detect_language()


def set_language(lang: str) -> None:
    """Set the active language and notify listeners on change."""
    global _current_language
    lang = lang if lang in (LANG_ZH, LANG_EN) else DEFAULT_LANGUAGE
    if _current_language == lang:
        return
    _current_language = lang
    for callback in list(_listeners):
        try:
            callback()
        except Exception:
            pass


def get_language() -> str:
    """Return the active language code, resolving auto on first use."""
    global _current_language
    if _current_language is None:
        _current_language = _detect_language()
    return _current_language


def add_language_listener(callback) -> None:
    """Register a zero-arg callback invoked after the language changes."""
    if callback not in _listeners:
        _listeners.append(callback)


def remove_language_listener(callback) -> None:
    """Unregister a previously registered language listener (idempotent)."""
    try:
        _listeners.remove(callback)
    except ValueError:
        pass


def tr(text: str, **kwargs) -> str:
    """Translate *text* into the active language.

    Chinese source text is the key; when the active language is English and a
    translation exists, it is returned, otherwise the source text is returned
    unchanged. ``{name}`` placeholders are formatted from ``kwargs`` (missing
    keys are left untouched rather than raising).
    """
    if get_language() == LANG_EN:
        result = _EN.get(text, text)
    else:
        result = text
    if kwargs:
        try:
            return result.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            return result
    return result
