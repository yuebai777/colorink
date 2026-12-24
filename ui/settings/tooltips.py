"""Hover-tooltip catalog for the settings sidebar.

This module centralizes the Chinese source strings for settings controls
that previously had no tooltip, so the main widget wire-up stays readable and
every tooltip goes through ``i18n.tr`` (English catalog lives in core/i18n.py).

``apply_settings_tooltips(sidebar)`` is called at the end of
``SettingsSidebar.init_ui`` — the same place that rebuilds the UI on
language change — so tooltips are re-applied on every retranslate.
"""

from core import i18n

_SETTINGS_TOOLTIPS: dict[str, str] = {
    # ── Hotkeys page ────────────────────────────────────────────────────
    "btn_pick": "设置全局取色快捷键；按快捷键后在屏幕任意位置取色",
    "btn_hide": "显示或隐藏窗口；勾选下方「重新显示时移到鼠标位置」后，隐藏再按即可在鼠标处显示",
    "btn_follow": "无论窗口当前是否已显示，按一次直接移到鼠标或笔尖位置（无需先隐藏），并开启「重新显示时移到鼠标位置」",
    "cb_follow_mouse": "勾选后，按「显示 / 隐藏窗口」或从托盘恢复窗口时，自动移到鼠标位置",
    "cb_zone_filter": "勾选后，绑定到鼠标按键的全局热键在任务栏、托盘图标及系统弹出菜单上"
                      "不会触发，让系统原生右键菜单正常弹出；键盘热键不受影响",
    "btn_grayscale": "设置开关全屏灰度滤镜的快捷键",
    "btn_region_grayscale": "设置开关窗口/区域灰度滤镜的快捷键（默认最大化无边框窗口，支持框选局部灰度区域）",
    "btn_inspection_picker": "在光标/笔尖处弹出无焦点检视滤镜快选盘，按分组一点直达任意检视模式并自动收起",
    "btn_lab_toggle": "鼠标悬停在有标签页的色轮/LAB区域或滑条分组上时，按此键/鼠标键切换到下一个标签页（循环切换）；"
                      "支持键盘、鼠标按键或数位板笔按键；无需激活 Colorink 窗口",
    "btn_lab_local": "翻转指针所在的整组模块。指向主窗口中未分组的取色区时，切换色轮和 LAB 视图。无需聚焦窗口。",
    "btn_lab_global": "无论指针在哪里，都只切换主窗口的色轮和 LAB 视图。",
    "btn_wheel_tab_global": "任意位置全局切换主色轮/LAB标签页，并同步勾选「跟随全局色轮标签快捷键」的浮窗；无需聚焦本窗口",
    "btn_slider_tab_global": "任意位置全局切换主窗口滑条/面板标签页，并同步勾选「跟随全局滑条标签快捷键」的浮窗；无需聚焦本窗口",
    "btn_title_bar": "隐藏后按住 Alt 用左键拖动主窗口，可通过快捷键或托盘恢复标题栏",
    "cb_popup_block_click": "点击面板外或在外部落笔时，面板立即弹回。松开鼠标或抬笔后，下一笔即可正常绘制。",
    "btn_popup_main": "在笔尖临时显示主窗口。再次按快捷键或点击窗口外，原本隐藏的窗口会重新隐藏，原本显示的窗口会返回原位。",
    "btn_select_grayscale_region": "在屏幕上拖拽框选一个或多个灰度区域；支持拖动边框调整、删除与多区管理",
    "btn_reset_grayscale_region": "清空所有自定义区域，将区域灰度滤镜重置为默认最大化无边框窗口",
    "btn_toggle_fullscreen_grayscale": "立即开启或关闭全屏灰度滤镜",
    "btn_toggle_region_grayscale": "立即开启或关闭区域灰度滤镜",
    # ── Interface page ──────────────────────────────────────────────────
    "combo_theme": "选择界面主题：自动匹配绘画软件、屏幕取色或固定灰/白/黑",
    "combo_slider_style": "选择色彩滑块的外观样式",
    "combo_border_style": "选择窗口边框、分组框与数值框的外观样式；「跟随滑块样式」会自动匹配当前滑块主题",
    "btn_font_dec": "减小界面字体大小",
    "btn_font_inc": "增大界面字体大小",
    "zoom_slider": "拖动调整整个窗口的缩放比例（松开后生效）",
    "combo_animation_mode": "控制面板切换、弹出、自动显隐和状态反馈脉冲的动画速度；选「无动效」可禁用所有界面动效",
    "opacity_slider": "拖动调整窗口背景与边框的不透明度（0% = 完全透明，"
                      "100% = 完全不透明），拖动时实时预览；0% 时窗口仍可拖动、"
                      "点击不会穿透到画布；滑块、色轮与色块始终保持不透明",
    "cb_taskbar_icon": "在任务栏显示 Colorink 图标；关闭后只保留托盘图标",
    "cb_show_window_border": "关闭后隐藏主窗口与浮窗外边框；隐藏标题栏时顶部也不会保留边框",
    "cb_lock_size": "锁定后窗口不能手动缩放",
    "cb_hide_on_menu": "开启后，在 CSP 等绘画软件点开顶部下拉菜单、右键菜单或下拉列表时自动隐藏色环与浮窗，避免遮挡菜单项",
    # ── Eyedropper page ─────────────────────────────────────────────────
    "btn_zoom_dec": "减小取色放大镜倍率",
    "btn_zoom_inc": "增大取色放大镜倍率",
    "combo_picker_sample_size": "设置全局屏幕取色时的默认像素采样范围（1×1 单像素或 3×3 / 5×5 区域平均）",
    "cb_picker_shortcuts_hint": "开启后，全局屏幕取色时在屏幕左下角显示快捷操作提示栏",
    # ── Sync page ────────────────────────────────────────────────────────
    "combo_software": "选择颜色同步到哪个绘画软件（支持自动识别前台软件 / CSP / SAI2 / UDM / Photoshop / PhotoCraft / 手机 Companion）",
    "combo_udm": "选择 UDM 版本；自动检测失败时可手动指定",
    "combo_ps": "选择 Photoshop 版本；自动检测失败时可手动指定",
    "btn_companion_reconnect": "重新连接手机 Companion 模式；未保存会话时按钮会改为「连接智能手机」",
    "btn_companion_disconnect": "断开当前手机 Companion 连接",
    "btn_ps_bridge_recheck": "重新检测 Photoshop 实例和同步桥状态",
    "btn_ps_bridge_restart": "确认并重启 Photoshop，让已部署的同步桥生效",
    "btn_pc_bridge_enable": "在 PhotoCraft 的 config.toml 中开启本地控制通道（connectAgents = true），重启 PhotoCraft 后生效",
    "btn_pc_bridge_recheck": "重新检测 PhotoCraft 进程与本地控制通道连接状态",
    "btn_pc_bridge_restart": "优雅关闭并重启 PhotoCraft（有未保存文档时会先提示保存），让本地控制通道生效",
    "btn_pc_bridge_disable": "将 PhotoCraft 的 connectAgents 恢复为 false；如正在运行，重启 PhotoCraft 后停止控制服务",
    # ── About page ───────────────────────────────────────────────────────
    "btn_check_update": "检查 GitHub 上是否有新版本",
    "btn_about_author": "查看作者信息和项目主页",
    "btn_view_source": "打开 GitHub 上的项目源码仓库",
    "btn_sponsors": "查看支持过 Colorink 的赞助者名单",
    "cb_check_updates": "启动后自动在后台检查更新（结果通过托盘通知显示）",
}

_WORKSPACE_TOOLTIPS: dict[str, str] = {
    "combo_pos": "选择前景/背景色块在窗口中的显示位置",
    "cb_history_record_on_stroke": "开启后像 SAI2 一样，调色、吸色或浏览历史色块不会立即写入历史，直到在画布上真正画下一笔才记录该颜色",
    "combo_history_cols": "颜色历史网格的列数",
    "combo_history_rows": "颜色历史网格的行数",
    "combo_color_groups_cols": "颜色组网格每行显示的色块列数（3 ~ 24）",
    "spin_color_groups_rows": "颜色组固定可见行数（1 ~ 48），超出时在面板内滚动以避免布局跳动",
    "cb_color_groups_allow_duplicates": "开启后允许同一颜色组内重复存入相同颜色",
    "slider_mixer_rows": "拖动或使用右侧数字框调整中间色混色条行数（1 ~ 20 行）",
    "spin_mixer_rows": "输入或调整中间色混色条行数（1 ~ 20 行）",
    "slider_mixer_height": "拖动或使用右侧数字框调整单条混色条的高度/粗细（12 ~ 28 px）",
    "spin_mixer_height": "输入或调整单条混色条的高度/粗细（12 ~ 28 px）",
    "slider_mixer_spacing": "拖动或使用右侧数字框调整相邻混色条之间的间距（0 ~ 16 px）",
    "spin_mixer_spacing": "输入或调整相邻混色条之间的间距（0 ~ 16 px）",
    "combo_mixer_space": "选择两端颜色的插值混色空间（sRGB / OKLab / LAB / OKLCh / 颜料混色）",
    "cb_mixer_stepped": "关闭时为连续平滑渐变；开启后按设定阶梯数分段显示",
    "slider_mixer_steps": "拖动或使用右侧数字框调整渐变阶梯数（2 ~ 32 阶）",
    "spin_mixer_steps": "输入或调整渐变阶梯数（2 ~ 32 阶）",
    "combo_lab_shape": "LAB 色彩平面的显示形状：方形或圆形",
    "combo_lab_harmony": "选择 LAB 视图的调和模式（互补 / 近似 / 三等分等）",
    "cb_flip_wheel": "水平镜像色环（颜色排列左右翻转）",
    "combo_sv_lock_space": "点亮太阳按钮后，换色相时尽量保持明暗和鲜艳程度不变。",
    "btn_scroll_dec": "减小滑块滚轮步长（每次滚动改变的值）",
    "btn_scroll_inc": "增大滑块滚轮步长（每次滚动改变的值）",
    "btn_same_dec": "减小同一色彩空间内滑块之间的间距",
    "btn_same_inc": "增大同一色彩空间内滑块之间的间距",
    "btn_diff_dec": "减小不同色彩空间滑块之间的间距",
    "btn_diff_inc": "增大不同色彩空间滑块之间的间距",
}


def apply_settings_tooltips(sidebar, catalog=_SETTINGS_TOOLTIPS) -> None:
    """Apply the static tooltip catalog to the settings sidebar.

    Only touches attributes listed in the supplied catalog; existing
    (often dynamic) tooltips such as combo item tips or status labels are
    left untouched.
    """
    for attr, tip in catalog.items():
        widget = getattr(sidebar, attr, None)
        if widget is None:
            continue
        try:
            widget.setToolTip(i18n.tr(tip))
        except Exception:
            pass
