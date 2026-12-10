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
      versionTag: 'v1.8.26 Released',
      versionHighlights: 'Crescent Compare · SV Lock · SAI Color Mixer',
      versionLink: '/en/guide/palette-and-harmony',
      heroTitlePrefix: 'The desktop color studio',
      heroTitleAccent: 'built for painters',
      heroSubtitle:
        'Pixel-accurate global magnifier, 6 perceptual color spaces, SAI-style intermediate color mixer, multi-region hardware OKLCh grayscale, and sub-6ms painting-app sync — all in one featherweight Windows tool.',
      ctaDownload: 'Download for Windows',
      ctaDownloadLink: '/en/download/',
      ctaStart: '3-Min Quick Start',
      ctaStartLink: '/en/guide/getting-started',
      ctaGithub: 'GitHub',
      metrics: [
        { value: '1.05e-9', label: 'Float RGB Precision' },
        { value: '< 6 ms', label: 'App Sync Latency' },
        { value: '64 Zones', label: 'DComp OKLCh Grayscale' },
        { value: 'GPL-3.0', label: 'Installer & Portable' }
      ],
      heroChips: [
        { title: 'SV Lock', sub: 'Cross-space OKLCh Value Lock' },
        { title: 'Crescent Compare', sub: 'One-click exact revert' },
        { title: 'Color Mixer', sub: 'Smooth & Stepped OKLab' }
      ],
      showcaseEyebrow: 'FEATURE SHOWCASE',
      showcaseTitle: 'Every detail shaped around real painting workflows',
      showcaseSub:
        'Captured directly from Colorink v1.8.23. Switch tabs to explore each core capability, or click any preview to inspect full-resolution UI details.',
      zoomHint: 'Click to inspect HD',
      readGuide: 'Explore guide',
      galleryTitle: 'Full Visual Tour',
      gallerySub: 'Click any frame to open the full-screen HD viewer',
      bentoEyebrow: 'ENGINEERING & CRAFT',
      bentoTitle: 'Precision you feel on the very first stroke',
      bentoSub:
        'Under the sleek surface lies an obsessively tuned color engine, WinTab pressure protection, and rock-solid Windows architecture.',
      syncEyebrow: 'SEAMLESS ECOSYSTEM',
      syncTitle: 'Speaks fluently with your favorite painting apps',
      syncSub:
        'Auto-detects your foreground canvas, pushes colors in milliseconds, and preserves WinTab pen pressure on every stroke.',
      syncMore: 'Read full sync setup guides',
      syncMoreLink: '/en/sync/overview',
      sponsorEyebrow: 'OPEN SOURCE & FREE',
      sponsorTitle: 'Fuel independent toolmaking',
      sponsorDesc:
        'Colorink is 100% free and open source under GPL-3.0. If it speeds up your illustration workflow, consider sponsoring on Afdian or buying the author a coffee.',
      sponsorAfdian: 'Sponsor on Afdian',
      sponsorGithub: 'Star on GitHub',
      sponsorQrCap: 'Buy the author a coffee',
      feedbackEyebrow: 'PUBLIC ROADMAP',
      feedbackTitle: 'Shape what ships next',
      feedbackDesc:
        'Every milestone comes from real artists. Submit feature ideas, report bugs without a GitHub account, and upvote the live roadmap.',
      feedbackCta: 'Feedback & Live Roadmap',
      feedbackLink: '/en/feedback/',
      communityEyebrow: 'ARTIST COMMUNITY',
      communityTitle: 'Join the Colorink QQ Group',
      communityDesc:
        'Swap color palettes, ask sync setup questions, and get early test builds with fellow digital painters.',
      copyGroup: 'Copy Group ID',
      copiedGroup: 'Copied 1108560464'
    }
  }
  return {
    versionTag: 'v1.8.26 现已发布',
    versionHighlights: '月牙对比 · SV Lock · 中间色混色',
    versionLink: '/guide/palette-and-harmony',
    heroTitlePrefix: '专为画师打造的',
    heroTitleAccent: '桌面色彩工作台',
    heroSubtitle:
      '全屏像素放大镜、六大高精度色空间、SAI 风格中间色混色、多区域硬件 OKLCh 灰度滤镜，以及毫秒级 CSP / PS / SAI2 / PhotoCraft 笔刷同步 —— 安装即用或绿色便携，开箱即画。',
    ctaDownload: '免费下载 Windows 版',
    ctaDownloadLink: '/download/',
    ctaStart: '3 分钟快速上手',
    ctaStartLink: '/guide/getting-started',
    ctaGithub: 'GitHub',
    metrics: [
      { value: '1.05e-9', label: 'Float RGB 色彩精度' },
      { value: '< 6 ms', label: '毫秒级画笔同步' },
      { value: '64 区域', label: 'DComp 硬件灰度' },
      { value: 'GPL-3.0', label: '安装版与便携版' }
    ],
    heroChips: [
      { title: 'SV Lock', sub: '跨色空间明度/饱和度锁定' },
      { title: '月牙对比', sub: '30% 无缝滑出 · 一键还原' },
      { title: '中间色混色', sub: 'OKLab 平滑与阶梯双模式' }
    ],
    showcaseEyebrow: 'FEATURE SHOWCASE',
    showcaseTitle: '每一处细节，都为真实作画而生',
    showcaseSub:
      '以下均为 Colorink v1.8.23 实机高分渲染截图。点击标签切换功能场景，点击图片即可全屏高清查看界面细节。',
    zoomHint: '点击全屏高清查看',
    readGuide: '查看完整指南',
    galleryTitle: '全功能视觉画廊',
    gallerySub: '点击任意卡片进入全屏高清预览，支持键盘方向键切换',
    bentoEyebrow: 'ENGINEERING & CRAFT',
    bentoTitle: '落笔第一笔，就能感受到的工程打磨',
    bentoSub:
      '不止于好看的色轮 —— 底层浮点色彩引擎、WinTab 压感零丢失防护与抗休眠全局热键，专为长时间高强度绘画打造。',
    syncEyebrow: 'SEAMLESS ECOSYSTEM',
    syncTitle: '与你热爱的绘画软件无缝协作',
    syncSub:
      '自动识别前台画布，毫秒级推送前景色 / 背景色 / 透明色，同时守护数位板 WinTab 压感与焦点。',
    syncMore: '查看完整同步矩阵与配置教程',
    syncMoreLink: '/sync/overview',
    sponsorEyebrow: 'OPEN SOURCE & FREE',
    sponsorTitle: '支持开源，让好工具持续进化',
    sponsorDesc:
      'Colorink 基于 GPL-3.0 协议完全免费开源。如果它让你的插画与设计更顺手，欢迎通过爱发电赞助或扫码请作者喝杯咖啡。',
    sponsorAfdian: '前往爱发电赞助',
    sponsorGithub: '在 GitHub 上 Star',
    sponsorQrCap: '扫码请作者喝杯咖啡',
    feedbackEyebrow: 'PUBLIC ROADMAP',
    feedbackTitle: '提出需求，见证功能落地',
    feedbackDesc:
      '无需 GitHub 账号即可直接提交建议或 Bug 反馈，并在实时路线图看板中为你期待的新特性投票。',
    feedbackCta: '前往反馈与进度看板',
    feedbackLink: '/feedback/',
    communityEyebrow: 'ARTIST COMMUNITY',
    communityTitle: '加入 Colorink 画师交流群',
    communityDesc:
      '交流调色工作流、解决软件同步配置问题、第一时间体验测试新版本。',
    copyGroup: '复制群号',
    copiedGroup: '已复制 1108560464'
  }
})

const showcases = computed(() => {
  if (isEn.value) {
    return [
      {
        id: 'engine',
        tab: 'Color Engine & LAB',
        badge: '5 Modules · 5 Harmonies',
        title: 'Five Color Modules & Circulant LAB Harmony',
        desc: 'Switch effortlessly between HSV, VHSV, HLS, RGB, and OKLCh wheels or flip to the smooth Circulant LAB Disc with five classic harmony skeletons (Complementary, Split, Analogous, Triadic, Rectangle).',
        bullets: [
          'Instant module tab bar (HSV / VHSV / HLS / RGB / LCH / LAB / OKLab)',
          'Inverse-kinematic harmony dragging with 5px stylus anti-jitter',
          'Smart gamut-boundary snapping & real-time lightness gamut mask'
        ],
        image: '/shots/color-engine.webp',
        link: '/en/guide/palette-and-harmony'
      },
      {
        id: 'mixer',
        tab: 'Mixer · Compare · SV Lock',
        badge: 'New in v1.8.21–23',
        title: 'SAI-Style Color Mixer, Crescent Compare & SV Lock',
        desc: 'Three flagship painting upgrades working in harmony: mix intermediate tones in OKLab/OKLCh (smooth or stepped), compare & revert edits via the seamless crescent swatch, and sweep hues without shifting perceptual value.',
        bullets: [
          'Up to 20 mixer rows with sRGB / OKLab / LAB / OKLCh interpolation & 2–32 steps',
          '30% seamless crescent color compare with hover one-click exact revert',
          'Cross-space SV Lock keeps visual lightness & chroma anchored while sweeping hue'
        ],
        image: '/shots/mixer-compare-svlock.webp',
        link: '/en/guide/palette-and-harmony'
      },
      {
        id: 'magnifier',
        tab: 'Global Magnifier',
        badge: '2×–20× · Multi-Pixel',
        title: 'Full-Screen Pixel Magnifier & Multi-Pixel Averaging',
        desc: 'Summon anywhere with Ctrl+Alt+Q. Captures off-screen with zero self-interference across mixed-DPI monitors, offering 1×1 / 3×3 / 5×5 average sampling and a clean focusless shortcut HUD.',
        bullets: [
          'Press 1 / 2 / 3 or R to switch 1×1, 3×3, 5×5 multi-pixel average sampling',
          'Hold Alt to freeze live video/UI, Shift to lock axis, Ctrl+Click for rapid multi-pick',
          'Live HEX & RGB readout with native per-monitor HiDPI accuracy'
        ],
        image: '/shots/magnifier-picking.webp',
        link: '/en/guide/color-picking'
      },
      {
        id: 'grayscale',
        tab: 'Multi-Region Grayscale',
        badge: 'Rust DComp · <1ms',
        title: 'Hardware Multi-Region OKLCh Grayscale Filter',
        desc: 'Audit your value hierarchy instantly without creating temporary B&W layers. Powered by a zero-allocation Rust DirectComposition engine supporting fullscreen, per-monitor, and up to 64 custom interactive regions.',
        bullets: [
          'True OKLCh perceptual lightness accurately reflects yellow vs. blue visual values',
          'Inspect up to 64 custom canvas regions in B&W while keeping color references intact',
          'Zero input blocking — paint directly inside the grayscale view (Ctrl+Alt+D / G)'
        ],
        image: '/shots/grayscale-regions.webp',
        link: '/en/guide/grayscale-filter'
      },
      {
        id: 'floating',
        tab: 'Translucent & Floating',
        badge: '0%–100% Opacity',
        title: 'Translucent Canvas Floating, Tear-Off Panels & Pen Popup',
        desc: 'Fade the window chrome all the way to 0% so only the pure opaque color wheel floats over your artwork. Tear off any slider, mixer, history, or wheel into an independent pinned window — or summon it right at your pen tip.',
        bullets: [
          'Stepless 0%–100% chrome opacity; color wheels & swatches stay 100% pure opaque',
          'CSP-style temporary pen-tip popup: summon at cursor, click outside to auto-hide',
          'Live translucent tear-off preview cards, 4-edge docking & auto-hide on app menus'
        ],
        image: '/shots/floating-translucent.webp',
        link: '/en/guide/floating-and-layout'
      },
      {
        id: 'themes',
        tab: 'Themes & 10-Page Settings',
        badge: 'Custom Skins',
        title: 'Adaptive Studio Skins & 10-Category Control Center',
        desc: 'Blend Colorink seamlessly into Photoshop, CSP, or SAI2 with four built-in slider/border styles, auto-matching contrast palettes, or eyedropper-sampled custom UI skins.',
        bullets: [
          'Black, Gray, White, Auto-match, and Eyedropper screen-sampled custom themes',
          '4 slider & border themes (Default / CSP / SAI / PS) with tabbed or stacked layouts',
          '10 cleanly organized settings categories with bilingual Chinese / English UI'
        ],
        image: '/shots/themes-and-settings.webp',
        link: '/en/guide/floating-and-layout'
      }
    ]
  }
  return [
    {
      id: 'engine',
      tab: '色彩引擎 & LAB',
      badge: '5 大模块 · 5 种调和',
      title: '五大色彩空间模块与 LAB 环形和谐色盘',
      desc: '内置 HSV、VHSV、HLS、RGB、OKLCh 五种专业色轮模块，一键切换平滑环状 LAB 色盘与五大经典和弦配色骨架（互补、补色分割、类似色、三色、矩形），全精度丝滑渲染。',
      bullets: [
        '取色区顶部多模块标签栏，支持拖拽排序与滚轮快速切换',
        '副锚点逆向骨架联动 + 5px 数位板防抖，笔尖点按不飘移',
        '实时有效色域边界吸附与纵向明度色域遮罩双向同步'
      ],
      image: '/shots/color-engine.webp',
      link: '/guide/palette-and-harmony'
    },
    {
      id: 'mixer',
      tab: '混色 · 月牙 · 锁定',
      badge: 'v1.8.21–23 重磅新增',
      title: 'SAI 中间色混色 · 月牙新旧对比 · 跨空间 SV Lock',
      desc: '三大画师级调色利器协同配合：用 OKLab/OKLCh 调出干净自然的中间色过渡，调色瞬间月牙对比原色并悬停一键还原，锁定明度/饱和度后扫动色相永不破坏素描关系。',
      bullets: [
        '中间色面板支持最多 20 行、sRGB/OKLab/LAB/OKLCh 插值与 2–32 阶梯分段',
        '前景色 30% 无缝月牙滑出对比，悬停点击一键恢复调整前精确原色',
        'SV Lock 跨色彩空间投影求解，宽色域保留目标值不降饱和'
      ],
      image: '/shots/mixer-compare-svlock.webp',
      link: '/guide/palette-and-harmony'
    },
    {
      id: 'magnifier',
      tab: '全屏像素放大镜',
      badge: '2×–20× · 多像素采样',
      title: '全屏像素级放大镜与多像素均值采样',
      desc: '任意界面按 Ctrl+Alt+Q 零干扰呼出，完美适配多显示器与不同缩放比例（DPR）。支持 1×1 / 3×3 / 5×5 均值采样、Ctrl 连续取色与无焦点快捷键提示浮层。',
      bullets: [
        '按 1 / 2 / 3 或 R 键即时切换 1×1、3×3、5×5 多像素平均采样',
        '按住 Alt 冻结动态画面，Shift 锁水平/垂直轴，Space 临时隐藏准星',
        '取色后瞬时唤醒同步线程，下笔第一笔绝不色偏'
      ],
      image: '/shots/magnifier-picking.webp',
      link: '/guide/color-picking'
    },
    {
      id: 'grayscale',
      tab: '多区域硬件灰度',
      badge: 'Rust DComp · <1ms',
      title: '多区域硬件加速 OKLCh 感知灰度滤镜',
      desc: '无需在绘画软件中新建临时黑白图层，基于 Rust DirectComposition 零分配引擎，亚毫秒级切换全屏、指定数位屏或最多 64 个自定义局部区域的科学黑白视图。',
      bullets: [
        'OKLCh 感知等明度模型，真实还原纯黄与深蓝的人眼素描明度',
        '支持在画布上自由框选最多 64 个独立灰度区域，边看全彩参考边查黑白灰',
        '鼠标与数位板完全穿透，黑白状态下直接落笔修画（Ctrl+Alt+D / G）'
      ],
      image: '/shots/grayscale-regions.webp',
      link: '/guide/grayscale-filter'
    },
    {
      id: 'floating',
      tab: '半透明悬浮 & 浮窗',
      badge: '0%–100% 透明',
      title: '半透明画布悬浮 · 独立浮窗 · CSP 式笔尖弹出',
      desc: '窗口背景 0%–100% 无级调节，0% 时外框完全隐形仅留纯净色盘浮在画布上；色轮、混色、历史、滑条均可双击浮出为独立置顶窗，并支持热键在笔尖临时弹出、点外部自动弹回。',
      bullets: [
        '仅窗口底板与边框变透，色轮、色块与滑块始终 100% 不透明不掺底色',
        '实时半透明拖出预览卡片、四向边缘停靠槽与独立浮窗快捷键',
        '支持绘画软件展开下拉/右键菜单时自动临时隐藏，绝不挡菜单'
      ],
      image: '/shots/floating-translucent.webp',
      link: '/guide/floating-and-layout'
    },
    {
      id: 'themes',
      tab: '主题皮肤 & 10 类设置',
      badge: '吸管定制皮肤',
      title: '自适应软件皮肤与 10 大精细分类设置中心',
      desc: '内置深邃黑、中灰、纯净白、自动跟随与「屏幕吸管定制皮肤」，搭配默认 / CSP / SAI / PS 四套滑块与边框风格，无缝融入你的绘画工作区。',
      bullets: [
        '统一对比度衍生引擎，明暗与任意吸管肤色下文字与轨道始终锐利',
        '支持滑块组分页签（Tabs）叠放与无环极简切片（Ringless）模式',
        '10 大精细分类设置页 + 46 项悬停提示 + 中英双语即时切换'
      ],
      image: '/shots/themes-and-settings.webp',
      link: '/guide/floating-and-layout'
    }
  ]
})

const bentoCards = computed(() => {
  if (isEn.value) {
    return [
      {
        span: 'wide',
        tag: 'COLOR SCIENCE',
        title: 'Float RGB Bridge & Unified 6-Space Color Model',
        desc: 'Upgraded from 8-bit integer truncation to untruncated 64-bit floating-point RGB (~1.05e-9 precision). sRGB, HSV, HSL, CIELAB, OKLab, and OKLCh converge into one immutable snapshot with zero round-trip hue drift.',
        accent: 'spectrum'
      },
      {
        span: 'normal',
        tag: 'STYLUS & WINTAB',
        title: 'Zero First-Stroke Pressure Loss',
        desc: 'Photoshop writes through ActionManager photoshopPicker events with StylusFocusGuard & MA_NOACTIVATE — preserving Wacom, Huion, and XP-Pen WinTab pressure on your very first stroke.'
      },
      {
        span: 'normal',
        tag: 'RESILIENT INPUT',
        title: 'Sleep-Proof Global Hooks & Pen Keys',
        desc: 'Custom Win32 low-level hook transport recovers cleanly from sleep, lock, and UAC. Bind mouse side buttons or stylus keys with smart taskbar/tray zone filtering.'
      },
      {
        span: 'normal',
        tag: 'INLINE READOUT',
        title: 'Click-to-Cycle Readout & Focusless Copy',
        desc: 'View live RGB, HSV, HLS, LAB, OKLab, OKLCh, or HEX right inside the wheel or floating pane. Right-click to copy any code without stealing keyboard focus.'
      },
      {
        span: 'normal',
        tag: 'WORKFLOW FLOW',
        title: 'Pen-Tip Popup & Menu Auto-Hide',
        desc: 'Summon Colorink or any floating panel straight to your cursor and click outside to dismiss. Automatically hides when your painting app opens a dropdown menu.'
      },
      {
        span: 'wide',
        tag: 'RELIABILITY',
        title: 'Installer & Portable Builds · No-Admin Setup · SHA-256 Auto-Update',
        desc: 'Run cleanly on Windows 10/11 with zero Python dependencies — choose the per-user/all-users Windows Installer or portable EXE/ZIP. Includes HKCU no-UAC autostart, atomic config protection, single-instance lock, and SHA-256 verified updates.',
        accent: 'pills',
        pills: ['Windows 10 / 11 64-bit', 'No Admin Autostart', 'SHA-256 Verified Update', '1-Click Diagnostics', 'GPL-3.0 Open Source']
      }
    ]
  }
  return [
    {
      span: 'wide',
      tag: 'COLOR SCIENCE',
      title: 'Float RGB 高精度色彩桥梁 · 六大色空间零漂移',
      desc: '色彩中转由 8-bit 整数全面升级为未截断高精度浮点 RGB（误差低至 1.05e-9）。sRGB / HSV / HSL / CIELAB / OKLab / OKLCh 收敛为单一不可变快照，彻底消除往返转换导致的色相漂移与灰阶丢色相。',
      accent: 'spectrum'
    },
    {
      span: 'normal',
      tag: 'STYLUS & WINTAB',
      title: 'WinTab 首笔压感零丢失防护',
      desc: 'Photoshop 走内置 ActionManager 取色事件，配合无焦点窗口与笔尖焦点守卫，彻底根治 Wacom / 绘王 / XP-Pen 切色后第一笔丢压感或吃点击。'
    },
    {
      span: 'normal',
      tag: 'RESILIENT INPUT',
      title: '抗休眠 Win32 热键 · 支持笔键与侧键',
      desc: '重构底层钩子传输层，休眠/锁屏/UAC 恢复后热键永不静默失效；支持鼠标侧键与数位笔按键，智能排除任务栏与托盘防遮挡菜单。'
    },
    {
      span: 'normal',
      tag: 'INLINE READOUT',
      title: '内嵌实时色值读数 · 无焦点复制',
      desc: '在色轮、LAB 与独立浮窗内直接显示实时色值，左键循环切换 RGB / HSV / HLS / LAB / OKLab / OKLCh / HEX，右键无焦点一键复制。'
    },
    {
      span: 'normal',
      tag: 'WORKFLOW FLOW',
      title: 'CSP 式笔尖弹出 · 菜单自动避让',
      desc: '主窗与每个浮窗均可绑定独立快捷键在光标居中弹出，点击画布外部自动弹回；检测到绘画软件弹出下拉菜单时自动临时让路。'
    },
    {
      span: 'wide',
      tag: 'RELIABILITY',
      title: '安装版与绿色便携兼备 · 免提权自启 · SHA-256 自动更新',
      desc: '无需 Python 与运行库，提供可选作用域 Windows 安装程序及单文件/目录绿色版；采用 HKCU 当前用户自启零 UAC 弹窗；内置单实例锁、原子配置保护、一键复制诊断信息与 SHA-256 校验自动更新。',
      accent: 'pills',
      pills: ['Win 10 / 11 64 位', '免管理员自启', 'SHA-256 校验更新', '一键诊断复制', 'GPL-3.0 开源']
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
        protocol: 'Companion QR · 5.5–7.5ms',
        versions: 'v1.x – v5.x',
        desc: 'Official smartphone TCP protocol with auto QR scan (auto-hides overlapping windows) & smart reconnect.',
        caps: ['FG & BG Two-Way', 'Transparent Eraser', 'No Admin Rights'],
        link: '/en/sync/csp'
      },
      {
        name: 'Adobe Photoshop',
        short: 'Ps',
        color: '#31a8ff',
        protocol: 'ActionManager CEP · 25ms',
        versions: 'CC 2015 – 2026+',
        desc: 'Privilege-free user-directory CEP bridge using native photoshopPicker events so WinTab pressure stays intact.',
        caps: ['FG & BG Two-Way', 'WinTab Safe', 'Multi-Instance PID'],
        link: '/en/sync/photoshop'
      },
      {
        name: 'PaintTool SAI 2',
        short: 'SAI',
        color: '#10b981',
        protocol: 'Memory Injection',
        versions: '64-bit / 2026',
        desc: 'Direct brush-color injection with automatic HSV/VHSV/HSL panel detection and live gradient UI refresh.',
        caps: ['Live Wheel Sync', 'Auto Mode Detect', 'Zero Plugin Setup'],
        link: '/en/sync/sai2'
      },
      {
        name: 'UDM PAINT',
        short: 'UDM',
        color: '#f59e0b',
        protocol: 'Memory Dual-Slot',
        versions: '4.0 Pro / EX',
        desc: 'Out-of-the-box detection with full primary & secondary slots, active slot tracking, and transparent color sync.',
        caps: ['FG & BG Two-Way', 'Transparent Eraser', 'Zero Plugin Setup'],
        link: '/en/sync/sai2'
      }
    ]
  }
  return [
    {
      name: 'CLIP STUDIO PAINT',
      short: 'CSP',
      color: '#6d5ae8',
      protocol: 'Companion 扫码 · 5.5–7.5ms',
      versions: 'v1.x – v5.x 全版本',
      desc: '官方连接智能手机 TCP 协议，自动避让扫码、断线无焦点重连提示，版本升级终身免折腾。',
      caps: ['前景/背景双向', '原生透明色橡皮', '免提权运行'],
      link: '/sync/csp'
    },
    {
      name: 'Adobe Photoshop',
      short: 'Ps',
      color: '#31a8ff',
      protocol: 'ActionManager CEP · 25ms',
      versions: 'CC 2015 – 2026+',
      desc: '单一用户级 CEP 扩展通吃正版与便携版，走内置取色通道彻底保护 WinTab 压感与画笔动态。',
      caps: ['前景/背景双向', 'WinTab 首笔无损', '多实例 PID 路由'],
      link: '/sync/photoshop'
    },
    {
      name: 'PaintTool SAI 2',
      short: 'SAI',
      color: '#10b981',
      protocol: '内存极速注入',
      versions: '64 位 / 2026 版',
      desc: '直接写入画笔色槽，自动识别 HSV/VHSV/HSL 面板模式，色轮与滑条渐变实时跟随刷新。',
      caps: ['色轮与滑条联动', '颜色级模式识别', '零插件开箱即用'],
      link: '/sync/sai2'
    },
    {
      name: '优动漫 PAINT (UDM)',
      short: 'UDM',
      color: '#f59e0b',
      protocol: '内存双色槽同步',
      versions: '4.0 Pro / EX',
      desc: '自动识别国行优动漫，完整支持主副双色槽、当前激活槽位与透明色板双向实时同步。',
      caps: ['前景/背景双向', '透明色板同步', '零插件开箱即用'],
      link: '/sync/sai2'
    }
  ]
})

const activeTab = ref(0)
const currentShowcase = computed(() => showcases.value[activeTab.value] || showcases.value[0])

// Full-screen HD Lightbox state
const lightboxIndex = ref(-1)
const lightboxOpen = computed(() => lightboxIndex.value >= 0)
const lightboxItem = computed(() =>
  lightboxIndex.value >= 0 ? showcases.value[lightboxIndex.value] : null
)

function openLightbox(idx) {
  lightboxIndex.value = idx
  if (typeof document !== 'undefined') {
    document.body.style.overflow = 'hidden'
  }
}

function closeLightbox() {
  lightboxIndex.value = -1
  if (typeof document !== 'undefined') {
    document.body.style.overflow = ''
  }
}

function stepLightbox(delta) {
  if (lightboxIndex.value < 0) return
  const total = showcases.value.length
  lightboxIndex.value = (lightboxIndex.value + delta + total) % total
}

function onKeyDown(e) {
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
  if (typeof document !== 'undefined') {
    document.body.style.overflow = ''
  }
})
</script>

<template>
  <div class="ck-landing">
    <!-- ==================== 1. EDITORIAL SPLIT HERO ==================== -->
    <section class="ck-hero">
      <div class="ck-hero__grid">
        <div class="ck-hero__copy">
          <a class="ck-release-pill" :href="withBase(copy.versionLink)">
            <span class="ck-release-pill__dot"></span>
            <span class="ck-release-pill__ver">{{ copy.versionTag }}</span>
            <span class="ck-release-pill__sep">·</span>
            <span class="ck-release-pill__note">{{ copy.versionHighlights }}</span>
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

            <a class="ck-cta ck-cta--glass" :href="withBase(copy.ctaStartLink)">
              <span>{{ copy.ctaStart }}</span>
              <svg class="ck-ic" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                <path d="M4.5 10H15.5M15.5 10L11 5.5M15.5 10L11 14.5" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </a>

            <a
              class="ck-cta ck-cta--link"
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
          <div class="ck-hero__glow" aria-hidden="true"></div>
          <img
            class="ck-hero__img"
            :src="withBase('/shots/hero-stage.webp')"
            alt="Colorink v1.8.23 Desktop Studio — LAB Circulant Disc, HSV SV Lock, OKLCh & Intermediate Mixer"
            @click="openLightbox(1)"
          />
          <div class="ck-float-chip ck-float-chip--tl">
            <span class="ck-chip-dot" style="--dot:#7c65ff"></span>
            <div>
              <strong>{{ copy.heroChips[0].title }}</strong>
              <span>{{ copy.heroChips[0].sub }}</span>
            </div>
          </div>
          <div class="ck-float-chip ck-float-chip--tr">
            <span class="ck-chip-dot" style="--dot:#f27252"></span>
            <div>
              <strong>{{ copy.heroChips[1].title }}</strong>
              <span>{{ copy.heroChips[1].sub }}</span>
            </div>
          </div>
          <div class="ck-float-chip ck-float-chip--br">
            <span class="ck-chip-dot" style="--dot:#36bab6"></span>
            <div>
              <strong>{{ copy.heroChips[2].title }}</strong>
              <span>{{ copy.heroChips[2].sub }}</span>
            </div>
          </div>
        </div>
      </div>
    </section>

    <!-- ==================== 2. INTERACTIVE FEATURE SHOWCASE ==================== -->
    <section class="ck-sec" id="showcase">
      <div class="ck-sec__head">
        <span class="ck-eyebrow">{{ copy.showcaseEyebrow }}</span>
        <h2 class="ck-sec__title">{{ copy.showcaseTitle }}</h2>
        <p class="ck-sec__sub">{{ copy.showcaseSub }}</p>
      </div>

      <!-- Interactive Pill Switcher -->
      <div class="ck-tabs" role="tablist">
        <button
          v-for="(item, idx) in showcases"
          :key="item.id"
          type="button"
          role="tab"
          class="ck-tab"
          :class="{ 'is-active': activeTab === idx }"
          :aria-selected="activeTab === idx"
          @click="activeTab = idx"
        >
          <span class="ck-tab__idx">0{{ idx + 1 }}</span>
          <span>{{ item.tab }}</span>
        </button>
      </div>

      <!-- Active Spotlight Frame -->
      <div class="ck-spotlight">
        <div class="ck-spotlight__media" @click="openLightbox(activeTab)">
          <img
            :key="currentShowcase.image"
            :src="withBase(currentShowcase.image)"
            :alt="currentShowcase.title"
            class="ck-spotlight__img"
          />
          <button type="button" class="ck-zoom-pill" :aria-label="copy.zoomHint">
            <svg class="ck-ic-sm" viewBox="0 0 20 20" fill="none" aria-hidden="true">
              <path d="M12.5 3.5H16.5V7.5M7.5 16.5H3.5V12.5M16.5 3.5L11.5 8.5M3.5 16.5L8.5 11.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
            <span>{{ copy.zoomHint }}</span>
          </button>
        </div>

        <div class="ck-spotlight__info">
          <span class="ck-badge">{{ currentShowcase.badge }}</span>
          <h3 class="ck-spotlight__title">{{ currentShowcase.title }}</h3>
          <p class="ck-spotlight__desc">{{ currentShowcase.desc }}</p>
          <ul class="ck-bullet-list">
            <li v-for="b in currentShowcase.bullets" :key="b">
              <svg class="ck-check" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                <path d="M3.5 8.5L6.5 11.5L12.5 4.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
              <span>{{ b }}</span>
            </li>
          </ul>
          <a class="ck-inline-link" :href="withBase(currentShowcase.link)">
            <span>{{ copy.readGuide }}</span>
            <svg class="ck-ic-sm" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path d="M3.5 8H12.5M12.5 8L8.5 4M12.5 8L8.5 12" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </a>
        </div>
      </div>

      <!-- Complete 6-Card Visual Gallery Strip -->
      <div class="ck-gallery-head">
        <h3>{{ copy.galleryTitle }}</h3>
        <span>{{ copy.gallerySub }}</span>
      </div>
      <div class="ck-gallery-grid">
        <button
          v-for="(item, idx) in showcases"
          :key="item.id"
          type="button"
          class="ck-gal-card"
          :class="{ 'is-selected': activeTab === idx }"
          @click="activeTab = idx; openLightbox(idx)"
        >
          <div class="ck-gal-card__thumb">
            <img :src="withBase(item.image)" :alt="item.title" loading="lazy" />
            <span class="ck-gal-card__badge">{{ item.badge }}</span>
          </div>
          <div class="ck-gal-card__meta">
            <strong>{{ item.tab }}</strong>
            <span>{{ item.title }}</span>
          </div>
        </button>
      </div>
    </section>

    <!-- ==================== 3. ARCHITECTURAL BENTO GRID ==================== -->
    <section class="ck-sec">
      <div class="ck-sec__head">
        <span class="ck-eyebrow">{{ copy.bentoEyebrow }}</span>
        <h2 class="ck-sec__title">{{ copy.bentoTitle }}</h2>
        <p class="ck-sec__sub">{{ copy.bentoSub }}</p>
      </div>

      <div class="ck-bento">
        <article
          v-for="(card, idx) in bentoCards"
          :key="card.title"
          class="ck-bento-card"
          :class="{ 'ck-bento-card--wide': card.span === 'wide' }"
        >
          <div class="ck-bento-card__top">
            <span class="ck-bento-tag">{{ card.tag }}</span>
            <span class="ck-bento-num">0{{ idx + 1 }}</span>
          </div>
          <h3>{{ card.title }}</h3>
          <p>{{ card.desc }}</p>

          <div v-if="card.accent === 'spectrum'" class="ck-spectrum-bar" aria-hidden="true">
            <div class="ck-spectrum-bar__track"></div>
            <div class="ck-spectrum-bar__labels">
              <span>sRGB</span>
              <span>HSV</span>
              <span>HSL</span>
              <span>CIELAB</span>
              <span>OKLab</span>
              <span>OKLCh</span>
            </div>
          </div>

          <div v-if="card.accent === 'pills'" class="ck-pill-row">
            <span v-for="p in card.pills" :key="p" class="ck-mini-pill">{{ p }}</span>
          </div>
        </article>
      </div>
    </section>

    <!-- ==================== 4. PAINTING APP SYNC MATRIX ==================== -->
    <section class="ck-sec">
      <div class="ck-sec__head">
        <span class="ck-eyebrow">{{ copy.syncEyebrow }}</span>
        <h2 class="ck-sec__title">{{ copy.syncTitle }}</h2>
        <p class="ck-sec__sub">{{ copy.syncSub }}</p>
      </div>

      <div class="ck-sync-matrix">
        <a
          v-for="app in syncApps"
          :key="app.name"
          class="ck-app-card"
          :href="withBase(app.link)"
        >
          <div class="ck-app-card__head">
            <span class="ck-app-monogram" :style="{ '--app-c': app.color }">{{ app.short }}</span>
            <div>
              <h3>{{ app.name }}</h3>
              <span class="ck-app-ver">{{ app.versions }}</span>
            </div>
          </div>

          <div class="ck-app-proto">{{ app.protocol }}</div>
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

    <!-- ==================== 5. SUPPORT, ROADMAP & COMMUNITY BENTO ==================== -->
    <section class="ck-sec ck-sec--last">
      <div class="ck-eco-grid">
        <!-- Left Featured Sponsor Card -->
        <div class="ck-eco-card ck-eco-card--sponsor">
          <div class="ck-eco-sponsor-body">
            <span class="ck-eyebrow">{{ copy.sponsorEyebrow }}</span>
            <h2>{{ copy.sponsorTitle }}</h2>
            <p>{{ copy.sponsorDesc }}</p>
            <div class="ck-eco-actions">
              <a
                class="ck-cta ck-cta--afdian"
                href="https://afdian.com/a/touyimoyuebai"
                target="_blank"
                rel="noopener"
              >
                <svg class="ck-ic" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                  <path d="M11 2.5L4.5 11.2H10L9 17.5L15.5 8.8H10L11 2.5Z" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" />
                </svg>
                <span>{{ copy.sponsorAfdian }}</span>
              </a>
              <a
                class="ck-cta ck-cta--glass"
                href="https://github.com/yuebai777/colorink"
                target="_blank"
                rel="noopener"
              >
                <span>{{ copy.sponsorGithub }}</span>
              </a>
            </div>
          </div>
          <div class="ck-qr-frame">
            <img :src="withBase('/buy-me-a-coffee.jpg')" :alt="copy.sponsorQrCap" />
            <span>{{ copy.sponsorQrCap }}</span>
          </div>
        </div>

        <!-- Right Column: Feedback + Community -->
        <div class="ck-eco-stack">
          <div class="ck-eco-card ck-eco-card--feedback">
            <span class="ck-eyebrow">{{ copy.feedbackEyebrow }}</span>
            <h3>{{ copy.feedbackTitle }}</h3>
            <p>{{ copy.feedbackDesc }}</p>
            <a class="ck-cta ck-cta--soft" :href="withBase(copy.feedbackLink)">
              <span>{{ copy.feedbackCta }}</span>
              <svg class="ck-ic-sm" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                <path d="M3.5 8H12.5M12.5 8L8.5 4M12.5 8L8.5 12" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </a>
          </div>

          <div class="ck-eco-card ck-eco-card--qq">
            <div class="ck-qq-info">
              <span class="ck-eyebrow">{{ copy.communityEyebrow }}</span>
              <h3>{{ copy.communityTitle }}</h3>
              <p>{{ copy.communityDesc }}</p>
              <div class="ck-qq-row">
                <code class="ck-qq-code">1108560464</code>
                <button type="button" class="ck-copy-btn" @click="copyGroupId">
                  {{ copied ? copy.copiedGroup : copy.copyGroup }}
                </button>
              </div>
            </div>
            <div class="ck-qr-frame ck-qr-frame--sm">
              <img :src="withBase('/community-qrcode.jpg')" alt="Colorink QQ Group 1108560464" />
            </div>
          </div>
        </div>
      </div>
    </section>

    <!-- ==================== HD LIGHTBOX MODAL ==================== -->
    <Teleport to="body">
      <div
        v-if="lightboxOpen && lightboxItem"
        class="ck-lightbox"
        role="dialog"
        aria-modal="true"
        :aria-label="lightboxItem.title"
        @click.self="closeLightbox"
      >
        <div class="ck-lightbox__inner">
          <button type="button" class="ck-lb-close" aria-label="Close" @click="closeLightbox">
            <svg viewBox="0 0 20 20" fill="none">
              <path d="M5 5L15 15M15 5L5 15" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" />
            </svg>
          </button>

          <button type="button" class="ck-lb-nav ck-lb-nav--prev" aria-label="Previous" @click="stepLightbox(-1)">
            <svg viewBox="0 0 20 20" fill="none">
              <path d="M12.5 4.5L7 10L12.5 15.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>

          <figure class="ck-lb-figure">
            <img :src="withBase(lightboxItem.image)" :alt="lightboxItem.title" />
            <figcaption>
              <div>
                <span class="ck-badge">{{ lightboxItem.badge }}</span>
                <strong>{{ lightboxItem.title }}</strong>
                <p>{{ lightboxItem.desc }}</p>
              </div>
              <span class="ck-lb-counter">{{ lightboxIndex + 1 }} / {{ showcases.length }}</span>
            </figcaption>
          </figure>

          <button type="button" class="ck-lb-nav ck-lb-nav--next" aria-label="Next" @click="stepLightbox(1)">
            <svg viewBox="0 0 20 20" fill="none">
              <path d="M7.5 4.5L13 10L7.5 15.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
        </div>
      </div>
    </Teleport>
  </div>
</template>
