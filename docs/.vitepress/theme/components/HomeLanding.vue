<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { withBase } from 'vitepress'

const props = defineProps({
  lang: {
    type: String,
    default: 'zh'
  }
})

const isEn = computed(() => props.lang === 'en')

const copy = computed(() => {
  if (isEn.value) {
    return {
      versionTag: 'v1.9.2',
      versionNote: 'New: Visual Workspace Editor · Multi-Wheel Docking · Flip Groups',
      versionLink: '/en/guide/floating-and-layout',
      heroTitlePrefix: 'The desktop color studio',
      heroTitleAccent: 'built for painters',
      heroSubtitle:
        'Compose 17 modules in a visual workspace — pixel-accurate magnifier, 6 perceptual color spaces, SAI-style color mixer, and hardware OKLCh grayscale, synced with CSP, Photoshop, PhotoCraft, SAI2, and UDM in milliseconds.',
      ctaDownload: 'Download for Windows',
      ctaDownloadLink: '/en/download/',
      ctaStart: 'Quick Start',
      ctaStartLink: '/en/guide/getting-started',
      ctaGithub: 'GitHub',
      heroCaption: 'Live Windows UI · Click preview to inspect in full resolution',
      metrics: [
        { value: '< 6 ms', label: 'Brush Sync Latency' },
        { value: '17 Modules', label: 'Visual Workspace Editor' },
        { value: '64 Zones', label: 'Hardware OKLCh Grayscale' },
        { value: 'GPL-3.0', label: 'Installer & Portable' }
      ],
      showcaseEyebrow: 'Core Workflows',
      showcaseTitle: 'From color picking to value check, in one calm flow',
      showcaseSub: 'Select a capability on the left to inspect its real desktop interface.',
      zoomHint: 'View full size',
      readGuide: 'Read guide',
      craftEyebrow: 'Built for Long Sessions',
      craftTitle: 'Engineering details you feel on the very first stroke',
      craftSub: 'Quietly tuned under the hood so color, pressure, and shortcuts never get in your way.',
      syncEyebrow: 'App Sync',
      syncTitle: 'Works natively with your painting software',
      syncSub: 'Automatically tracks your active canvas and syncs colors without stealing stylus focus.',
      syncMore: 'View all sync setup guides & troubleshooting',
      syncMoreLink: '/en/sync/overview',
      ecoEyebrow: 'Open Source & Community',
      ecoTitle: 'Free forever, shaped by working artists',
      ecoSub: 'Colorink is 100% open source under GPL-3.0. Feedback, ideas, and community support keep it evolving.',
      sponsorTitle: 'Support Development',
      sponsorDesc: 'If Colorink saves time in your painting workflow, consider sponsoring on Afdian or starring the repo.',
      sponsorAfdian: 'Sponsor on Afdian',
      sponsorQrBtn: 'Alipay QR',
      sponsorGithub: 'GitHub',
      sponsorQrTitle: 'Buy the Author a Coffee',
      sponsorQrDesc: 'Scan with Alipay to support independent open-source development.',
      feedbackTitle: 'Feedback & Roadmap',
      feedbackDesc: 'Submit feature requests or bug reports without a GitHub account, and vote on upcoming milestones.',
      feedbackCta: 'Open Roadmap',
      feedbackLink: '/en/feedback/',
      communityTitle: 'Artist QQ Group',
      communityDesc: 'Swap palettes, ask sync questions, and try early preview builds with fellow illustrators.',
      copyGroup: 'Copy ID',
      copiedGroup: 'Copied',
      communityQrBtn: 'Group QR',
      communityQrTitle: 'Colorink Artist QQ Group',
      communityQrDesc: 'Scan with QQ or search Group ID 1108560464 to join.'
    }
  }
  return {
    versionTag: 'v1.9.2',
    versionNote: '新增可视化工作区编辑器 · 多色轮并排 · 翻面组',
    versionLink: '/guide/floating-and-layout',
    heroTitlePrefix: '专为画师打造的',
    heroTitleAccent: '桌面色彩工作台',
    heroSubtitle:
      '用可视化工作区自由组合 17 种模块，集像素放大镜、六大色空间、中间色混色与硬件灰度于一体，与 CSP、Photoshop、PhotoCraft、SAI2、优动漫毫秒级同步，开箱即画。',
    ctaDownload: '下载 Windows 版',
    ctaDownloadLink: '/download/',
    ctaStart: '3 分钟上手',
    ctaStartLink: '/guide/getting-started',
    ctaGithub: 'GitHub',
    heroCaption: '实机界面展示 · 点击图片可放大查看高清细节',
    metrics: [
      { value: '< 6 ms', label: '画笔同步延迟' },
      { value: '17 种模块', label: '可视化工作区自由组合' },
      { value: '64 区域', label: '硬件 OKLCh 灰度' },
      { value: 'GPL-3.0', label: '免费开源 · 便携可用' }
    ],
    showcaseEyebrow: '核心工作流',
    showcaseTitle: '从取色到明度检查，一气呵成',
    showcaseSub: '点击左侧模块切换实机截图，预览每个场景的真实交互细节。',
    zoomHint: '查看大图',
    readGuide: '查看使用指南',
    craftEyebrow: '工程打磨',
    craftTitle: '落笔第一笔，就能感受到的顺手',
    craftSub: '把色准、数位板压感与系统稳定性藏在底层，专注画画本身。',
    syncEyebrow: '软件同步',
    syncTitle: '与常用绘画软件无缝协作',
    syncSub: '自动识别前台画布，实时同步前景色、背景色与透明色，同时守护数位板压感。',
    syncMore: '查看完整同步指南与排错说明',
    syncMoreLink: '/sync/overview',
    ecoEyebrow: '开源与社区',
    ecoTitle: '完全免费开源，由画师共同塑造',
    ecoSub: 'Colorink 基于 GPL-3.0 协议开放源码，欢迎提出建议、加入交流群或赞助支持持续维护。',
    sponsorTitle: '支持开源开发',
    sponsorDesc: '如果 Colorink 让你的日常调色更顺手，欢迎通过爱发电赞助、支付宝打赏或在 GitHub 点亮 Star。',
    sponsorAfdian: '爱发电赞助',
    sponsorQrBtn: '支付宝打赏码',
    sponsorGithub: 'GitHub',
    sponsorQrTitle: '请作者喝杯咖啡',
    sponsorQrDesc: '使用支付宝扫一扫，支持独立开源工具持续更新。',
    feedbackTitle: '反馈与路线图',
    feedbackDesc: '无需 GitHub 账号即可直接提交需求建议或 Bug 反馈，并为你期待的新功能投票。',
    feedbackCta: '前往反馈看板',
    feedbackLink: '/feedback/',
    communityTitle: '画师交流群',
    communityDesc: '交流配色经验、排查软件同步配置，第一时间体验测试新版本。',
    copyGroup: '复制群号',
    copiedGroup: '已复制',
    communityQrBtn: '群二维码',
    communityQrTitle: '加入 Colorink 画师交流群',
    communityQrDesc: '使用手机 QQ 扫码，或直接搜索群号 1108560464。'
  }
})

const showcases = computed(() => {
  if (isEn.value) {
    return [
      {
        id: 'workspace',
        tab: 'Visual Workspace Editor',
        summary: '17 modules freely arranged, multi-wheel docking & flip groups',
        badge: '17 Modules · Undo / Redo',
        title: 'Visual Workspace Editor: Build Your Own Color Studio',
        desc: 'Click the workspace icon at the top left of the main window to start editing. Drag pickers, sliders, and tools into any window, then keep your favorite combinations behind one flip button.',
        bullets: [
          '17 modules: 5 color wheels, LAB / OKLab views, 7 slider groups, plus History, Mixer & Swatch bar',
          'Several wheels side by side in one window · dock LAB and OKLab separately to compare them',
          'Modules, Faces, Layout and Presets — with Undo / Redo, Cancel and Done'
        ],
        image: '/shots/workspace-wheels.png',
        link: '/en/guide/floating-and-layout'
      },
      {
        id: 'flips',
        tab: 'Flip Groups & Floating Windows',
        summary: 'One button flips a whole group; every floating window has its own editor',
        badge: 'Flip Groups · Dual Preset Libraries',
        title: 'Flip Groups: Switch a Whole Set of Modules with One Button',
        desc: 'Put three wheels on the front face and three slider groups on the back, then click ⇄ at the top left to flip the whole group. Create as many groups as you like, and give every floating window its own modules, faces, layout, and presets.',
        bullets: [
          'Groups filled on both faces get a ⇄ button by default — hide it per group or bind a dedicated shortcut',
          'Edit the main window and several floating windows in parallel, each with its own Undo / Redo history',
          'All floating windows share a preset library separate from the main workspace'
        ],
        image: '/shots/workspace-flips.png',
        link: '/en/guide/floating-and-layout'
      },
      {
        id: 'engine',
        tab: 'Color Engine & LAB',
        summary: '5 wheels, smooth Circulant LAB harmony & OKLab view',
        badge: '5 Wheels · 5 Harmonies',
        title: 'Five Color Wheels & Circulant LAB Harmony',
        desc: 'Switch cleanly between HSV, VHSV, HLS, RGB, and OKLCh wheels, plus separately dockable LAB / OKLab views, with the Circulant LAB disc and five classic harmony skeletons.',
        bullets: [
          'New installs start with OKLab — add LAB view to switch tabs or compare both on screen',
          'Inverse-kinematic harmony anchors with 5px stylus anti-jitter',
          'Real-time sRGB gamut boundary snapping & lightness mask'
        ],
        image: '/shots/color-engine.webp',
        link: '/en/guide/palette-and-harmony'
      },
      {
        id: 'mixer',
        tab: 'Mixer, Compare & SV Lock',
        summary: 'OKLab intermediate mixing, crescent revert & value lock',
        badge: 'Color Mixing Suite',
        title: 'SAI-Style Mixer, Crescent Compare & SV Lock',
        desc: 'Mix clean intermediate tones in OKLab/OKLCh, compare and one-click revert via the crescent swatch, and lock value while shifting hue.',
        bullets: [
          'Up to 20 mixer rows with smooth or 2–32 stepped OKLab/OKLCh bands',
          '30% crescent swatch lets you compare and revert to the exact prior color',
          'Cross-space SV Lock anchors perceived lightness while sweeping hue'
        ],
        image: '/shots/mixer-compare-svlock.webp',
        link: '/en/guide/palette-and-harmony'
      },
      {
        id: 'magnifier',
        tab: 'Global Pixel Magnifier',
        summary: '2×–20× zoom with 1×1 / 3×3 / 5×5 average sampling',
        badge: 'Ctrl+Alt+Q',
        title: 'Full-Screen Pixel Magnifier & Multi-Pixel Sampling',
        desc: 'Summon anywhere across mixed-DPI monitors without self-interference, with live HEX/RGB readouts and focusless shortcuts.',
        bullets: [
          'Switch 1×1, 3×3, and 5×5 multi-pixel averaging with keys 1 / 2 / 3',
          'Hold Alt to freeze live video/UI, Shift to lock axis, Ctrl for multi-pick',
          'Immediate sync wake-up so your next brush stroke matches accurately'
        ],
        image: '/shots/magnifier-picking.webp',
        link: '/en/guide/color-picking'
      },
      {
        id: 'grayscale',
        tab: 'Hardware OKLCh Grayscale',
        summary: 'Instant fullscreen or up to 64 custom value-check zones',
        badge: 'Rust DComp · <1ms',
        title: 'Multi-Region Hardware OKLCh Grayscale Filter',
        desc: 'Inspect your value structure without creating temporary B&W layers. Paint right through the overlay with zero input lag.',
        bullets: [
          'True OKLCh perceptual lightness reflects human eye value accurately',
          'Draw up to 64 B&W canvas regions while keeping references in full color',
          'Complete mouse & stylus passthrough — edit directly in grayscale'
        ],
        image: '/shots/grayscale-regions.webp',
        link: '/en/guide/grayscale-filter'
      },
      {
        id: 'floating',
        tab: 'Translucent & Pen-Tip Popup',
        summary: '0%–100% chrome opacity, pen-tip popup & menu auto-hide',
        badge: 'Flexible Workspace',
        title: 'Translucent Floating & Pen-Tip Popup',
        desc: 'Fade window chrome down to 0% so only the opaque wheel floats over your artwork, or summon the main window and any floating window right at your pen tip.',
        bullets: [
          'Chrome fades smoothly to 0% while color wheels stay 100% opaque',
          'Bind a pen-tip popup hotkey to the main window or any floating window — click outside to dismiss',
          'Auto-hides temporarily whenever your painting app opens a menu'
        ],
        image: '/shots/floating-translucent.webp',
        link: '/en/guide/floating-and-layout'
      },
      {
        id: 'themes',
        tab: 'Per-App Skins & Settings',
        summary: 'Auto-switch skins per painting app & frozen magnifier point picker',
        badge: 'Per-App Appearance',
        title: 'Per-App Automatic Skins & Frozen Point Picker',
        desc: 'Configure independent themes, slider styles, and sampled screen colors for CSP, Photoshop, SAI2, UDM, and PhotoCraft — Colorink switches automatically as you change apps.',
        bullets: [
          'Per-app appearance overrides with instant live preview while editing',
          'Frozen full-screen magnifier point picker with arrow-key pixel nudging',
          '4 slider & border themes (Default / CSP / SAI / PS) + 7 streamlined settings categories'
        ],
        image: '/shots/per-app-appearance.webp',
        link: '/en/guide/floating-and-layout'
      }
    ]
  }
  return [
    {
      id: 'workspace',
      tab: '可视化工作区编辑器',
      summary: '17 种模块自由组合，多色轮并排与翻面组',
      badge: '17 种模块 · 可撤销',
      title: '可视化工作区编辑器：把调色台搭成顺手的形状',
      desc: '点击主窗口左上角的工作区图标即可编辑。像搭积木一样把取色、滑块与工具拖进任意窗口，再用翻面组把常用组合收进一个按钮。',
      bullets: [
        '5 种色轮 + LAB / OKLab 视图 + 7 组滑块 + 3 个工具，共 17 种模块',
        '同窗并排多个色轮 · LAB / OKLab 独立停靠同显，任一色轮取色全局同步',
        '模块库 / 翻面组 / 布局 / 预设四步编排，支持撤销、重做、取消与完成'
      ],
      image: '/shots/workspace-wheels.png',
      link: '/guide/floating-and-layout'
    },
    {
      id: 'flips',
      tab: '翻面组与独立浮窗',
      summary: '一个按钮整组翻面，主窗与浮窗各有专属编辑器',
      badge: '一键翻面 · 双预设库',
      title: '翻面组：一个按钮切换整组色轮与滑块',
      desc: '把三个色轮放在正面、三组滑块放在背面，点击左上角 ⇄ 即可整组切换。可建多组、各自独立；每个独立浮窗也有自己的模块库、翻面组、布局与预设。',
      bullets: [
        '正反面都有模块的组默认显示 ⇄ 按钮，可逐组隐藏并单独绑定快捷键',
        '主窗与多个浮窗并行编辑、互不影响，各自拥有独立的撤销 / 重做历史',
        '所有浮窗共用一套独立于主窗口的预设库，可导入导出与按软件绑定'
      ],
      image: '/shots/workspace-flips.png',
      link: '/guide/floating-and-layout'
    },
    {
      id: 'engine',
      tab: '色彩引擎与 LAB 色盘',
      summary: '5 大色轮、平滑环状 LAB 和弦与 OKLab 视图',
      badge: '5 大色轮 · 5 种调和',
      title: '五大色彩空间与 LAB 环形和谐色盘',
      desc: '内置 HSV、VHSV、HLS、RGB、OKLCh 五种色轮，以及可独立停靠的 LAB / OKLab 视图；一键切换环状 LAB 色盘与五大经典配色骨架。',
      bullets: [
        '新安装默认启用 OKLab 视图，添加 LAB 视图后可用顶部标签切换或同屏对照',
        '副锚点逆向联动 + 5px 数位板防抖，笔尖点按不飘移',
        '实时有效色域吸附与纵向明度遮罩双向同步'
      ],
      image: '/shots/color-engine.webp',
      link: '/guide/palette-and-harmony'
    },
    {
      id: 'mixer',
      tab: '中间色混色 · 月牙 · SV Lock',
      summary: 'OKLab 混色条、原色月牙还原与跨空间锁明度',
      badge: '进阶调色套件',
      title: 'SAI 中间色混色、月牙对比与 SV Lock',
      desc: '在 OKLab / OKLCh 中调出干净自然的过渡色，调色时实时对比原色并一键还原，锁住明度后扫动色相不破坏素描关系。',
      bullets: [
        '最多 20 行混色条，支持 sRGB / OKLab / OKLCh 平滑或 2–32 阶分段',
        '前景色 30% 无缝月牙滑出，悬停点击一键还原调整前原色',
        '跨色彩空间 SV Lock 求解，换色相同时稳住视觉明度与饱和度'
      ],
      image: '/shots/mixer-compare-svlock.webp',
      link: '/guide/palette-and-harmony'
    },
    {
      id: 'magnifier',
      tab: '全屏像素放大镜',
      summary: '2×–20× 跨屏缩放，1×1 / 3×3 / 5×5 均值采样',
      badge: 'Ctrl+Alt+Q 呼出',
      title: '全屏像素级放大镜与多像素均值采样',
      desc: '在任意窗口与多缩放显示器下零干扰呼出，实时显示 HEX / RGB 数值，支持冻结画面与连续取色。',
      bullets: [
        '按 1 / 2 / 3 或 R 键即时切换 1×1、3×3、5×5 多像素平均采样',
        '按住 Alt 冻结动态画面，Shift 锁定水平/垂直轴，Ctrl 连续取色',
        '取色后瞬时同步画笔颜色，下笔第一笔不色偏'
      ],
      image: '/shots/magnifier-picking.webp',
      link: '/guide/color-picking'
    },
    {
      id: 'grayscale',
      tab: '多区域硬件灰度滤镜',
      summary: '亚毫秒切换全屏或最多 64 个自定义黑白检查区',
      badge: 'Rust DComp · <1ms',
      title: '多区域硬件加速 OKLCh 感知灰度',
      desc: '无需新建黑白图层，基于 Rust DirectComposition 引擎秒切全屏、指定屏幕或局部画布的科学明度视图。',
      bullets: [
        'OKLCh 感知等明度模型，真实还原纯黄与深蓝的人眼素描明度',
        '支持在画布上框选最多 64 个黑白区域，边看彩色参考边查素描关系',
        '鼠标与数位板完全穿透，黑白视图下可直接落笔修改'
      ],
      image: '/shots/grayscale-regions.webp',
      link: '/guide/grayscale-filter'
    },
    {
      id: 'floating',
      tab: '半透明悬浮与笔尖弹出',
      summary: '外框 0%–100% 透明，笔尖临时弹出与菜单避让',
      badge: '轻量悬浮工作区',
      title: '半透明画布悬浮与笔尖临时弹出',
      desc: '窗口底板可无级调至 0% 隐形，只留纯净不透明色盘浮在画布上；主窗口与每个独立浮窗都能随笔尖弹出、点画布即自动收回。',
      bullets: [
        '仅底板与外框变透，色轮、色块与滑块始终 100% 实色不串色',
        '主窗口与每个独立浮窗均可绑定笔尖弹出快捷键，光标处弹出、点外部自动收回',
        '检测到绘画软件展开菜单时自动暂时让路，绝不遮挡操作'
      ],
      image: '/shots/floating-translucent.webp',
      link: '/guide/floating-and-layout'
    },
    {
      id: 'themes',
      tab: '按软件独立外观与设置',
      summary: '为每个绘画软件配置专属皮肤，切软件自动换肤',
      badge: '按软件自动换肤',
      title: '按绘画软件独立外观与全屏定格取色点',
      desc: '可为 CSP、Photoshop、SAI2、优动漫与 PhotoCraft 分别配置主题色、滑块/边框风格与取色点，切换前台软件自动匹配对应皮肤。',
      bullets: [
        '按绘画软件独立外观覆盖，编辑目标时主窗实时预览所见即所得',
        '全屏原生 DPI 定格放大镜取色点，支持滚轮缩放与方向键逐像素微调',
        '默认 / CSP / SAI / PS 四套控件风格 + 7 大精简分类设置中心'
      ],
      image: '/shots/per-app-appearance.webp',
      link: '/guide/floating-and-layout'
    }
  ]
})

const craftItems = computed(() => {
  if (isEn.value) {
    return [
      {
        icon: 'spectrum',
        title: '64-Bit Float Color Bridge',
        desc: 'sRGB, HSV, HSL, CIELAB, OKLab, and OKLCh share one immutable float snapshot (~1.05e-9 precision) with zero round-trip hue drift.'
      },
      {
        icon: 'pen',
        title: 'Zero First-Stroke Pressure Loss',
        desc: 'Native ActionManager events and focus-guard windows preserve Wacom, Huion, and XP-Pen WinTab pressure on the very first stroke.'
      },
      {
        icon: 'bolt',
        title: 'Sleep-Proof Global Shortcuts',
        desc: 'Resilient Win32 hooks recover cleanly from sleep, lock, and UAC, supporting mouse side buttons and stylus keys.'
      },
      {
        icon: 'eye',
        title: 'Inline Readout & Focusless Copy',
        desc: 'Cycle RGB, HSV, HLS, LAB, OKLab, OKLCh, or HEX directly inside the wheel, and right-click to copy without stealing canvas focus.'
      },
      {
        icon: 'layers',
        title: 'Pen-Tip Popup & Menu Auto-Hide',
        desc: 'Bind a popup key to the main window or any floating window, summon it at your cursor and click outside to dismiss. Automatically yields when painting apps open menus.'
      },
      {
        icon: 'shield',
        title: 'No-Admin Setup & Verified Updates',
        desc: 'Choose the Windows Installer or portable ZIP/EXE with zero dependencies, HKCU no-UAC autostart, and SHA-256 verified updates.'
      }
    ]
  }
  return [
    {
      icon: 'spectrum',
      title: '高精度浮点色彩桥梁',
      desc: 'sRGB、HSV、HSL、CIELAB、OKLab 与 OKLCh 共用单一高精度浮点快照，彻底消除来回切换导致的偏色与灰阶丢色相。'
    },
    {
      icon: 'pen',
      title: 'WinTab 首笔压感零丢失',
      desc: '结合无焦点窗口与笔尖焦点守卫，彻底解决 Wacom、绘王、XP-Pen 切色回画布后第一笔丢压感或吃点击的问题。'
    },
    {
      icon: 'bolt',
      title: '抗休眠热键与笔键支持',
      desc: '底层钩子在休眠、锁屏与 UAC 后自动恢复不失效，支持鼠标侧键与数位笔按键，并智能避开任务栏区域。'
    },
    {
      icon: 'eye',
      title: '色轮内实时读数与无焦点复制',
      desc: '直接在色轮与浮窗中左键循环切换 RGB / HSV / HLS / LAB / OKLab / OKLCh / HEX，右键一键复制且不打断当前画布焦点。'
    },
    {
      icon: 'layers',
      title: '笔尖临时弹出与菜单避让',
      desc: '主窗与独立浮窗均可随快捷键在光标处弹出、点外部自动收回；绘画软件弹出右键或下拉菜单时自动让位。'
    },
    {
      icon: 'shield',
      title: '免提权自启与校验更新',
      desc: '无需 Python 环境，提供安装版与单文件绿色版，支持无 UAC 弹窗开机自启、配置防损坏保护及 SHA-256 校验更新。'
    }
  ]
})

const syncApps = computed(() => {
  if (isEn.value) {
    return [
      {
        name: 'CLIP STUDIO PAINT',
        short: 'CSP',
        color: '#6d5ae8',
        protocol: 'Companion QR · ~6ms',
        versions: 'v1.x – v5.x',
        desc: 'Official smartphone TCP protocol with auto QR scan and silent reconnect — stays compatible across CSP updates.',
        caps: ['FG & BG Two-Way', 'Transparent Eraser', 'No Admin Rights'],
        link: '/en/sync/csp'
      },
      {
        name: 'Adobe Photoshop',
        short: 'Ps',
        color: '#31a8ff',
        protocol: 'ActionManager CEP · 25ms',
        versions: 'CC 2015 – 2026+',
        desc: 'User-directory CEP bridge using native picker events so WinTab stylus pressure and brush dynamics stay intact.',
        caps: ['FG & BG Two-Way', 'WinTab Pressure Safe', 'Multi-Instance PID'],
        link: '/en/sync/photoshop'
      },
      {
        name: 'PhotoCraft',
        short: 'PC',
        color: '#ec4899',
        protocol: 'Loopback · HMAC-SHA256',
        versions: 'v0.20+ · Installed / Portable',
        desc: 'Speaks the ArtCraft suite official local loopback protocol with no plugin or admin rights — float-precision FG / BG slots sync atomically with zero undo pollution, and the skin follows PhotoCraft light or dark themes.',
        caps: ['FG & BG Two-Way', 'Zero Undo Pollution', 'Auto Theme Match'],
        link: '/en/sync/photocraft'
      },
      {
        name: 'PaintTool SAI 2',
        short: 'SAI',
        color: '#10b981',
        protocol: 'Memory Direct · Dual-Slot',
        versions: '32 / 64-bit · 2020–2026',
        desc: 'Writes brush color directly and refreshes the wheel gradients — auto-detects HSV / VHSV / HSL panels, with two-way foreground / background slots and native transparent sync.',
        caps: ['Dual-Slot & Transparent', 'Auto Mode Detect', 'Zero Plugin Setup'],
        link: '/en/sync/sai2'
      },
      {
        name: 'UDM PAINT',
        short: 'UDM',
        color: '#f59e0b',
        protocol: 'PE Layout Resolver · Dual-Slot',
        versions: '2.x–4.x Pro / EX',
        desc: 'Resolves the color-slot layout from the PE code section — two-way foreground and background slots, active-slot tracking, and native transparent eraser sync.',
        caps: ['FG & BG Two-Way', 'Transparent Swatch', 'Dynamic PE Resolver'],
        link: '/en/sync/sai2'
      }
    ]
  }
  return [
    {
      name: 'CLIP STUDIO PAINT',
      short: 'CSP',
      color: '#6d5ae8',
      protocol: 'Companion 扫码 · ~6ms',
      versions: 'v1.x – v5.x 全版本',
      desc: '走官方连接智能手机 TCP 协议，自动避让扫码与断线无打扰重连，版本升级无需反复折腾。',
      caps: ['前景/背景双向', '原生透明色橡皮', '免提权运行'],
      link: '/sync/csp'
    },
    {
      name: 'Adobe Photoshop',
      short: 'Ps',
      color: '#31a8ff',
      protocol: 'ActionManager CEP · 25ms',
      versions: 'CC 2015 – 2026+',
      desc: '单一用户级 CEP 扩展通吃正版与便携版，通过内置取色事件彻底守护 WinTab 压感与画笔动态。',
      caps: ['前景/背景双向', 'WinTab 首笔无损', '多实例 PID 路由'],
      link: '/sync/photoshop'
    },
    {
      name: 'PhotoCraft',
      short: 'PC',
      color: '#ec4899',
      protocol: '本机回环 · HMAC-SHA256',
      versions: 'v0.20+ · 安装版 / 便携版',
      desc: '接入 ArtCraft 套件的官方本机回环控制协议，免插件、免提权；浮点前景 / 背景双槽原子同步，零撤销污染，并自动跟随 PhotoCraft 明暗主题。',
      caps: ['前景/背景双向', '零撤销污染', '自动主题联动'],
      link: '/sync/photocraft'
    },
    {
      name: 'PaintTool SAI 2',
      short: 'SAI',
      color: '#10b981',
      protocol: '内存直写 · 双色槽',
      versions: '32 / 64 位 · 2020–2026',
      desc: '直接写入画笔色槽并刷新色轮渐变；自动识别 HSV / VHSV / HSL 面板，支持主副双色槽与原生透明色双向同步。',
      caps: ['主副双色槽双向', '原生透明色', '零插件开箱即用'],
      link: '/sync/sai2'
    },
    {
      name: '优动漫 PAINT (UDM)',
      short: 'UDM',
      color: '#f59e0b',
      protocol: 'PE 动态解析 · 双色槽同步',
      versions: '2.x–4.x Pro / EX',
      desc: '从 PE 代码段动态解析色槽布局，完整支持主副双色槽、当前激活槽位与透明色板双向同步。',
      caps: ['前景/背景双向', '透明色板同步', 'PE 动态解析'],
      link: '/sync/sai2'
    }
  ]
})

const activeTab = ref(0)
const currentShowcase = computed(() => showcases.value[activeTab.value] || showcases.value[0])

function stepShowcase(delta) {
  const total = showcases.value.length
  activeTab.value = (activeTab.value + delta + total) % total
}

// HD Lightbox state (-1 = closed, 0..N-1 = showcase index, 'hero' = hero image)
const lightboxState = ref(null)
const lightboxOpen = computed(() => lightboxState.value !== null)
const lightboxPayload = computed(() => {
  if (lightboxState.value === null) return null
  if (lightboxState.value === 'hero') {
    return {
      image: '/shots/hero-stage.webp',
      badge: copy.value.versionTag,
      title: `${copy.value.heroTitlePrefix} ${copy.value.heroTitleAccent}`,
      desc: copy.value.heroSubtitle,
      counter: ''
    }
  }
  const item = showcases.value[lightboxState.value]
  if (!item) return null
  return {
    image: item.image,
    badge: item.badge,
    title: item.title,
    desc: item.desc,
    counter: `${lightboxState.value + 1} / ${showcases.value.length}`
  }
})

// QR Modal state (null | 'sponsor' | 'community')
const qrModal = ref(null)
const qrPayload = computed(() => {
  if (qrModal.value === 'sponsor') {
    return {
      image: '/buy-me-a-coffee.jpg',
      title: copy.value.sponsorQrTitle,
      desc: copy.value.sponsorQrDesc
    }
  }
  if (qrModal.value === 'community') {
    return {
      image: '/community-qrcode.jpg',
      title: copy.value.communityQrTitle,
      desc: copy.value.communityQrDesc
    }
  }
  return null
})

function lockScroll(locked) {
  if (typeof document !== 'undefined') {
    document.body.style.overflow = locked ? 'hidden' : ''
  }
}

function openLightbox(target) {
  qrModal.value = null
  lightboxState.value = target
  lockScroll(true)
}

function closeLightbox() {
  lightboxState.value = null
  lockScroll(false)
}

function stepLightbox(delta) {
  if (typeof lightboxState.value !== 'number') return
  const total = showcases.value.length
  lightboxState.value = (lightboxState.value + delta + total) % total
}

function openQrModal(type) {
  lightboxState.value = null
  qrModal.value = type
  lockScroll(true)
}

function closeQrModal() {
  qrModal.value = null
  lockScroll(false)
}

function onKeyDown(e) {
  if (qrModal.value) {
    if (e.key === 'Escape') closeQrModal()
    return
  }
  if (!lightboxOpen.value) return
  if (e.key === 'Escape') closeLightbox()
  else if (e.key === 'ArrowRight') stepLightbox(1)
  else if (e.key === 'ArrowLeft') stepLightbox(-1)
}

const copied = ref(false)
let copyTimer = 0
async function copyGroupId() {
  try {
    await navigator.clipboard.writeText('1108560464')
    copied.value = true
    clearTimeout(copyTimer)
    copyTimer = setTimeout(() => {
      copied.value = false
    }, 2200)
  } catch {
    copied.value = false
  }
}

onMounted(() => {
  window.addEventListener('keydown', onKeyDown)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeyDown)
  clearTimeout(copyTimer)
  lockScroll(false)
})
</script>

<template>
  <div class="ck-landing">
    <!-- ==================== 1. CLEAN EDITORIAL HERO ==================== -->
    <section class="ck-hero">
      <div class="ck-hero__grid">
        <div class="ck-hero__copy">
          <a class="ck-release-pill" :href="withBase(copy.versionLink)">
            <span class="ck-release-pill__ver">{{ copy.versionTag }}</span>
            <span class="ck-release-pill__note">{{ copy.versionNote }}</span>
            <svg class="ck-ic-xs" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path d="M6 3.5L10.5 8L6 12.5" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </a>

          <h1 class="ck-hero__title">
            <span>{{ copy.heroTitlePrefix }}</span>
            <br />
            <span class="ck-grad-text">{{ copy.heroTitleAccent }}</span>
          </h1>

          <p class="ck-hero__sub">{{ copy.heroSubtitle }}</p>

          <div class="ck-hero__actions">
            <a class="ck-cta ck-cta--primary" :href="withBase(copy.ctaDownloadLink)">
              <svg class="ck-ic" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                <path d="M10 3.5V12.5M10 12.5L6.5 9M10 12.5L13.5 9M4 15.5H16" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
              <span>{{ copy.ctaDownload }}</span>
            </a>

            <a class="ck-cta ck-cta--secondary" :href="withBase(copy.ctaStartLink)">
              <span>{{ copy.ctaStart }}</span>
              <svg class="ck-ic-sm" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                <path d="M3.5 8H12.5M12.5 8L8.5 4M12.5 8L8.5 12" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </a>

            <a
              class="ck-cta ck-cta--ghost"
              href="https://github.com/yuebai777/colorink"
              target="_blank"
              rel="noopener"
            >
              <svg class="ck-ic" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true">
                <path fill-rule="evenodd" clip-rule="evenodd" d="M10 2C5.58 2 2 5.58 2 10c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0018 10c0-4.42-3.58-8-8-8z" />
              </svg>
              <span>{{ copy.ctaGithub }}</span>
            </a>
          </div>

          <div class="ck-metrics">
            <div v-for="m in copy.metrics" :key="m.label" class="ck-metric">
              <div class="ck-metric__val">{{ m.value }}</div>
              <div class="ck-metric__lbl">{{ m.label }}</div>
            </div>
          </div>
        </div>

        <div class="ck-hero__stage">
          <button
            type="button"
            class="ck-hero__frame"
            :aria-label="copy.heroCaption"
            @click="openLightbox('hero')"
          >
            <img
              class="ck-hero__img"
              :src="withBase('/shots/hero-stage.webp')"
              alt="Colorink Desktop Color Studio Interface"
            />
          </button>
          <p class="ck-hero__caption">{{ copy.heroCaption }}</p>
        </div>
      </div>
    </section>

    <!-- ==================== 2. CORE WORKFLOWS TOUR ==================== -->
    <section class="ck-sec" id="showcase">
      <div class="ck-sec__head">
        <span class="ck-eyebrow">{{ copy.showcaseEyebrow }}</span>
        <h2 class="ck-sec__title">{{ copy.showcaseTitle }}</h2>
        <p class="ck-sec__sub">{{ copy.showcaseSub }}</p>
      </div>

      <div class="ck-tour">
        <!-- Left: Scannable Workflow Navigator -->
        <div class="ck-tour__list" role="tablist">
          <div
            v-for="(item, idx) in showcases"
            :key="item.id"
            class="ck-tour-item"
            :class="{ 'is-active': activeTab === idx }"
          >
            <button
              type="button"
              role="tab"
              class="ck-tour-item__btn"
              :aria-selected="activeTab === idx"
              @click="activeTab = idx"
            >
              <span class="ck-tour-item__num">0{{ idx + 1 }}</span>
              <span class="ck-tour-item__text">
                <strong>{{ item.tab }}</strong>
                <span class="ck-tour-item__sum">{{ item.summary }}</span>
              </span>
            </button>

            <div v-if="activeTab === idx" class="ck-tour-item__detail">
              <ul class="ck-bullet-list">
                <li v-for="b in item.bullets" :key="b">
                  <svg class="ck-check" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                    <path d="M3.5 8.5L6.5 11.5L12.5 4.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
                  </svg>
                  <span>{{ b }}</span>
                </li>
              </ul>
              <a class="ck-inline-link" :href="withBase(item.link)">
                <span>{{ copy.readGuide }}</span>
                <svg class="ck-ic-sm" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                  <path d="M3.5 8H12.5M12.5 8L8.5 4M12.5 8L8.5 12" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
              </a>
            </div>
          </div>
        </div>

        <!-- Right: Clean Unobstructed Screenshot Stage -->
        <div class="ck-tour__stage">
          <div class="ck-stage-card">
            <button
              type="button"
              class="ck-stage-card__media"
              :aria-label="copy.zoomHint"
              @click="openLightbox(activeTab)"
            >
              <img
                :key="currentShowcase.image"
                :src="withBase(currentShowcase.image)"
                :alt="currentShowcase.title"
                class="ck-stage-card__img"
              />
            </button>

            <div class="ck-stage-card__bar">
              <div class="ck-stage-card__meta">
                <span class="ck-badge">{{ currentShowcase.badge }}</span>
                <h3>{{ currentShowcase.title }}</h3>
                <p>{{ currentShowcase.desc }}</p>
              </div>
              <div class="ck-stage-card__controls">
                <div class="ck-step-group">
                  <button type="button" class="ck-icon-btn" aria-label="Previous" @click="stepShowcase(-1)">
                    <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
                      <path d="M10 3.5L5.5 8L10 12.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
                    </svg>
                  </button>
                  <span class="ck-step-count">{{ activeTab + 1 }} / {{ showcases.length }}</span>
                  <button type="button" class="ck-icon-btn" aria-label="Next" @click="stepShowcase(1)">
                    <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
                      <path d="M6 3.5L10.5 8L6 12.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
                    </svg>
                  </button>
                </div>
                <button type="button" class="ck-zoom-btn" @click="openLightbox(activeTab)">
                  <svg class="ck-ic-sm" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                    <path d="M12.5 3.5H16.5V7.5M7.5 16.5H3.5V12.5M16.5 3.5L11.5 8.5M3.5 16.5L8.5 11.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
                  </svg>
                  <span>{{ copy.zoomHint }}</span>
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </section>

    <!-- ==================== 3. ENGINEERING & CRAFT (BALANCED 3×2) ==================== -->
    <section class="ck-sec">
      <div class="ck-sec__head">
        <span class="ck-eyebrow">{{ copy.craftEyebrow }}</span>
        <h2 class="ck-sec__title">{{ copy.craftTitle }}</h2>
        <p class="ck-sec__sub">{{ copy.craftSub }}</p>
      </div>

      <div class="ck-craft-grid">
        <article v-for="item in craftItems" :key="item.title" class="ck-craft-card">
          <div class="ck-craft-icon" aria-hidden="true">
            <svg v-if="item.icon === 'spectrum'" viewBox="0 0 20 20" fill="none">
              <circle cx="10" cy="10" r="6.5" stroke="currentColor" stroke-width="1.6" />
              <path d="M10 3.5V16.5M3.5 10H16.5" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" opacity="0.55" />
            </svg>
            <svg v-else-if="item.icon === 'pen'" viewBox="0 0 20 20" fill="none">
              <path d="M13.8 3.6L16.4 6.2L7.2 15.4L3.8 16.2L4.6 12.8L13.8 3.6Z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" />
            </svg>
            <svg v-else-if="item.icon === 'bolt'" viewBox="0 0 20 20" fill="none">
              <path d="M11 2.5L4.8 11H10L9 17.5L15.2 9H10L11 2.5Z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" />
            </svg>
            <svg v-else-if="item.icon === 'eye'" viewBox="0 0 20 20" fill="none">
              <path d="M2.5 10C4.3 6.7 6.9 5 10 5C13.1 5 15.7 6.7 17.5 10C15.7 13.3 13.1 15 10 15C6.9 15 4.3 13.3 2.5 10Z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" />
              <circle cx="10" cy="10" r="2.3" stroke="currentColor" stroke-width="1.6" />
            </svg>
            <svg v-else-if="item.icon === 'layers'" viewBox="0 0 20 20" fill="none">
              <path d="M10 3.5L16.8 7L10 10.5L3.2 7L10 3.5Z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" />
              <path d="M3.2 10.5L10 14L16.8 10.5M3.2 13.8L10 17.3L16.8 13.8" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
            <svg v-else viewBox="0 0 20 20" fill="none">
              <path d="M10 2.8L15.8 5.2V9.8C15.8 13.5 13.3 16.4 10 17.5C6.7 16.4 4.2 13.5 4.2 9.8V5.2L10 2.8Z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" />
              <path d="M7.5 10L9.2 11.7L12.7 8.2" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </div>
          <h3>{{ item.title }}</h3>
          <p>{{ item.desc }}</p>
        </article>
      </div>
    </section>

    <!-- ==================== 4. PAINTING APP SYNC (AIRY 2×2) ==================== -->
    <section class="ck-sec">
      <div class="ck-sec__head">
        <span class="ck-eyebrow">{{ copy.syncEyebrow }}</span>
        <h2 class="ck-sec__title">{{ copy.syncTitle }}</h2>
        <p class="ck-sec__sub">{{ copy.syncSub }}</p>
      </div>

      <div class="ck-sync-grid">
        <a
          v-for="app in syncApps"
          :key="app.name"
          class="ck-app-card"
          :href="withBase(app.link)"
        >
          <div class="ck-app-card__top">
            <div class="ck-app-card__id">
              <span class="ck-app-monogram" :style="{ '--app-c': app.color }">{{ app.short }}</span>
              <div>
                <h3>{{ app.name }}</h3>
                <span class="ck-app-ver">{{ app.versions }}</span>
              </div>
            </div>
            <div class="ck-app-card__right">
              <span class="ck-app-proto">{{ app.protocol }}</span>
              <svg class="ck-app-arrow" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                <path d="M3.5 8H12.5M12.5 8L8.5 4M12.5 8L8.5 12" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </div>
          </div>

          <p class="ck-app-desc">{{ app.desc }}</p>

          <div class="ck-app-caps">
            <span v-for="cap in app.caps" :key="cap" class="ck-cap-tag">
              <span class="ck-cap-dot" :style="{ background: app.color }"></span>
              {{ cap }}
            </span>
          </div>
        </a>
      </div>

      <div class="ck-center-link">
        <a class="ck-inline-link" :href="withBase(copy.syncMoreLink)">
          <span>{{ copy.syncMore }}</span>
          <svg class="ck-ic-sm" viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <path d="M3.5 8H12.5M12.5 8L8.5 4M12.5 8L8.5 12" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </a>
      </div>
    </section>

    <!-- ==================== 5. OPEN SOURCE & COMMUNITY (SYMMETRIC 3-COL) ==================== -->
    <section class="ck-sec ck-sec--last">
      <div class="ck-sec__head">
        <span class="ck-eyebrow">{{ copy.ecoEyebrow }}</span>
        <h2 class="ck-sec__title">{{ copy.ecoTitle }}</h2>
        <p class="ck-sec__sub">{{ copy.ecoSub }}</p>
      </div>

      <div class="ck-eco-grid">
        <!-- Card 1: Sponsor -->
        <div class="ck-eco-card">
          <div class="ck-eco-card__body">
            <h3>{{ copy.sponsorTitle }}</h3>
            <p>{{ copy.sponsorDesc }}</p>
          </div>
          <div class="ck-eco-actions">
            <a
              class="ck-btn-sm ck-btn-sm--brand"
              href="https://afdian.com/a/touyimoyuebai"
              target="_blank"
              rel="noopener"
            >
              {{ copy.sponsorAfdian }}
            </a>
            <button type="button" class="ck-btn-sm ck-btn-sm--outline" @click="openQrModal('sponsor')">
              {{ copy.sponsorQrBtn }}
            </button>
          </div>
        </div>

        <!-- Card 2: Roadmap -->
        <div class="ck-eco-card">
          <div class="ck-eco-card__body">
            <h3>{{ copy.feedbackTitle }}</h3>
            <p>{{ copy.feedbackDesc }}</p>
          </div>
          <div class="ck-eco-actions">
            <a class="ck-btn-sm ck-btn-sm--outline" :href="withBase(copy.feedbackLink)">
              <span>{{ copy.feedbackCta }}</span>
              <svg class="ck-ic-xs" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                <path d="M3.5 8H12.5M12.5 8L8.5 4M12.5 8L8.5 12" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </a>
          </div>
        </div>

        <!-- Card 3: Community -->
        <div class="ck-eco-card">
          <div class="ck-eco-card__body">
            <h3>{{ copy.communityTitle }}</h3>
            <p>{{ copy.communityDesc }}</p>
          </div>
          <div class="ck-eco-actions">
            <button type="button" class="ck-btn-sm ck-btn-sm--code" @click="copyGroupId">
              <code>1108560464</code>
              <span class="ck-btn-sm__tag">{{ copied ? copy.copiedGroup : copy.copyGroup }}</span>
            </button>
            <button type="button" class="ck-btn-sm ck-btn-sm--outline" @click="openQrModal('community')">
              {{ copy.communityQrBtn }}
            </button>
          </div>
        </div>
      </div>
    </section>

    <!-- ==================== HD LIGHTBOX MODAL ==================== -->
    <Teleport to="body">
      <div
        v-if="lightboxOpen && lightboxPayload"
        class="ck-lightbox"
        role="dialog"
        aria-modal="true"
        :aria-label="lightboxPayload.title"
        @click.self="closeLightbox"
      >
        <div class="ck-lightbox__inner">
          <button type="button" class="ck-lb-close" aria-label="Close" @click="closeLightbox">
            <svg viewBox="0 0 20 20" fill="none">
              <path d="M5 5L15 15M15 5L5 15" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" />
            </svg>
          </button>

          <button
            v-if="typeof lightboxState === 'number'"
            type="button"
            class="ck-lb-nav ck-lb-nav--prev"
            aria-label="Previous"
            @click="stepLightbox(-1)"
          >
            <svg viewBox="0 0 20 20" fill="none">
              <path d="M12.5 4.5L7 10L12.5 15.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>

          <figure class="ck-lb-figure">
            <img :src="withBase(lightboxPayload.image)" :alt="lightboxPayload.title" />
            <figcaption>
              <div>
                <span class="ck-badge">{{ lightboxPayload.badge }}</span>
                <strong>{{ lightboxPayload.title }}</strong>
                <p>{{ lightboxPayload.desc }}</p>
              </div>
              <span v-if="lightboxPayload.counter" class="ck-lb-counter">{{ lightboxPayload.counter }}</span>
            </figcaption>
          </figure>

          <button
            v-if="typeof lightboxState === 'number'"
            type="button"
            class="ck-lb-nav ck-lb-nav--next"
            aria-label="Next"
            @click="stepLightbox(1)"
          >
            <svg viewBox="0 0 20 20" fill="none">
              <path d="M7.5 4.5L13 10L7.5 15.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
        </div>
      </div>
    </Teleport>

    <!-- ==================== CLEAN QR MODAL ==================== -->
    <Teleport to="body">
      <div
        v-if="qrPayload"
        class="ck-lightbox"
        role="dialog"
        aria-modal="true"
        :aria-label="qrPayload.title"
        @click.self="closeQrModal"
      >
        <div class="ck-qr-modal">
          <button type="button" class="ck-qr-modal__close" aria-label="Close" @click="closeQrModal">
            <svg viewBox="0 0 20 20" fill="none">
              <path d="M5 5L15 15M15 5L5 15" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" />
            </svg>
          </button>
          <div class="ck-qr-modal__img">
            <img :src="withBase(qrPayload.image)" :alt="qrPayload.title" />
          </div>
          <h3>{{ qrPayload.title }}</h3>
          <p>{{ qrPayload.desc }}</p>
        </div>
      </div>
    </Teleport>
  </div>
</template>
