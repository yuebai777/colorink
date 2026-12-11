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
    "btn_hide": "设置显示/隐藏悬浮面板的快捷键",
    "btn_follow": "设置「跟随鼠标」快捷键；按下后立即将窗口移动（并显示）到当前光标位置",
    "cb_follow_mouse": "启用后，通过快捷键或托盘重新显示窗口时会自动移动到当前光标位置；按「跟随鼠标」快捷键也会立即生效",
    "cb_zone_filter": "勾选后，绑定到鼠标按键的全局热键在任务栏、托盘图标及系统弹出菜单上"
                      "不会触发，让系统原生右键菜单正常弹出；键盘热键不受影响",
    "btn_grayscale": "设置开关全屏灰度滤镜的快捷键",
    "btn_region_grayscale": "设置开关窗口/区域灰度滤镜的快捷键（默认最大化无边框窗口，支持框选局部灰度区域）",
    "btn_lab_toggle": "鼠标悬停在有标签页的色轮/LAB区域或滑条分组上时，按此键/鼠标键切换到下一个标签页（循环切换）；"
                      "支持键盘、鼠标按键或数位板笔按键；无需聚焦本窗口，无焦点取色模式下也可用",
    "btn_lab_local": "鼠标悬停在色轮、LAB 视图或浮出轮盘区域时，按此键/鼠标键切换色轮与 LAB 视图；"
                     "支持键盘、鼠标按键或数位板笔按键（建议侧键/中键，左键会与取色操作冲突）；"
                     "无需聚焦本窗口，无焦点取色模式下也可用",
    "btn_lab_global": "任意位置全局切换色轮/LAB视图，无需聚焦本窗口；"
                      "支持键盘或鼠标按键（鼠标按键作为全局快捷键时不拦截点击，画画软件仍会收到）",
    "btn_wheel_tab_global": "任意位置全局切换主色轮/LAB标签页，并同步勾选「跟随全局色轮标签快捷键」的浮窗；无需聚焦本窗口",
    "btn_slider_tab_global": "任意位置全局切换主窗口滑条/面板标签页，并同步勾选「跟随全局滑条标签快捷键」的浮窗；无需聚焦本窗口",
    "btn_title_bar": "显示或隐藏标题栏（设置/最小化/关闭按钮那一栏）；隐藏后顶部边框与四周一致",
    "btn_popup_main": "CSP 式笔尖弹出：按下后将主窗口居中弹出到当前笔尖位置；取色后再次按快捷键或点击窗口外区域瞬间弹回原位",
    "btn_pick_none": "解绑「全局取色」快捷键（设为「无」），让该键位不再被占用",
    "btn_hide_none": "解绑「隐藏窗口」快捷键（设为「无」），让该键位不再被占用",
    "btn_follow_none": "解绑「跟随鼠标」快捷键（设为「无」），让该键位不再被占用",
    "btn_grayscale_none": "解绑「灰度滤镜」快捷键（设为「无」），让该键位不再被占用",
    "btn_region_grayscale_none": "解绑「区域灰度滤镜」快捷键（设为「无」），让该键位不再被占用",
    "btn_lab_toggle_none": "解绑「切换标签页（色轮/滑条）」快捷键（设为「无」），让该键位不再被占用",
    "btn_lab_local_none": "解绑「LAB 切换（色轮区）」快捷键（设为「无」），让该键位不再被占用",
    "btn_lab_global_none": "解绑「LAB 切换（全局）」快捷键（设为「无」），让该键位不再被占用",
    "btn_wheel_tab_global_none": "解绑「切换色轮标签（全局）」快捷键（设为「无」），让该键位不再被占用",
    "btn_slider_tab_global_none": "解绑「切换滑条标签（全局）」快捷键（设为「无」），让该键位不再被占用",
    "btn_title_bar_none": "解绑「标题栏显示/隐藏」快捷键（设为「无」），让该键位不再被占用",
    "btn_popup_main_none": "解绑「主窗口笔尖弹出」快捷键（设为「无」），让该键位不再被占用",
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
    # ── Picker page ─────────────────────────────────────────────────────
    "combo_pos": "选择前景/背景色块在窗口中的显示位置",
    "combo_module": "切换色轮使用的色彩空间模块（HSV / VHSV / HLS / RGB / LCH）",
    "cb_history": "显示/隐藏颜色历史区域",
    "cb_history_record_on_stroke": "开启后像 SAI2 一样，调色、吸色或浏览历史色块不会立即写入历史，直到在画布上真正画下一笔才记录该颜色",
    "combo_history_cols": "颜色历史网格的列数",
    "combo_history_rows": "颜色历史网格的行数",
    "cb_mixer": "显示/隐藏中间色混色条区域",
    "slider_mixer_rows": "拖动或使用右侧数字框调整中间色混色条行数（1 ~ 20 行）",
    "spin_mixer_rows": "输入或调整中间色混色条行数（1 ~ 20 行）",
    "slider_mixer_height": "拖动或使用右侧数字框调整单条混色条的高度/粗细（12 ~ 28 px）",
    "spin_mixer_height": "输入或调整单条混色条的高度/粗细（12 ~ 28 px）",
    "slider_mixer_spacing": "拖动或使用右侧数字框调整相邻混色条之间的间距（0 ~ 16 px）",
    "spin_mixer_spacing": "输入或调整相邻混色条之间的间距（0 ~ 16 px）",
    "combo_mixer_space": "选择两端颜色的插值混色空间（sRGB / OKLab / LAB / OKLCh）",
    "cb_mixer_stepped": "关闭时为连续平滑渐变；开启后按设定阶梯数分段显示",
    "slider_mixer_steps": "拖动或使用右侧数字框调整渐变阶梯数（2 ~ 32 阶）",
    "spin_mixer_steps": "输入或调整渐变阶梯数（2 ~ 32 阶）",
    "combo_viz_mode": "切换 LAB 视图的色彩空间：LAB 或 OKLab（更接近人眼感知）",
    "combo_lab_shape": "LAB 色彩平面的显示形状：方形或圆形",
    "combo_lab_harmony": "选择 LAB 视图的调和模式（互补 / 近似 / 三等分等）",
    "cb_show_lab_lightness": "显示/隐藏 LAB 区域的亮度滑块",
    "cb_flip_wheel": "水平镜像色环（颜色排列左右翻转）",
    "cb_show_color_readout": "在色轮与 LAB 视图显示当前颜色数值（点击可切换 RGB / HSV / HLS / LAB / OKLab / OKLCh / HEX）",
    "cb_show_color_compare": "调色时在当前色块右下露出上一色月牙用于对比；悬停显示 ↺，点击可切回上一色",
    "cb_show_sv_lock_btn": "在透明色块旁（无环模式下在控制栏）显示太阳锁定按钮",
    "combo_sv_lock_space": "选择开启太阳锁定时保持明度与饱和度不变的色彩空间（OKLCh / CIE LCh / HSV / VHSV / HSL）",
    "btn_scroll_dec": "减小滑块滚轮步长（每次滚动改变的值）",
    "btn_scroll_inc": "增大滑块滚轮步长（每次滚动改变的值）",
    "btn_same_dec": "减小同一色彩空间内滑块之间的间距",
    "btn_same_inc": "增大同一色彩空间内滑块之间的间距",
    "btn_diff_dec": "减小不同色彩空间滑块之间的间距",
    "btn_diff_inc": "增大不同色彩空间滑块之间的间距",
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

# Slider-show checkboxes are built in a loop and stored in ``slider_rows``,
# so they are not reachable by a single attribute name in the catalog above.
SLIDER_SHOW_TIPS: dict[str, str] = {
    "RGB": "显示/隐藏 RGB 滑块",
    "HSV": "显示/隐藏 HSV 滑块",
    "VHSV": "显示/隐藏 VHSV 滑块",
    "HSL": "显示/隐藏 HLS 滑块",
    "LAB": "显示/隐藏 LAB 滑块",
    "OKLab": "显示/隐藏 OKLab 滑块",
    "OKLCh": "显示/隐藏 OKLCh 滑块",
}


def apply_settings_tooltips(sidebar) -> None:
    """Apply the static tooltip catalog to the settings sidebar.

    Only touches attributes listed in ``_SETTINGS_TOOLTIPS``; existing
    (often dynamic) tooltips such as combo item tips or status labels are
    left untouched.
    """
    for attr, tip in _SETTINGS_TOOLTIPS.items():
        widget = getattr(sidebar, attr, None)
        if widget is None:
            continue
        try:
            widget.setToolTip(i18n.tr(tip))
        except Exception:
            pass
