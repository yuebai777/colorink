# 工作区布局维护指南

以「主窗已有 HSV，把 RGB 加在右边」为例：HSV 是主取色槽的当前页，`wheel.rgb` 是一个独立的右侧面板。右侧的 RGB 不再出现在可切换标签中；把它拖回主色轮中央或标签栏即可重新共用主槽。主窗顶部标签栏中的所有色轮页（`choices`）都会在模块库中显示为已添加（`layout.main`），点击卡片即在标签栏中加入或移除该页；并排摆放使用拖放。切到 LAB 或暂时隐藏模块，不等于释放它。**不要用 `isVisible()`、当前 Qt 父对象或标签数量推断模块归属。**

## 从哪里改

| 需求 | 负责规则的文件 | Qt 接入点 |
| --- | --- | --- |
| 色轮顺序、候选标签、滑块色彩空间 | `core/color_modules.py` | `ui/window/module_defs.py` 保留旧名称 |
| 卡片、分组、标题、翻面成员 ID | `registry.py` 中的 `WORKSPACE_MODULES`、`library_ids()`、`face_ids()` | `ui/workspace_library.py`、`ui/workspace_flips.py` |
| 翻面按钮的显示条件与目标组 | `flip.py` 的 `valid_groups()`、`face_identity()` | `ui/workspace_flips.py`、`ui/widgets/face_buttons.py`、`ui/window/float_workspace.py` |
| 每个色轮的元素开关 | `wheel_elements.py` 的 `resolve()`、`set_option()` | `ui/workspace_elements.py`、`ui/window/picker_elements.py`、`ui/wheel_float.py` |
| 当前主槽、占用、保留、跨窗可用性 | `placement.py` 的 `WorkspaceLayout`、`LibraryState` | `ui/window/placements.py` 从真实窗口读取一次快照 |
| LAB / OKLab 共享主槽与独立停靠 | `placement.py` 的 `WorkspaceLayout.docked_planes` | `ui/window/picker_drop.py`、`ui/window/lab_pages.py`、`ui/window/workspace.py` |
| 分栏、页签、移动、隐藏、派生列 | `tree.py`、`rearrange.py`、`flip.py`、`slider_layout.py` | `host.py`、`ui/window/panels_mixin.py` 的 `column_plan()` |
| 存盘、导入、导出 | `store.py` 处理布局格式，`layout_codec.py` 处理预设白名单 | `ui/workspace_presets.py`、`ui/workspace_float_pages.py` |
| 撤销、重做、取消 | `edit_history.py` | `ui/workspace_editor.py`、`ui/window/workspace.py`、`ui/window/float_workspace.py` |

上述规则层不导入窗口、控件或文件对话框。修改模块目录时，还要检查真实控件提供者 `panel_widget()`、色彩投影和默认配置；只加一张卡片不等于已接入一个新色彩空间。

## 改动时要保持的行为

1. **每种轮只有一个真实控件。** 主窗顶部标签栏中的色轮页（`choices`）都算已添加（`layout.main`），点击卡片在标签栏中切换；并排摆放使用拖放。未固定（非主槽、未分组、未物理停靠）的候选页不属于 `layout.owned`，浮窗仍可借用它们，因此默认不会锁住全部 5 个色轮。停靠树中可能保留浮出前的返回位置。主窗与浮窗翻面都用具体模块 ID，明确分组的候选页也算占用（固定在 `layout.owned` 中）。旧主窗的 `picker` 通过 `flip.member_for()` 保留共享语义，展示时才展开，不能和具体色轮混存。`local_groups=None` 表示沿用主窗的分组规则，`[]` 表示独立且没有翻面组。这与色轮 / LAB 视图切换无关。
2. **先验证整组，再移动控件。** 拖动预览不改配置，落点由 `rearrange.drop_panels()` 计算。拖到模块中央只为目标模块或其标签组新增一页，保留相邻模块的位置。落在页签头是合入该页，不能变成新增页。重排只改目标页签组的可见槽，保留邻列、隐藏页和实时分栏比例。查询归属用 `layout_ids()`；提交和保存时才用 `tree()` 读取实时尺寸、选中页。
3. **回调不能跨编辑会话。** `QDrag.exec()` 允许嵌套事件循环。模块库和浮窗交接要核对会话及目标，不能在拖动源仍在使用时转移其控件。主窗停靠由 `ui/window/picker_drop.py` 处理，旧浮窗交接由 `ui/window/floating_mixin.py` 处理。
4. **移除与释放分开。** 编辑器用过的模块保留到完成或取消，供撤销、重做使用。刷新宿主时要排除浮窗及其保留项。邻窗独立修改要同步到本窗的初始状态和 `history_states()` 的两条历史分支；新编辑使重做分支失效，单纯切换查看的面不算布局编辑。主窗整套预设替换浮窗布局时会结束受影响的非空浮窗编辑。
5. **保留版本 1 的有效布局。** 启动时可修复旧格式、去重；外部导入须先严格验证，不能悄悄丢掉未知模块或冲突位置。默认派生列只用于显示，不应因为一次刷新而写成用户自定义布局。预设只传布局相关字段，不传历史色、画笔同步状态或整个用户配置。
6. **尺寸只计算一次。** 主窗磁盘宽度只含中间部分，运行时跨屏使用含侧栏的整窗逻辑宽度；`undocked_width()` 扣除的是已经加过的侧栏，不是正在变化的最小宽度。浮窗恢复时只信保存的尺寸和内容实际下限，不拿未挂载控件的临时高度当作下限。
7. **隐藏当前色轮页不等于关闭取色区。** 色轮抓手和卡片传递 `wheel.xxx`，只在 `WorkspaceLayout.tabs` 里选取相邻页。最后一个可用标签才按 `picker` 处理，不能移除别的窗口的回位槽。重挂载时先记录选页、再拆抓手，忽略 Qt 临时触发的选页事件，避免写回错误页码。
8. **升级保护先于写入。** 启动持有单实例锁后通过 `load_startup_config()` 读取原文件，旧配置备份成功后才能清除旧的 `panelDrag`。不能仅凭 schema 版本识别旧工作区，1.8.29 已经是版本 9。
9. **一个翻面组对应一个按钮。** `showButton` 是可选布尔值，缺省为 `True`。只有正反面都有模块且勾选「显示按钮」的组，才在所属窗口左上角的工作区图标旁显示按钮。空间不足时用组号代替组名，再将放不下的组收进「更多翻面组」。按组定位，不按行号或当前可见的模块定位；隐藏按钮不解除分组或快捷键。
10. **只有主取色区内置色轮 / LAB 切换。** 色轮和 LAB 视图都启用且未分组时保留原生切换键；已分组时用组按钮。浮窗要用独立的 `lab.visualizer` 或 `oklab.visualizer`。旧浮窗的 `lab_key`、`follow_global_lab` 和色轮页的 `view` 不再控制视图，主取色区全局翻面不联动浮窗。
11. **元素跟随真实色轮 ID。** 工作区按 `wheel.xxx` 编辑双色槽、上一色对比、太阳锁按钮和颜色数值的显隐，不分主窗和浮窗两套开关。`wheelElements` 只保存显式改过的字段。未改的字段由 `resolve()` 按当前窗口的默认值和旧 `floatingWheelPageOptions` 解析，浮窗旧 `buttons=False` 仍隐藏锁定按钮。读取不写回。两类 v1 预设都允许省略 `wheelElements`，独立浮窗预设只允许记录本窗成员。
12. **区分共享视图和独立停靠。** `lab.visualizer` 和 `oklab.visualizer` 是取色视图，不是滑块。默认在主取色区共用画布，通过顶部标签切换。编辑工作区时，将当前视图的抓手或模块库中的视图卡片拖到历史颜色下缘或取色区边缘，`docked_lab_page()` 为该 ID 提供独立画布，主槽的标签栏不再列出它。两种视图可以同时显示，也可以分别停靠。拖回顶部标签栏时，`workspace_show_lab()` 先移除独立槽位，再切换主槽模式。用 `WorkspaceLayout.docked_planes` 判断独立停靠，不能只看 `visualizerMode`。
13. **停靠位置和翻面归属分开处理。** 左侧主窗口重新停靠或合回标签栏时，保留模块原来的组和面。右侧翻面组板跨组拖动时，`flip.assign()` 从原面移除模块，再插入目标组的指定面，不复制。板内行号表示各面的顺序，不是物理停靠位置；`flip.arrange()` 只在各列或标签页内部排序，不跨停靠区搬移模块。

## 回归入口

在仓库根目录用 PowerShell 运行。主窗与浮窗交叉操作优先测真实控件，纯规则优先测无界面数据。

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
python -m pytest -q tests/test_workspace_catalog.py tests/test_layout_tree_operations.py tests/test_edit_history.py tests/test_layout_codec.py tests/test_legacy_layout_restore.py
python -m pytest -q tests/test_workspace_ownership.py tests/test_workspace_lifecycle.py tests/test_floating_handoff.py tests/test_panel_drag.py tests/test_workspace_drop.py
python -m pytest -q tests/test_workspace_wheel_tabs.py tests/test_workspace_picker_faces.py tests/test_face_picker_menu.py tests/test_float_lab_variants.py tests/test_float_tab_interactions.py tests/test_picker_dock_navigation.py tests/test_workspace_property_refresh.py
python -m pytest -q tests/test_lab_placement.py tests/test_lab_host_drag.py tests/test_picker_lab_drop.py tests/test_lab_dock_workflow.py tests/test_docked_lab_sync.py tests/test_cross_group_move.py
python -m pytest -q tests/test_workspace_upgrade.py tests/test_workspace_upgrade_guard.py tests/test_workspace_update_handoff.py
python -m pytest tests -q
```

旧版兼容测试默认使用匿名样例。若本地 Git 历史包含 1.8.28 和 1.8.29，设置 `$env:COLORINK_VERIFY_RELEASES = '1'` 后运行 `tests/test_workspace_upgrade.py`，即可用旧代码生成原始配置并验证连续启动。

实机验收建议：

- 用笔在同一窗口放置多个不同色轮，检查颜色同步、卡片勾选和相邻页签重排。拖到无效区域应取消，不创建意外浮窗。
- 将 LAB 和 OKLab 都放在「取色」组背面，翻到背面。将 OKLab 的抓手拖到历史颜色下缘，确认上方 LAB 和下方 OKLab 同显、同组翻面。拖回顶部标签栏，检查恢复切换且没有副本。再从模块库拖到取色区边缘，在右侧翻面组板把 OKLab 拖到另一组，检查它只随新组翻面，撤销后回到原组。
- 主窗和浮窗同时编辑，分别撤销、重做、取消，检查另一个窗口没有丢失设置。主窗保持绘画软件的前台焦点设置。
- 在同一组正面放三个色轮、背面放三组滑块，另建一组。确认两个按钮各自翻面，关闭其中一组的「显示按钮」不影响另一组；缩窄主窗和浮窗检查组号及折叠菜单。
- 单独隐藏一个色轮的颜色数值，将它移到浮窗再停靠回来，重启后检查该轮保留设置、其他轮不受影响。
- 悬停在滑块页签或主取色区，按 `Space` 只轮换对应区域的标签。「翻转当前组」只翻指针所在的组，在未分组的主取色区才切换色轮 / LAB。按 `Ctrl + Shift + 7` 不应切换浮窗。
- 拖动边框后跨不同缩放的显示器移动，翻面、保存、退出并重开，检查主窗宽度、浮窗尺寸与全部色轮位置。
