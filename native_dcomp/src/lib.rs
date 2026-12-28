// DComp Zero-Copy Grayscale Filter Engine
// High-performance, zero-latency desktop grayscale filter via D3D11, DXGI Desktop Duplication, and DirectComposition.
// Features a decoupled Producer-Consumer architecture:
// - Producer: Dedicated Capture Thread per screen pulling frames via DXGI Desktop Duplication and copying into GPU ping-pong texture in VRAM (~0.05ms)
// - Consumer: Dedicated Render Thread that owns the HWNDs, applies OKLCh / Luma HLSL shaders, pumps window messages, and presents via DirectComposition SwapChain
// - Input Transparency: Window procedure returns HTTRANSPARENT, and extended styles exclude the overlay from capture (WDA_EXCLUDEFROMCAPTURE)

#![allow(non_snake_case)]

mod geometry;
mod picker;
mod shader;

use geometry::{
    append_unique_rect, changed_bgra_band, changed_gray_band, compute_screen_target_rects,
    intersect_rect, mirror_rect_in_bounds, rotation_code, OutputTransform, PendingDirty, Vertex,
    MAX_DIRTY_RECTS, MAX_REGIONS,
};
pub use geometry::RegionRect;
use shader::{
    is_grayscale_mode, normalize_mode, MODE_COUNT, MODE_MIRROR_H, PS_DXBC, VS_DXBC,
};

use std::ffi::c_void;

use std::sync::atomic::{AtomicBool, AtomicI32, AtomicU32, AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

fn lock_unpoisoned<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

fn device_name_from_desc(desc: &DXGI_OUTPUT_DESC) -> String {
    let end = desc
        .DeviceName
        .iter()
        .position(|&c| c == 0)
        .unwrap_or(desc.DeviceName.len());
    String::from_utf16_lossy(&desc.DeviceName[..end])
}

fn natural_display_number(device_name: &str) -> u32 {
    let trimmed = device_name.trim();
    let digit_start = trimmed
        .rfind(|c: char| !c.is_ascii_digit())
        .map(|i| i + 1)
        .unwrap_or(0);
    if digit_start < trimmed.len() {
        trimmed[digit_start..].parse::<u32>().unwrap_or(u32::MAX)
    } else {
        u32::MAX
    }
}

/// Canonical monitor order shared by topology capture, target index matching,
/// and `dcomp_filter_get_screen_info` / Python screen enumeration:
/// 1. Primary monitor `(left == 0 && top == 0)` always comes first (index 0).
/// 2. Remaining monitors sorted by natural GDI device number (`DISPLAY1`, `DISPLAY2`, `DISPLAY10`).
/// 3. Final tie-breaker by desktop `(left, top)`.
fn canonical_output_sort_key(rect: &RECT, device_name: &str) -> (bool, u32, String, i32, i32) {
    let is_primary = rect.left == 0 && rect.top == 0;
    (
        !is_primary,
        natural_display_number(device_name),
        device_name.to_ascii_uppercase(),
        rect.left,
        rect.top,
    )
}

unsafe fn collect_attached_outputs(adapter: &IDXGIAdapter1) -> Vec<(IDXGIOutput, DXGI_OUTPUT_DESC)> {
    let mut outputs = Vec::new();
    let mut out_idx = 0;
    while let Ok(output) = adapter.EnumOutputs(out_idx) {
        if let Ok(desc) = output.GetDesc() {
            let r = desc.DesktopCoordinates;
            if desc.AttachedToDesktop.as_bool() && r.right > r.left && r.bottom > r.top {
                outputs.push((output, desc));
            }
        }
        out_idx += 1;
    }
    outputs.sort_by(|(_, a), (_, b)| {
        let ka = canonical_output_sort_key(&a.DesktopCoordinates, &device_name_from_desc(a));
        let kb = canonical_output_sort_key(&b.DesktopCoordinates, &device_name_from_desc(b));
        ka.cmp(&kb)
    });
    outputs
}

unsafe fn find_first_attached_outputs(factory: &IDXGIFactory1) -> Vec<(IDXGIOutput, DXGI_OUTPUT_DESC)> {
    let mut idx = 0;
    while let Ok(adapter) = factory.EnumAdapters1(idx) {
        let outputs = collect_attached_outputs(&adapter);
        if !outputs.is_empty() {
            return outputs;
        }
        idx += 1;
    }
    Vec::new()
}

type ExitPair = Arc<(Mutex<bool>, Condvar)>;
type CaptureThreadEntry = (JoinHandle<()>, ExitPair);
type AppliedRect = Option<(i32, i32, i32, i32)>;
type TargetRectTuple = (i32, i32, i32, i32, i32, i32);
type PendingCapture = (
    IDXGIOutput1,
    RECT,
    OutputTransform,
    ID3D11Texture2D,
    Arc<AtomicBool>,
    Arc<Mutex<PendingDirty>>,
    usize,
);

use windows::core::{s, Interface};
use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, RECT, WPARAM};
use windows::Win32::Graphics::Direct3D::*;
use windows::Win32::Graphics::Direct3D11::*;
use windows::Win32::Graphics::DirectComposition::*;
use windows::Win32::Graphics::Dxgi::Common::*;
use windows::Win32::Graphics::Dxgi::*;
use windows::Win32::Graphics::Gdi::{
    BeginPaint, EndPaint, GdiFlush, GetDC, ReleaseDC, SetDIBitsToDevice, BITMAPINFO, BITMAPINFOHEADER,
    BI_RGB, DIB_RGB_COLORS, PAINTSTRUCT,
};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::WindowsAndMessaging::*;

pub const WDA_EXCLUDEFROMCAPTURE: u32 = 0x00000011;
const DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2: isize = -4;

const ERR_NONE: u32 = 0;
const ERR_WDA_UNSUPPORTED: u32 = 1;
const ERR_DUPLICATE_OUTPUT: u32 = 2;
const ERR_D3D_INIT: u32 = 3;
const ERR_PRESENT: u32 = 4;
const ERR_TIMEOUT: u32 = 5;

const PRESENT_MODE_GDI: i32 = 0;
const PRESENT_MODE_SWAPCHAIN: i32 = 1;

const SESSION_JOIN_TIMEOUT: Duration = Duration::from_millis(800);
const CAPTURE_JOIN_TIMEOUT: Duration = Duration::from_millis(500);
const MAX_CONSECUTIVE_TOPOLOGY_REBUILDS: u32 = 5;
const TOPOLOGY_STABLE_RESET_SECS: u64 = 2;

extern "system" {
    fn OpenInputDesktop(dwflags: u32, finherit: i32, dwdesiredaccess: u32) -> isize;
    fn SetThreadDesktop(hdesktop: isize) -> i32;
    fn CloseDesktop(hdesktop: isize) -> i32;
    fn SetThreadDpiAwarenessContext(dpi_context: isize) -> isize;
    fn timeBeginPeriod(uperiod: u32) -> u32;
    fn timeEndPeriod(uperiod: u32) -> u32;
}

struct TimerPeriodGuard(bool);

impl TimerPeriodGuard {
    fn new() -> Self {
        Self(false)
    }

    fn set(&mut self, active: bool) {
        if active == self.0 {
            return;
        }
        unsafe {
            if active {
                let _ = timeBeginPeriod(1);
            } else {
                let _ = timeEndPeriod(1);
            }
        }
        self.0 = active;
    }
}

impl Drop for TimerPeriodGuard {
    fn drop(&mut self) {
        self.set(false);
    }
}

struct ExitSignal(Arc<(Mutex<bool>, Condvar)>);

impl ExitSignal {
    fn new_pair() -> (Self, Arc<(Mutex<bool>, Condvar)>) {
        let pair = Arc::new((Mutex::new(false), Condvar::new()));
        (Self(Arc::clone(&pair)), pair)
    }
}

impl Drop for ExitSignal {
    fn drop(&mut self) {
        let (lock, cv) = &*self.0;
        let mut done = lock_unpoisoned(lock);
        *done = true;
        cv.notify_all();
    }
}

struct TopologyRebuildLimiter {
    consecutive: u32,
    stable_since: Option<Instant>,
}

impl TopologyRebuildLimiter {
    fn new() -> Self {
        Self {
            consecutive: 0,
            stable_since: None,
        }
    }

    fn reset(&mut self) {
        self.consecutive = 0;
        self.stable_since = None;
    }

    fn note_healthy_present(&mut self, now: Instant) {
        match self.stable_since {
            None => self.stable_since = Some(now),
            Some(since)
                if now.duration_since(since) >= Duration::from_secs(TOPOLOGY_STABLE_RESET_SECS) =>
            {
                self.consecutive = 0;
            }
            _ => {}
        }
    }

    fn try_begin_rebuild(&mut self, is_user_mode_switch: bool) -> Option<Duration> {
        self.stable_since = None;
        if is_user_mode_switch {
            self.consecutive = 0;
            return Some(Duration::ZERO);
        }
        self.consecutive = self.consecutive.saturating_add(1);
        if self.consecutive > MAX_CONSECUTIVE_TOPOLOGY_REBUILDS {
            return None;
        }
        let ms = match self.consecutive {
            1 => 50,
            2 => 150,
            _ => 300,
        };
        Some(Duration::from_millis(ms))
    }
}

fn pack_bgra_subrect(
    src_base: *const u8,
    src_pitch: usize,
    area: RECT,
    dst: &mut Vec<u8>,
) -> (usize, usize, usize) {
    let copy_w = (area.right - area.left).max(0) as usize;
    let copy_h = (area.bottom - area.top).max(0) as usize;
    let copy_stride = copy_w * 4;
    dst.resize(copy_stride * copy_h, 0);
    if copy_w == 0 || copy_h == 0 {
        return (0, 0, 0);
    }
    let src_x_off = area.left as usize * 4;
    unsafe {
        for row in 0..copy_h {
            let src_ptr = src_base.add((area.top as usize + row) * src_pitch + src_x_off);
            let dst_ptr = dst.as_mut_ptr().add(row * copy_stride);
            std::ptr::copy_nonoverlapping(src_ptr, dst_ptr, copy_stride);
        }
    }
    (copy_w, copy_h, copy_stride)
}

pub struct ContextWrapper(ID3D11DeviceContext);
unsafe impl Send for ContextWrapper {}
unsafe impl Sync for ContextWrapper {}

#[repr(C)]
#[derive(Clone, Copy)]
struct FilterParams {
    rotation: u32,
    sum_lr: f32,
    desktop_w: f32,
    desktop_h: f32,
}

const _: [(); 16] = [(); std::mem::size_of::<FilterParams>()];

#[derive(Clone)]
struct D3DResources {
    device: ID3D11Device,
    context: Arc<Mutex<ContextWrapper>>,
    vs: ID3D11VertexShader,
    pixel_shaders: [ID3D11PixelShader; MODE_COUNT],
    filter_cb: ID3D11Buffer,
    input_layout: ID3D11InputLayout,
    raster_state: ID3D11RasterizerState,
    dcomp_device: IDCompositionDevice,
}

unsafe impl Send for D3DResources {}
unsafe impl Sync for D3DResources {}

struct SwapChainOutput {
    // Drop RTV and backbuffer before the swapchain/visual/target.
    rtv: ID3D11RenderTargetView,
    backbuf: ID3D11Texture2D,
    swapchain: IDXGISwapChain1,
    _visual: IDCompositionVisual,
    _target: IDCompositionTarget,
}

struct ScreenChannels {
    output_idx: usize,
    rect: RECT,
    transform: OutputTransform,
    hwnds: Vec<HWND>,
    swapchain_out: Option<SwapChainOutput>,
    vbo: ID3D11Buffer,
    rt_tex: ID3D11Texture2D,
    stg_tex: ID3D11Texture2D,
    last_gray: Vec<u8>,
    last_bgra: Vec<u32>,
    rtv: ID3D11RenderTargetView,
    ping_pong_srv: ID3D11ShaderResourceView,
    has_new_frame: Arc<AtomicBool>,
    pending_dirty: Arc<Mutex<PendingDirty>>,
}

struct ActiveSession {
    running: Arc<AtomicBool>,
    active: Arc<AtomicBool>,
    mode: Arc<AtomicI32>,
    target_screen: Arc<AtomicI32>,
    cv: Arc<Condvar>,
    lock: Arc<Mutex<()>>,
    shared_notify: Arc<(Mutex<()>, Condvar)>,
    exited: ExitPair,
    active_hwnds: Arc<Mutex<Vec<isize>>>,
    render_handle: Option<JoinHandle<()>>,
}

static RESOURCES: Mutex<Option<D3DResources>> = Mutex::new(None);
static SESSION: Mutex<Option<ActiveSession>> = Mutex::new(None);
static IS_HEALTHY: AtomicBool = AtomicBool::new(true);
static LAST_ERROR_CODE: AtomicU32 = AtomicU32::new(ERR_NONE);
static PRESENT_MODE: AtomicI32 = AtomicI32::new(PRESENT_MODE_GDI);
static PRESENT_MODE_GEN: AtomicU64 = AtomicU64::new(0);
static TARGET_SCREEN: AtomicI32 = AtomicI32::new(-1);
static FILTER_MODE: AtomicI32 = AtomicI32::new(0);
static REGION_GEN: AtomicU64 = AtomicU64::new(0);
static HIDE_GEN: AtomicU64 = AtomicU64::new(0);
static OVERLAY_RAISE_GEN: AtomicU64 = AtomicU64::new(0);
static TEARDOWN_TIMED_OUT: AtomicBool = AtomicBool::new(false);
static REGIONS: Mutex<Vec<RegionRect>> = Mutex::new(Vec::new());
static FRAME_COUNT: AtomicU64 = AtomicU64::new(0);
static CNT_ACQ_OK: AtomicU64 = AtomicU64::new(0);
static CNT_ACQ_TIMEOUT: AtomicU64 = AtomicU64::new(0);
static CNT_RES_SOME: AtomicU64 = AtomicU64::new(0);
static CNT_RES_NONE: AtomicU64 = AtomicU64::new(0);
static CNT_PRESENT_OK: AtomicU64 = AtomicU64::new(0);
static CNT_PRESENT_ERR: AtomicU64 = AtomicU64::new(0);

fn notify_session(session: &ActiveSession) {
    let _lk = lock_unpoisoned(&session.lock);
    session.cv.notify_all();
    drop(_lk);
    let _slk = lock_unpoisoned(&session.shared_notify.0);
    session.shared_notify.1.notify_all();
}

fn hide_hwnds_async(hwnds: &Arc<Mutex<Vec<isize>>>) {
    let list: Vec<isize> = lock_unpoisoned(hwnds).clone();
    unsafe {
        for raw in list {
            if raw != 0 {
                let _ = ShowWindowAsync(HWND(raw as *mut c_void), SW_HIDE);
            }
        }
    }
}

fn wait_exit_signal(exited: &ExitPair, deadline: Instant) -> bool {
    let (lock, cv) = &**exited;
    let mut done = lock_unpoisoned(lock);
    while !*done {
        let now = Instant::now();
        if now >= deadline {
            break;
        }
        let (guard, wait_res) = cv
            .wait_timeout(done, deadline - now)
            .unwrap_or_else(|e| e.into_inner());
        done = guard;
        if wait_res.timed_out() && !*done {
            break;
        }
    }
    *done
}

fn join_session_bounded(mut session: ActiveSession, timeout: Duration) -> bool {
    session.running.store(false, Ordering::SeqCst);
    session.active.store(false, Ordering::SeqCst);
    HIDE_GEN.fetch_add(1, Ordering::Release);
    hide_hwnds_async(&session.active_hwnds);
    notify_session(&session);

    let handle = match session.render_handle.take() {
        Some(h) => h,
        None => return true,
    };

    if wait_exit_signal(&session.exited, Instant::now() + timeout) {
        let _ = handle.join();
        true
    } else {
        println!(
            "[Cleanup] Render thread did not exit within {:?}; detaching reaper.",
            timeout
        );
        TEARDOWN_TIMED_OUT.store(true, Ordering::SeqCst);
        LAST_ERROR_CODE.store(ERR_TIMEOUT, Ordering::SeqCst);
        IS_HEALTHY.store(false, Ordering::SeqCst);
        let _ = thread::Builder::new()
            .name("dcomp-session-reaper".into())
            .spawn(move || {
                let _ = handle.join();
                TEARDOWN_TIMED_OUT.store(false, Ordering::SeqCst);
            });
        false
    }
}

unsafe extern "system" fn overlay_wnd_proc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    match msg {
        WM_NCHITTEST => LRESULT(-1), // HTTRANSPARENT: completely click-through to underlying windows/apps
        WM_MOUSEACTIVATE => LRESULT(MA_NOACTIVATE as isize),
        WM_ERASEBKGND => LRESULT(1),
        WM_SETCURSOR => LRESULT(0),
        WM_PAINT => {
            let mut ps = PAINTSTRUCT::default();
            let _ = BeginPaint(hwnd, &mut ps);
            let _ = EndPaint(hwnd, &ps);
            LRESULT(0)
        }
        _ => DefWindowProcW(hwnd, msg, wparam, lparam),
    }
}

fn set_overlay_alpha(hwnd: HWND, alpha: u8) -> windows::core::Result<()> {
    unsafe {
        SetLayeredWindowAttributes(hwnd, windows::Win32::Foundation::COLORREF(0), alpha, LWA_ALPHA)
    }
}

fn ensure_capture_exclusion(hwnd: HWND) -> windows::core::Result<()> {
    unsafe {
        SetWindowDisplayAffinity(hwnd, WINDOW_DISPLAY_AFFINITY(WDA_EXCLUDEFROMCAPTURE))?;
        let mut actual = 0u32;
        GetWindowDisplayAffinity(hwnd, &mut actual)?;
        if actual != WDA_EXCLUDEFROMCAPTURE {
            return Err(windows::Win32::Foundation::E_FAIL.into());
        }
        Ok(())
    }
}

fn create_overlay_window(
    x: i32,
    y: i32,
    w: i32,
    h: i32,
    use_swapchain: bool,
) -> windows::core::Result<HWND> {
    unsafe {
        let instance = GetModuleHandleW(None)?;
        let class_name = windows::core::w!("ColorinkDCompOverlayClass");
        let cursor = LoadCursorW(None, IDC_ARROW).unwrap_or_default();

        let wc = WNDCLASSW {
            lpfnWndProc: Some(overlay_wnd_proc),
            hInstance: instance.into(),
            lpszClassName: class_name,
            hCursor: cursor,
            ..Default::default()
        };
        let _ = RegisterClassW(&wc);

        let mut ex_style = WS_EX_TOPMOST
            | WS_EX_TOOLWINDOW
            | WS_EX_TRANSPARENT
            | WS_EX_LAYERED
            | WS_EX_NOACTIVATE;
        if use_swapchain {
            // Keep WS_EX_LAYERED alongside WS_EX_NOREDIRECTIONBITMAP so
            // cross-process WindowFromPoint honors input pass-through.
            ex_style |= WS_EX_NOREDIRECTIONBITMAP;
        }

        let hwnd = CreateWindowExW(
            ex_style,
            class_name,
            windows::core::w!("ColorinkDCompOverlay"),
            WS_POPUP | WS_DISABLED,
            x,
            y,
            w,
            h,
            None,
            None,
            instance,
            None,
        )?;

        if !use_swapchain {
            if let Err(e) = set_overlay_alpha(hwnd, 0) {
                let _ = DestroyWindow(hwnd);
                return Err(e);
            }
        }
        if let Err(e) = ensure_capture_exclusion(hwnd) {
            let _ = DestroyWindow(hwnd);
            LAST_ERROR_CODE.store(ERR_WDA_UNSUPPORTED, Ordering::SeqCst);
            return Err(e);
        }
        let _ = ShowWindow(hwnd, SW_HIDE);

        Ok(hwnd)
    }
}

pub fn create_screen_overlay_window(x: i32, y: i32, w: i32, h: i32) -> windows::core::Result<HWND> {
    create_overlay_window(x, y, w, h, false)
}

#[no_mangle]
pub extern "C" fn dcomp_filter_init() -> bool {
    let mut guard = lock_unpoisoned(&RESOURCES);
    if let Some(res) = guard.as_ref() {
        let dev_ok = unsafe { res.device.GetDeviceRemovedReason().is_ok() };
        if dev_ok {
            return IS_HEALTHY.load(Ordering::SeqCst);
        }
        *guard = None;
    }

    match init_resources_internal() {
        Ok(res) => {
            *guard = Some(res);
            LAST_ERROR_CODE.store(ERR_NONE, Ordering::SeqCst);
            IS_HEALTHY.store(true, Ordering::SeqCst);
            true
        }
        Err(_) => {
            LAST_ERROR_CODE.store(ERR_D3D_INIT, Ordering::SeqCst);
            IS_HEALTHY.store(false, Ordering::SeqCst);
            false
        }
    }
}

fn init_resources_internal() -> windows::core::Result<D3DResources> {
    unsafe {
        let factory: IDXGIFactory1 = CreateDXGIFactory1()?;
        let mut attached_adapter = None;
        let mut any_output_adapter = None;
        let mut idx = 0;
        while let Ok(adapter) = factory.EnumAdapters1(idx) {
            if let Ok(desc) = adapter.GetDesc1() {
                let name = String::from_utf16_lossy(&desc.Description);
                let mut out_count = 0;
                let mut has_attached = false;
                while let Ok(output) = adapter.EnumOutputs(out_count) {
                    if let Ok(out_desc) = output.GetDesc() {
                        let r = out_desc.DesktopCoordinates;
                        if out_desc.AttachedToDesktop.as_bool() && r.right > r.left && r.bottom > r.top {
                            has_attached = true;
                        }
                    }
                    out_count += 1;
                }
                println!(
                    "[DComp] Found adapter {}: {} (outputs: {}, attached: {})",
                    idx,
                    name.trim_matches('\0'),
                    out_count,
                    has_attached
                );
                if has_attached && attached_adapter.is_none() {
                    attached_adapter = Some(adapter.clone());
                }
                if out_count > 0 && any_output_adapter.is_none() {
                    any_output_adapter = Some(adapter);
                }
            }
            idx += 1;
        }
        let adapter = match attached_adapter.or(any_output_adapter) {
            Some(a) => a,
            None => factory.EnumAdapters1(0)?,
        };
        if let Ok(desc) = adapter.GetDesc1() {
            let name = String::from_utf16_lossy(&desc.Description);
            println!("[DComp] Selected adapter: {}", name.trim_matches('\0'));
        }

        let feature_levels = [D3D_FEATURE_LEVEL_11_1, D3D_FEATURE_LEVEL_11_0];
        let mut device: Option<ID3D11Device> = None;
        let mut context: Option<ID3D11DeviceContext> = None;

        D3D11CreateDevice(
            &adapter,
            D3D_DRIVER_TYPE_UNKNOWN,
            None,
            D3D11_CREATE_DEVICE_BGRA_SUPPORT,
            Some(&feature_levels),
            D3D11_SDK_VERSION,
            Some(&mut device),
            None,
            Some(&mut context),
        )?;

        let device = device.ok_or_else(windows::core::Error::empty)?;
        let raw_context = context.ok_or_else(windows::core::Error::empty)?;

        if let Ok(mt) = raw_context.cast::<ID3D11Multithread>() {
            let _ = mt.SetMultithreadProtected(true);
            println!("[DComp] Multithread protection enabled on D3D11 device context.");
        }

        let context = Arc::new(Mutex::new(ContextWrapper(raw_context)));

        // Load precompiled DXBC shaders (zero runtime D3DCompile dependency).
        let mut vs = None;
        device.CreateVertexShader(VS_DXBC, None, Some(&mut vs))?;
        let vs = vs.ok_or_else(windows::core::Error::empty)?;

        let mut ps_vec = Vec::with_capacity(MODE_COUNT);
        for bytecode in PS_DXBC {
            let mut ps = None;
            device.CreatePixelShader(bytecode, None, Some(&mut ps))?;
            ps_vec.push(ps.ok_or_else(windows::core::Error::empty)?);
        }
        let pixel_shaders: [ID3D11PixelShader; MODE_COUNT] = ps_vec
            .try_into()
            .map_err(|_| windows::core::Error::empty())?;

        let cb_desc = D3D11_BUFFER_DESC {
            ByteWidth: std::mem::size_of::<FilterParams>() as u32,
            Usage: D3D11_USAGE_DEFAULT,
            BindFlags: D3D11_BIND_CONSTANT_BUFFER.0 as u32,
            ..Default::default()
        };
        let mut filter_cb = None;
        device.CreateBuffer(&cb_desc, None, Some(&mut filter_cb))?;
        let filter_cb = filter_cb.ok_or_else(windows::core::Error::empty)?;

        // Input layout
        let layout_desc = [
            D3D11_INPUT_ELEMENT_DESC {
                SemanticName: s!("POSITION"),
                SemanticIndex: 0,
                Format: DXGI_FORMAT_R32G32_FLOAT,
                InputSlot: 0,
                AlignedByteOffset: 0,
                InputSlotClass: D3D11_INPUT_PER_VERTEX_DATA,
                InstanceDataStepRate: 0,
            },
            D3D11_INPUT_ELEMENT_DESC {
                SemanticName: s!("TEXCOORD"),
                SemanticIndex: 0,
                Format: DXGI_FORMAT_R32G32_FLOAT,
                InputSlot: 0,
                AlignedByteOffset: 8,
                InputSlotClass: D3D11_INPUT_PER_VERTEX_DATA,
                InstanceDataStepRate: 0,
            },
        ];
        let mut input_layout = None;
        device.CreateInputLayout(&layout_desc, VS_DXBC, Some(&mut input_layout))?;
        let input_layout = input_layout.ok_or_else(windows::core::Error::empty)?;

        // Scissor-enabled rasterizer state so regional grayscale only shades the active region
        let rast_desc = D3D11_RASTERIZER_DESC {
            FillMode: D3D11_FILL_SOLID,
            CullMode: D3D11_CULL_NONE,
            ScissorEnable: windows::Win32::Foundation::TRUE,
            DepthClipEnable: windows::Win32::Foundation::TRUE,
            ..Default::default()
        };
        let mut raster_state = None;
        device.CreateRasterizerState(&rast_desc, Some(&mut raster_state))?;
        let raster_state = raster_state.ok_or_else(windows::core::Error::empty)?;

        // DirectComposition Device
        let dxgi_device: IDXGIDevice = device.cast()?;
        let dcomp_device: IDCompositionDevice = DCompositionCreateDevice(&dxgi_device)?;

        Ok(D3DResources {
            device,
            context,
            vs,
            pixel_shaders,
            filter_cb,
            input_layout,
            raster_state,
            dcomp_device,
        })
    }
}

#[no_mangle]
pub extern "C" fn dcomp_filter_set_active(active: bool) -> bool {
    if active {
        if TEARDOWN_TIMED_OUT.load(Ordering::SeqCst) {
            LAST_ERROR_CODE.store(ERR_TIMEOUT, Ordering::SeqCst);
            IS_HEALTHY.store(false, Ordering::SeqCst);
            return false;
        }
        // Release SESSION lock before joining any stale session so UI threads
        // and status polls can never deadlock behind a stalled worker.
        let dead_session = {
            let mut session_guard = lock_unpoisoned(&SESSION);
            if let Some(session) = session_guard.as_ref() {
                if session.running.load(Ordering::SeqCst) && IS_HEALTHY.load(Ordering::SeqCst) {
                    // A quick off/on can happen between two capture polls. Require
                    // fresh pixels even when the region coordinates did not change.
                    if !session.active.load(Ordering::SeqCst) {
                        REGION_GEN.fetch_add(1, Ordering::Release);
                    }
                    session.active.store(true, Ordering::SeqCst);
                    notify_session(session);
                    return true;
                }
            }
            session_guard.take()
        };
        if let Some(dead) = dead_session {
            if !join_session_bounded(dead, SESSION_JOIN_TIMEOUT) {
                return false;
            }
        }
        LAST_ERROR_CODE.store(ERR_NONE, Ordering::SeqCst);
        IS_HEALTHY.store(true, Ordering::SeqCst);

        if !dcomp_filter_init() {
            return false;
        }
        let res = match lock_unpoisoned(&RESOURCES).as_ref() {
            Some(r) => r.clone(),
            None => return false,
        };

        let running = Arc::new(AtomicBool::new(true));
        let is_active = Arc::new(AtomicBool::new(true));
        let mode = Arc::new(AtomicI32::new(FILTER_MODE.load(Ordering::SeqCst)));
        let target_screen = Arc::new(AtomicI32::new(TARGET_SCREEN.load(Ordering::SeqCst)));
        let cv = Arc::new(Condvar::new());
        let lock = Arc::new(Mutex::new(()));
        let shared_notify = Arc::new((Mutex::new(()), Condvar::new()));
        let (exit_guard, exited) = ExitSignal::new_pair();
        let active_hwnds = Arc::new(Mutex::new(Vec::<isize>::new()));

        let r_clone = Arc::clone(&running);
        let a_clone = Arc::clone(&is_active);
        let m_clone = Arc::clone(&mode);
        let t_clone = Arc::clone(&target_screen);
        let c_clone = Arc::clone(&cv);
        let l_clone = Arc::clone(&lock);
        let sn_clone = Arc::clone(&shared_notify);
        let hwnds_clone = Arc::clone(&active_hwnds);

        let render_handle = thread::spawn(move || {
            let _exit_guard = exit_guard;
            render_worker_thread(
                res,
                r_clone,
                a_clone,
                m_clone,
                t_clone,
                c_clone,
                l_clone,
                sn_clone,
                hwnds_clone,
            );
        });

        let mut session_guard = lock_unpoisoned(&SESSION);
        *session_guard = Some(ActiveSession {
            running,
            active: is_active,
            mode,
            target_screen,
            cv,
            lock,
            shared_notify,
            exited,
            active_hwnds,
            render_handle: Some(render_handle),
        });
        true
    } else {
        let session_guard = lock_unpoisoned(&SESSION);
        if let Some(session) = session_guard.as_ref() {
            session.active.store(false, Ordering::SeqCst);
            HIDE_GEN.fetch_add(1, Ordering::Release);
            hide_hwnds_async(&session.active_hwnds);
            notify_session(session);
        }
        true
    }
}

fn has_desktop_pixels(info: &DXGI_OUTDUPL_FRAME_INFO) -> bool {
    info.LastPresentTime != 0 || info.AccumulatedFrames != 0
}

fn attach_input_desktop() {
    unsafe {
        let hdesk = OpenInputDesktop(0, 0, 0x01ff);
        if hdesk != 0 {
            let _ = SetThreadDesktop(hdesk);
            let _ = CloseDesktop(hdesk);
        }
    }
}

fn notify_shared(shared_notify: &Arc<(Mutex<()>, Condvar)>) {
    let _lk = lock_unpoisoned(&shared_notify.0);
    shared_notify.1.notify_one();
}

#[allow(clippy::too_many_arguments)]
fn capture_worker_thread(
    device: ID3D11Device,
    context: Arc<Mutex<ContextWrapper>>,
    output1: IDXGIOutput1,
    screen_rect: RECT,
    transform: OutputTransform,
    ping_pong_tex: ID3D11Texture2D,
    has_new_frame: Arc<AtomicBool>,
    pending_dirty: Arc<Mutex<PendingDirty>>,
    shared_notify: Arc<(Mutex<()>, Condvar)>,
    running: Arc<AtomicBool>,
    active: Arc<AtomicBool>,
    target_screen: Arc<AtomicI32>,
    topology_dirty: Arc<AtomicBool>,
    output_idx: usize,
) {
    unsafe {
        let _ = SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        attach_input_desktop();
    }

    let screen_w = (screen_rect.right - screen_rect.left).max(1);
    let screen_h = (screen_rect.bottom - screen_rect.top).max(1);
    let local_bounds = RECT { left: 0, top: 0, right: screen_w, bottom: screen_h };

    let mut dup: Option<IDXGIOutputDuplication> = None;
    let mut dup_has_initial_frame = false;
    let mut idle_ms = 1;
    let mut ever_succeeded = false;
    let mut dup_fail_count = 0u32;
    let mut cached_region_gen = u64::MAX;
    let mut cached_regions: Vec<RegionRect> = Vec::new();
    let mut move_buf: Vec<DXGI_OUTDUPL_MOVE_RECT> = Vec::with_capacity(16);
    let mut dirty_buf: Vec<RECT> = Vec::with_capacity(64);
    let mut copy_boxes: Vec<RECT> = Vec::with_capacity(MAX_DIRTY_RECTS);

    while running.load(Ordering::Relaxed) {
        if !active.load(Ordering::Relaxed) {
            if dup.is_some() {
                dup = None;
                dup_has_initial_frame = false;
            }
            thread::sleep(Duration::from_millis(20));
            continue;
        }

        let cur_region_gen = REGION_GEN.load(Ordering::Acquire);
        if cur_region_gen != cached_region_gen {
            let guard = lock_unpoisoned(&REGIONS);
            cached_regions.clear();
            cached_regions.extend_from_slice(&guard);
            drop(guard);
            if cached_region_gen != u64::MAX && dup.is_some() {
                // Re-acquire duplication on region change so static desktops immediately provide a fresh full texture.
                dup = None;
                dup_has_initial_frame = false;
            }
            cached_region_gen = cur_region_gen;
        }

        let reg_en = !cached_regions.is_empty();
        if reg_en {
            let intersects_screen = cached_regions.iter().any(|r| {
                r.w > 0
                    && r.h > 0
                    && (r.x + r.w) > screen_rect.left
                    && r.x < screen_rect.right
                    && (r.y + r.h) > screen_rect.top
                    && r.y < screen_rect.bottom
            });
            if !intersects_screen {
                if dup.is_some() {
                    dup = None;
                    dup_has_initial_frame = false;
                }
                thread::sleep(Duration::from_millis(50));
                continue;
            }
        } else {
            let req_target = target_screen.load(Ordering::Relaxed);
            if req_target >= 0 && req_target as usize != output_idx {
                if dup.is_some() {
                    dup = None;
                    dup_has_initial_frame = false;
                }
                thread::sleep(Duration::from_millis(50));
                continue;
            }
        }

        if dup.is_none() {
            unsafe {
                let mut d_res: Option<windows::core::Result<IDXGIOutputDuplication>> = None;
                if let Ok(output5) = output1.cast::<IDXGIOutput5>() {
                    let formats = [DXGI_FORMAT_B8G8R8A8_UNORM];
                    let res = output5.DuplicateOutput1(&device, 0, &formats);
                    if res.is_ok() {
                        d_res = Some(res);
                    }
                }
                if d_res.is_none() {
                    d_res = Some(output1.DuplicateOutput(&device));
                }

                match d_res.unwrap() {
                    Ok(d) => {
                        dup = Some(d);
                        dup_has_initial_frame = false;
                        ever_succeeded = true;
                        dup_fail_count = 0;
                    }
                    Err(e) => {
                        dup_fail_count += 1;
                        attach_input_desktop();
                        if device.GetDeviceRemovedReason().is_err() {
                            LAST_ERROR_CODE.store(ERR_D3D_INIT, Ordering::SeqCst);
                            IS_HEALTHY.store(false, Ordering::SeqCst);
                            running.store(false, Ordering::SeqCst);
                            notify_shared(&shared_notify);
                            break;
                        }
                        // Only rebuild topology on ACCESS_LOST; NOT_CURRENTLY_AVAILABLE
                        // indicates OS desktop-duplication client saturation or driver
                        // rejection where rebuilding resets dup_fail_count and thrashes.
                        if e.code() == DXGI_ERROR_ACCESS_LOST {
                            topology_dirty.store(true, Ordering::Release);
                            notify_shared(&shared_notify);
                        }
                        let max_attempts = if ever_succeeded { 25 } else { 3 };
                        println!(
                            "[Capture {}] DuplicateOutput failed (attempt {}/{}): {:?}",
                            output_idx, dup_fail_count, max_attempts, e
                        );
                        if dup_fail_count >= max_attempts {
                            LAST_ERROR_CODE.store(ERR_DUPLICATE_OUTPUT, Ordering::SeqCst);
                            IS_HEALTHY.store(false, Ordering::SeqCst);
                            running.store(false, Ordering::SeqCst);
                            notify_shared(&shared_notify);
                            println!("[Capture {}] DuplicateOutput failed repeatedly, marked DComp as unhealthy.", output_idx);
                            break;
                        }
                        thread::sleep(Duration::from_millis(20));
                        continue;
                    }
                }
            }
        }

        let duplication = dup.as_ref().unwrap();
        let mut frame_info = DXGI_OUTDUPL_FRAME_INFO::default();
        let mut desktop_resource: Option<IDXGIResource> = None;

        // All outputs share the same D3D11 device. A blocking DXGI wait on
        // a static monitor can serialize unrelated captures and render calls.
        // Poll once and sleep *outside* DXGI when there is no frame.
        let acq_res = unsafe { duplication.AcquireNextFrame(0, &mut frame_info, &mut desktop_resource) };

        match acq_res {
            Ok(_) => {
                CNT_ACQ_OK.fetch_add(1, Ordering::Relaxed);
                if let Some(res) = desktop_resource.take() {
                    // The first acquisition can also be cursor-only. Its texture may be
                    // entirely black. Leave the first full copy pending for a real present.
                    if !has_desktop_pixels(&frame_info) {
                        drop(res);
                        let _ = unsafe { duplication.ReleaseFrame() };
                        thread::sleep(Duration::from_millis(idle_ms));
                        idle_ms = (idle_ms * 2).min(16);
                        continue;
                    }

                    CNT_RES_SOME.fetch_add(1, Ordering::Relaxed);
                    if let Ok(tex) = res.cast::<ID3D11Texture2D>() {
                        // A mode change can race the cached topology. Never hand
                        // mismatched textures or out-of-range boxes to the driver.
                        let mut frame = D3D11_TEXTURE2D_DESC::default();
                        unsafe { tex.GetDesc(&mut frame); }
                        if (frame.Width, frame.Height) != transform.surface_size()
                            || frame.Format != DXGI_FORMAT_B8G8R8A8_UNORM
                            || (!dup_has_initial_frame && unsafe { duplication.GetDesc() }.Rotation != transform.rotation)
                        {
                            drop(tex);
                            drop(res);
                            let _ = unsafe { duplication.ReleaseFrame() };
                            let changed = unsafe { output1.GetDesc() }.map_or(true, |current|
                                current.DesktopCoordinates != screen_rect || current.Rotation != transform.rotation);
                            if changed {
                                topology_dirty.store(true, Ordering::Release);
                            } else {
                                LAST_ERROR_CODE.store(ERR_DUPLICATE_OUTPUT, Ordering::SeqCst);
                                IS_HEALTHY.store(false, Ordering::Release);
                            }
                            notify_shared(&shared_notify);
                            break;
                        }
                        let mut frame_full_dirty =
                            !dup_has_initial_frame || frame_info.TotalMetadataBufferSize == 0;
                        copy_boxes.clear();

                        if !frame_full_dirty {
                            unsafe {
                                let meta_bytes = frame_info.TotalMetadataBufferSize as usize;
                                let max_moves = (meta_bytes / std::mem::size_of::<DXGI_OUTDUPL_MOVE_RECT>()).max(1);
                                if move_buf.len() < max_moves {
                                    move_buf.resize(max_moves, DXGI_OUTDUPL_MOVE_RECT::default());
                                }
                                let mut move_bytes = 0u32;
                                let mv_res = duplication.GetFrameMoveRects(
                                    (move_buf.len() * std::mem::size_of::<DXGI_OUTDUPL_MOVE_RECT>()) as u32,
                                    move_buf.as_mut_ptr(),
                                    &mut move_bytes,
                                );
                                let move_cnt = (move_bytes as usize) / std::mem::size_of::<DXGI_OUTDUPL_MOVE_RECT>();
                                if mv_res.is_err() || move_cnt > 0 {
                                    frame_full_dirty = true;
                                } else {
                                    let max_dirty = (meta_bytes / std::mem::size_of::<RECT>()).max(1);
                                    if dirty_buf.len() < max_dirty {
                                        dirty_buf.resize(max_dirty, RECT::default());
                                    }
                                    let mut dirty_bytes = 0u32;
                                    let dr_res = duplication.GetFrameDirtyRects(
                                        (dirty_buf.len() * std::mem::size_of::<RECT>()) as u32,
                                        dirty_buf.as_mut_ptr(),
                                        &mut dirty_bytes,
                                    );
                                    let dirty_cnt = (dirty_bytes as usize) / std::mem::size_of::<RECT>();
                                    if dr_res.is_err() || dirty_cnt == 0 {
                                        frame_full_dirty = true;
                                    } else {
                                        for raw_r in &dirty_buf[..dirty_cnt] {
                                            if let Some(clamped) = intersect_rect(&transform.desktop_rect(*raw_r), &local_bounds) {
                                                append_unique_rect(&mut copy_boxes, clamped);
                                            }
                                        }
                                        if copy_boxes.is_empty() {
                                            // Frame update outside monitor bounds (or empty dirty rects): nothing visible changed.
                                            drop(tex);
                                            drop(res);
                                            let _ = duplication.ReleaseFrame();
                                            thread::sleep(Duration::from_millis(idle_ms));
                                            idle_ms = (idle_ms * 2).min(16);
                                            continue;
                                        }
                                    }
                                }
                            }
                        }

                        if frame_full_dirty {
                            copy_boxes.clear();
                            copy_boxes.push(local_bounds);
                        }

                        // When region grayscale is active, filter copy_boxes against enabled regions
                        // so updates outside grayscaled boxes skip both GPU copy and GDI blitting.
                        if reg_en {
                            let mut region_clipped: Vec<RECT> = Vec::with_capacity(copy_boxes.len().max(1));
                            for r in &cached_regions {
                                if r.w <= 0 || r.h <= 0 {
                                    continue;
                                }
                                let ix1 = (r.x - screen_rect.left).clamp(0, screen_w);
                                let iy1 = (r.y - screen_rect.top).clamp(0, screen_h);
                                let ix2 = (r.x + r.w - screen_rect.left).clamp(0, screen_w);
                                let iy2 = (r.y + r.h - screen_rect.top).clamp(0, screen_h);
                                if ix2 <= ix1 || iy2 <= iy1 {
                                    continue;
                                }
                                let reg_local = RECT { left: ix1, top: iy1, right: ix2, bottom: iy2 };
                                for db in &copy_boxes {
                                    if let Some(ov) = intersect_rect(db, &reg_local) {
                                        append_unique_rect(&mut region_clipped, ov);
                                    }
                                }
                            }
                            if region_clipped.is_empty() {
                                dup_has_initial_frame = true;
                                drop(tex);
                                drop(res);
                                let _ = unsafe { duplication.ReleaseFrame() };
                                thread::sleep(Duration::from_millis(idle_ms));
                                idle_ms = (idle_ms * 2).min(16);
                                continue;
                            }
                            copy_boxes = region_clipped;
                        }

                        {
                            let ctx = lock_unpoisoned(&context);
                            unsafe {
                                if frame_full_dirty && !reg_en {
                                    ctx.0.CopyResource(&ping_pong_tex, &tex);
                                } else {
                                    for desktop_box in &copy_boxes {
                                        let b = transform.surface_rect(*desktop_box);
                                        let src_box = D3D11_BOX {
                                            left: b.left as u32,
                                            top: b.top as u32,
                                            front: 0,
                                            right: b.right as u32,
                                            bottom: b.bottom as u32,
                                            back: 1,
                                        };
                                        ctx.0.CopySubresourceRegion(
                                            &ping_pong_tex,
                                            0,
                                            b.left as u32,
                                            b.top as u32,
                                            0,
                                            &tex,
                                            0,
                                            Some(&src_box),
                                        );
                                    }
                                }
                            }
                        }

                        idle_ms = 1;
                        dup_has_initial_frame = true;
                        drop(tex);
                        drop(res);
                        let _ = unsafe { duplication.ReleaseFrame() };

                        {
                            let mut pd = lock_unpoisoned(&pending_dirty);
                            pd.begin_capture(cur_region_gen);
                            if frame_full_dirty && !reg_en {
                                pd.push_full();
                            } else {
                                for b in &copy_boxes {
                                    pd.push_rect(*b);
                                }
                            }
                            has_new_frame.store(true, Ordering::Release);
                        }
                        notify_shared(&shared_notify);
                    } else {
                        drop(res);
                        let _ = unsafe { duplication.ReleaseFrame() };
                        thread::sleep(Duration::from_millis(idle_ms));
                        idle_ms = (idle_ms * 2).min(16);
                    }
                } else {
                    CNT_RES_NONE.fetch_add(1, Ordering::Relaxed);
                    let _ = unsafe { duplication.ReleaseFrame() };
                    thread::sleep(Duration::from_millis(idle_ms));
                    idle_ms = (idle_ms * 2).min(16);
                }
            }
            Err(e) => {
                if e.code() == DXGI_ERROR_WAIT_TIMEOUT {
                    CNT_ACQ_TIMEOUT.fetch_add(1, Ordering::Relaxed);
                    thread::sleep(Duration::from_millis(idle_ms));
                    idle_ms = (idle_ms * 2).min(16);
                } else {
                    println!("[Capture {}] Acquire error: {:?}", output_idx, e);
                    dup = None;
                    dup_has_initial_frame = false;
                    if unsafe { device.GetDeviceRemovedReason().is_err() } {
                        LAST_ERROR_CODE.store(ERR_D3D_INIT, Ordering::SeqCst);
                        IS_HEALTHY.store(false, Ordering::SeqCst);
                        running.store(false, Ordering::SeqCst);
                        notify_shared(&shared_notify);
                        break;
                    }
                    if e.code() == DXGI_ERROR_ACCESS_LOST || e.code() == DXGI_ERROR_SESSION_DISCONNECTED {
                        topology_dirty.store(true, Ordering::Release);
                        notify_shared(&shared_notify);
                    }
                    thread::sleep(Duration::from_millis(30));
                }
            }
        }
    }
    println!("[Capture {}] Exiting cleanly.", output_idx);
}

struct TopologyState {
    factory: IDXGIFactory1,
    use_swapchain: bool,
    screens: Vec<ScreenChannels>,
    capture_threads: Vec<CaptureThreadEntry>,
    cap_running: Arc<AtomicBool>,
    screen_applied_rects: Vec<Vec<AppliedRect>>,
    screen_applied_regions: Vec<Vec<TargetRectTuple>>,
    screen_applied_clipped: Vec<bool>,
    screen_applied_modes: Vec<i32>,
    screen_has_presented: Vec<bool>,
    screen_present_err_streak: Vec<u32>,
}

fn find_matching_adapter(device: &ID3D11Device, factory: &IDXGIFactory1) -> windows::core::Result<IDXGIAdapter1> {
    unsafe {
        if let Ok(dxgi_dev) = device.cast::<IDXGIDevice>() {
            if let Ok(cur_adapter) = dxgi_dev.GetAdapter() {
                if let Ok(target_desc) = cur_adapter.GetDesc() {
                    let mut idx = 0;
                    while let Ok(cand) = factory.EnumAdapters1(idx) {
                        if let Ok(cand_desc) = cand.GetDesc1() {
                            if cand_desc.AdapterLuid == target_desc.AdapterLuid {
                                return Ok(cand);
                            }
                        }
                        idx += 1;
                    }
                }
            }
        }
        factory.EnumAdapters1(0)
    }
}

#[allow(clippy::too_many_arguments)]
fn build_topology_state(
    device: &ID3D11Device,
    context: &Arc<Mutex<ContextWrapper>>,
    dcomp_device: &IDCompositionDevice,
    use_swapchain: bool,
    shared_notify: &Arc<(Mutex<()>, Condvar)>,
    active: &Arc<AtomicBool>,
    target_screen: &Arc<AtomicI32>,
    topology_dirty: &Arc<AtomicBool>,
    active_hwnds: &Arc<Mutex<Vec<isize>>>,
) -> windows::core::Result<TopologyState> {
    unsafe {
        let factory: IDXGIFactory1 = CreateDXGIFactory1()?;
        let adapter = find_matching_adapter(device, &factory)?;
        let cap_running = Arc::new(AtomicBool::new(true));
        let mut screens: Vec<ScreenChannels> = Vec::new();
        let mut pending_captures: Vec<PendingCapture> = Vec::new();

        let cleanup_partial = |created: Vec<ScreenChannels>| {
            for screen in created {
                for hwnd in screen.hwnds {
                    let _ = ShowWindow(hwnd, SW_HIDE);
                    let _ = DestroyWindow(hwnd);
                }
            }
        };

        let attached_outputs = collect_attached_outputs(&adapter);
        for (screen_idx, (output, desc)) in attached_outputs.into_iter().enumerate() {
            let transform = OutputTransform::new(&desc);
            let (surface_w, surface_h) = transform.surface_size();
            let x = desc.DesktopCoordinates.left;
            let y = desc.DesktopCoordinates.top;
            let w = transform.width as u32;
            let h = transform.height as u32;

            if let (Ok(output1), Ok(vbo)) = (output.cast::<IDXGIOutput1>(), transform.create_quad(device)) {
                    let hwnd = match create_overlay_window(x, y, w as i32, h as i32, use_swapchain) {
                        Ok(h) => h,
                        Err(e) => {
                            cleanup_partial(screens);
                            return Err(e);
                        }
                    };
                    let swapchain_out = if use_swapchain {
                        let setup = (|| -> windows::core::Result<SwapChainOutput> {
                            let factory2: IDXGIFactory2 = adapter.GetParent()?;
                            let target = dcomp_device.CreateTargetForHwnd(hwnd, true)?;
                            let visual = dcomp_device.CreateVisual()?;
                            let sc_desc = DXGI_SWAP_CHAIN_DESC1 {
                                Width: w,
                                Height: h,
                                Format: DXGI_FORMAT_B8G8R8A8_UNORM,
                                SampleDesc: DXGI_SAMPLE_DESC { Count: 1, Quality: 0 },
                                BufferUsage: DXGI_USAGE_RENDER_TARGET_OUTPUT,
                                BufferCount: 2,
                                Scaling: DXGI_SCALING_STRETCH,
                                SwapEffect: DXGI_SWAP_EFFECT_FLIP_DISCARD,
                                AlphaMode: DXGI_ALPHA_MODE_PREMULTIPLIED,
                                Flags: 0,
                                ..Default::default()
                            };
                            let swapchain =
                                factory2.CreateSwapChainForComposition(device, &sc_desc, None)?;
                            let backbuf: ID3D11Texture2D = swapchain.GetBuffer(0)?;
                            let mut rtv_opt = None;
                            device.CreateRenderTargetView(&backbuf, None, Some(&mut rtv_opt))?;
                            let rtv = rtv_opt.ok_or_else(windows::core::Error::empty)?;
                            visual.SetContent(&swapchain)?;
                            target.SetRoot(&visual)?;
                            dcomp_device.Commit()?;
                            Ok(SwapChainOutput {
                                rtv,
                                backbuf,
                                swapchain,
                                _visual: visual,
                                _target: target,
                            })
                        })();
                        match setup {
                            Ok(sc) => Some(sc),
                            Err(e) => {
                                let _ = DestroyWindow(hwnd);
                                cleanup_partial(screens);
                                return Err(e);
                            }
                        }
                    } else {
                        None
                    };
                    let mut created = false;
                    let rt_desc = D3D11_TEXTURE2D_DESC {
                        Width: w,
                        Height: h,
                        MipLevels: 1,
                        ArraySize: 1,
                        Format: DXGI_FORMAT_B8G8R8A8_UNORM,
                        SampleDesc: DXGI_SAMPLE_DESC { Count: 1, Quality: 0 },
                        Usage: D3D11_USAGE_DEFAULT,
                        BindFlags: D3D11_BIND_RENDER_TARGET.0 as u32,
                        CPUAccessFlags: 0,
                        MiscFlags: 0,
                    };
                    let stg_desc = D3D11_TEXTURE2D_DESC {
                        Width: w,
                        Height: h,
                        MipLevels: 1,
                        ArraySize: 1,
                        Format: DXGI_FORMAT_B8G8R8A8_UNORM,
                        SampleDesc: DXGI_SAMPLE_DESC { Count: 1, Quality: 0 },
                        Usage: D3D11_USAGE_STAGING,
                        BindFlags: 0,
                        CPUAccessFlags: D3D11_CPU_ACCESS_READ.0 as u32,
                        MiscFlags: 0,
                    };

                    let mut rt_tex_opt = None;
                    let mut stg_tex_opt = None;
                    if device.CreateTexture2D(&rt_desc, None, Some(&mut rt_tex_opt)).is_ok()
                        && device.CreateTexture2D(&stg_desc, None, Some(&mut stg_tex_opt)).is_ok()
                    {
                        let rt_tex = rt_tex_opt.unwrap();
                        let stg_tex = stg_tex_opt.unwrap();
                        let mut rtv_opt = None;
                        if device.CreateRenderTargetView(&rt_tex, None, Some(&mut rtv_opt)).is_ok() {
                            if let Some(rtv) = rtv_opt {
                                let ping_pong_desc = D3D11_TEXTURE2D_DESC {
                                    Width: surface_w,
                                    Height: surface_h,
                                    MipLevels: 1,
                                    ArraySize: 1,
                                    Format: DXGI_FORMAT_B8G8R8A8_UNORM,
                                    SampleDesc: DXGI_SAMPLE_DESC { Count: 1, Quality: 0 },
                                    Usage: D3D11_USAGE_DEFAULT,
                                    BindFlags: D3D11_BIND_SHADER_RESOURCE.0 as u32,
                                    CPUAccessFlags: 0,
                                    MiscFlags: 0,
                                };

                                let mut ping_pong_tex = None;
                                if device.CreateTexture2D(&ping_pong_desc, None, Some(&mut ping_pong_tex)).is_ok() {
                                    let ping_pong_tex = ping_pong_tex.unwrap();
                                    let mut ping_pong_srv = None;
                                    if device.CreateShaderResourceView(&ping_pong_tex, None, Some(&mut ping_pong_srv)).is_ok() {
                                        let ping_pong_srv = ping_pong_srv.unwrap();
                                        let has_new_frame = Arc::new(AtomicBool::new(false));
                                        let pending_dirty = Arc::new(Mutex::new(PendingDirty::default()));

                                        pending_captures.push((
                                            output1,
                                            desc.DesktopCoordinates,
                                            transform,
                                            ping_pong_tex,
                                            Arc::clone(&has_new_frame),
                                            Arc::clone(&pending_dirty),
                                            screen_idx,
                                        ));

                                        screens.push(ScreenChannels {
                                            output_idx: screen_idx,
                                            rect: desc.DesktopCoordinates,
                                            transform,
                                            hwnds: vec![hwnd],
                                            swapchain_out,
                                            vbo,
                                            rt_tex,
                                            stg_tex,
                                            last_gray: Vec::new(),
                                            last_bgra: Vec::new(),
                                            rtv,
                                            ping_pong_srv,
                                            has_new_frame,
                                            pending_dirty,
                                        });
                                        created = true;
                                    }
                                }
                            }
                        }
                    }
                    if !created {
                        let _ = DestroyWindow(hwnd);
                    }
                }
        }

        // Register all overlay HWNDs before spawning capture workers so
        // async hide on deactivation always covers every live monitor.
        {
            let mut guard = lock_unpoisoned(active_hwnds);
            guard.clear();
            for s in &screens {
                for &h in &s.hwnds {
                    guard.push(h.0 as isize);
                }
            }
        }

        // Spawn capture threads only after all outputs finish initializing
        // so early errors on monitor 0 never race monitor 1 window setup.
        let mut capture_threads: Vec<CaptureThreadEntry> =
            Vec::with_capacity(pending_captures.len());
        for (out1_c, rect_c, transform, tex_c, has_frame_c, dirty_c, cap_idx) in pending_captures {
            let dev_c = device.clone();
            let ctx_c = Arc::clone(context);
            let notify_c = Arc::clone(shared_notify);
            let r_c = Arc::clone(&cap_running);
            let a_c = Arc::clone(active);
            let t_c = Arc::clone(target_screen);
            let topo_c = Arc::clone(topology_dirty);
            let (cap_exit_guard, cap_exited) = ExitSignal::new_pair();

            let cap_handle = thread::spawn(move || {
                let _cap_exit_guard = cap_exit_guard;
                capture_worker_thread(
                    dev_c,
                    ctx_c,
                    out1_c,
                    rect_c,
                    transform,
                    tex_c,
                    has_frame_c,
                    dirty_c,
                    notify_c,
                    r_c,
                    a_c,
                    t_c,
                    topo_c,
                    cap_idx,
                );
            });
            capture_threads.push((cap_handle, cap_exited));
        }

        let n_screens = screens.len();
        let screen_applied_rects = screens.iter().map(|s| vec![None; s.hwnds.len()]).collect();
        Ok(TopologyState {
            factory,
            use_swapchain,
            screens,
            capture_threads,
            cap_running,
            screen_applied_rects,
            screen_applied_regions: vec![Vec::new(); n_screens],
            screen_applied_clipped: vec![false; n_screens],
            screen_applied_modes: vec![-1; n_screens],
            screen_has_presented: vec![false; n_screens],
            screen_present_err_streak: vec![0; n_screens],
        })
    }
}

fn teardown_topology_state(
    state: TopologyState,
    active_hwnds: &Arc<Mutex<Vec<isize>>>,
) -> bool {
    lock_unpoisoned(active_hwnds).clear();
    // Hide overlays immediately before joining capture workers so color
    // recovers even if a GPU duplication call is slow to return.
    unsafe {
        for screen in &state.screens {
            for &hwnd in &screen.hwnds {
                let _ = ShowWindow(hwnd, SW_HIDE);
            }
        }
    }
    state.cap_running.store(false, Ordering::SeqCst);
    let deadline = Instant::now() + CAPTURE_JOIN_TIMEOUT;
    let mut all_joined = true;
    for (i, (handle, exited)) in state.capture_threads.into_iter().enumerate() {
        println!("[Render] Joining capture thread {}...", i);
        if wait_exit_signal(&exited, deadline) {
            let _ = handle.join();
        } else {
            println!(
                "[Render] Capture thread {} join timed out; detaching reaper.",
                i
            );
            all_joined = false;
            let _ = thread::Builder::new()
                .name(format!("dcomp-cap-reaper-{}", i))
                .spawn(move || {
                    let _ = handle.join();
                });
        }
    }
    unsafe {
        for screen in state.screens {
            for hwnd in screen.hwnds {
                let _ = ShowWindow(hwnd, SW_HIDE);
                let _ = DestroyWindow(hwnd);
            }
        }
    }
    all_joined
}

#[allow(clippy::too_many_arguments)]
fn render_worker_thread(
    res: D3DResources,
    running: Arc<AtomicBool>,
    active: Arc<AtomicBool>,
    mode: Arc<AtomicI32>,
    target_screen: Arc<AtomicI32>,
    main_cv: Arc<Condvar>,
    main_lock: Arc<Mutex<()>>,
    shared_notify: Arc<(Mutex<()>, Condvar)>,
    active_hwnds: Arc<Mutex<Vec<isize>>>,
) {
    unsafe {
        let _ = SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        attach_input_desktop();
    }

    let device = res.device;
    let context = res.context;
    let vs = res.vs;
    let pixel_shaders = res.pixel_shaders;
    let filter_cb = res.filter_cb;
    let input_layout = res.input_layout;
    let raster_state = res.raster_state;
    let dcomp_device = res.dcomp_device;

    let topology_dirty = Arc::new(AtomicBool::new(false));
    let mut last_present_mode_gen = PRESENT_MODE_GEN.load(Ordering::Acquire);
    let mut topo = match build_topology_state(
        &device,
        &context,
        &dcomp_device,
        PRESENT_MODE.load(Ordering::Acquire) == PRESENT_MODE_SWAPCHAIN,
        &shared_notify,
        &active,
        &target_screen,
        &topology_dirty,
        &active_hwnds,
    ) {
        Ok(t) => t,
        Err(_) => {
            if LAST_ERROR_CODE.load(Ordering::SeqCst) == ERR_NONE {
                LAST_ERROR_CODE.store(ERR_D3D_INIT, Ordering::SeqCst);
            }
            IS_HEALTHY.store(false, Ordering::SeqCst);
            running.store(false, Ordering::SeqCst);
            return;
        }
    };

    if topo.screens.is_empty() {
        if LAST_ERROR_CODE.load(Ordering::SeqCst) == ERR_NONE {
            LAST_ERROR_CODE.store(ERR_D3D_INIT, Ordering::SeqCst);
        }
        IS_HEALTHY.store(false, Ordering::SeqCst);
        running.store(false, Ordering::SeqCst);
        let _ = teardown_topology_state(topo, &active_hwnds);
        return;
    }

    let mut timer_period = TimerPeriodGuard::new();
    let mut rebuild_limiter = TopologyRebuildLimiter::new();
    let mut was_active = false;
    let mut last_activity = Instant::now();
    let mut last_raise = OVERLAY_RAISE_GEN.load(Ordering::Relaxed);
    let mut last_hide_gen = HIDE_GEN.load(Ordering::Acquire);
    let mut cached_region_gen = u64::MAX;
    let mut cached_regions: Vec<RegionRect> = Vec::new();
    let mut target_rects: Vec<TargetRectTuple> = Vec::new();
    let mut draw_scissors: Vec<RECT> = Vec::with_capacity(MAX_DIRTY_RECTS);
    let mut target_draws: Vec<(RECT, Vec<RECT>)> = Vec::new();
    let mut gdi_copy_buf: Vec<u8> = Vec::new();

    while running.load(Ordering::Relaxed) {
        unsafe {
            let mut msg = MSG::default();
            while PeekMessageW(&mut msg, HWND::default(), 0, 0, PM_REMOVE).as_bool() {
                let _ = TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
        }

        let is_act = active.load(Ordering::Relaxed);
        let req_target = target_screen.load(Ordering::Relaxed);
        let cur_hide_gen = HIDE_GEN.load(Ordering::Acquire);
        if cur_hide_gen != last_hide_gen {
            // An async hide happened on deactivation; clear applied rects so a
            // rapid off->on toggle always re-reveals the overlay windows.
            for rects in &mut topo.screen_applied_rects {
                rects.fill(None);
            }
            topo.screen_has_presented.fill(false);
            last_hide_gen = cur_hide_gen;
        }
        let cur_region_gen = REGION_GEN.load(Ordering::Acquire);
        if cur_region_gen != cached_region_gen {
            // A clipped capture may have no valid pixels outside the old regions.
            topo.screen_has_presented.fill(false);
            let guard = lock_unpoisoned(&REGIONS);
            cached_regions.clear();
            cached_regions.extend_from_slice(&guard);
            drop(guard);
            cached_region_gen = cur_region_gen;
            last_activity = Instant::now();
        }
        let reg_en = !cached_regions.is_empty();

        if !is_act {
            was_active = false;
            rebuild_limiter.reset();
            for (idx, screen) in topo.screens.iter().enumerate() {
                for (j, &hwnd) in screen.hwnds.iter().enumerate() {
                    if topo.screen_applied_rects[idx][j].is_some() {
                        unsafe {
                            let _ = ShowWindow(hwnd, SW_HIDE);
                        }
                        topo.screen_applied_rects[idx][j] = None;
                    }
                }
                topo.screen_applied_regions[idx].clear();
                topo.screen_has_presented[idx] = false;
                topo.screen_present_err_streak[idx] = 0;
            }
            if !gdi_copy_buf.is_empty() {
                gdi_copy_buf.clear();
                gdi_copy_buf.shrink_to_fit();
            }
            timer_period.set(false);

            // Wait one bounded slice and return to the top of the loop so
            // hidden overlay HWNDs keep pumping Win32 messages while inactive.
            let lk = lock_unpoisoned(&main_lock);
            if !active.load(Ordering::Relaxed) && running.load(Ordering::Relaxed) {
                let _ = main_cv.wait_timeout(lk, Duration::from_millis(50));
            }
            continue;
        }

        if !was_active {
            last_activity = Instant::now();
        }
        timer_period.set(last_activity.elapsed() < Duration::from_millis(250));

        if !IS_HEALTHY.load(Ordering::Relaxed) {
            println!("[Render] Backend became unhealthy, exiting render loop.");
            running.store(false, Ordering::SeqCst);
            break;
        }

        // Rebuild outputs when presentation mode changes or monitors were plugged/unplugged/resized
        // (only poll IsCurrent on activation, not every active frame).
        let cur_present_mode_gen = PRESENT_MODE_GEN.load(Ordering::Acquire);
        let present_mode_changed = cur_present_mode_gen != last_present_mode_gen;
        let need_rebuild = present_mode_changed
            || topology_dirty.swap(false, Ordering::AcqRel)
            || (!was_active && !unsafe { topo.factory.IsCurrent().as_bool() });
        was_active = true;

        if need_rebuild {
            last_present_mode_gen = cur_present_mode_gen;
            let backoff = match rebuild_limiter.try_begin_rebuild(present_mode_changed) {
                Some(d) => d,
                None => {
                    println!(
                        "[Render] Exceeded max consecutive topology rebuilds ({}); stopping cleanly.",
                        MAX_CONSECUTIVE_TOPOLOGY_REBUILDS
                    );
                    if LAST_ERROR_CODE.load(Ordering::SeqCst) == ERR_NONE {
                        LAST_ERROR_CODE.store(ERR_DUPLICATE_OUTPUT, Ordering::SeqCst);
                    }
                    IS_HEALTHY.store(false, Ordering::SeqCst);
                    running.store(false, Ordering::SeqCst);
                    break;
                }
            };
            let clean_teardown = teardown_topology_state(topo, &active_hwnds);
            if !clean_teardown {
                LAST_ERROR_CODE.store(ERR_TIMEOUT, Ordering::SeqCst);
                IS_HEALTHY.store(false, Ordering::SeqCst);
                running.store(false, Ordering::SeqCst);
                return;
            }
            if !backoff.is_zero() {
                let wait_end = Instant::now() + backoff;
                while Instant::now() < wait_end
                    && running.load(Ordering::Relaxed)
                    && active.load(Ordering::Relaxed)
                {
                    unsafe {
                        let mut msg = MSG::default();
                        while PeekMessageW(&mut msg, HWND::default(), 0, 0, PM_REMOVE).as_bool() {
                            let _ = TranslateMessage(&msg);
                            DispatchMessageW(&msg);
                        }
                    }
                    thread::sleep(Duration::from_millis(15));
                }
            }
            match build_topology_state(
                &device,
                &context,
                &dcomp_device,
                PRESENT_MODE.load(Ordering::Acquire) == PRESENT_MODE_SWAPCHAIN,
                &shared_notify,
                &active,
                &target_screen,
                &topology_dirty,
                &active_hwnds,
            ) {
                Ok(new_topo) if !new_topo.screens.is_empty() => {
                    topo = new_topo;
                    continue;
                }
                _ => {
                    if LAST_ERROR_CODE.load(Ordering::SeqCst) == ERR_NONE {
                        LAST_ERROR_CODE.store(ERR_D3D_INIT, Ordering::SeqCst);
                    }
                    IS_HEALTHY.store(false, Ordering::SeqCst);
                    running.store(false, Ordering::SeqCst);
                    return;
                }
            }
        }

        let mut any_rendered = false;
        let mut any_visible_target = false;
        let cur_mode = mode.load(Ordering::Relaxed);
        let raise_gen = OVERLAY_RAISE_GEN.load(Ordering::Relaxed);
        let raise_overlays = raise_gen != last_raise;
        last_raise = raise_gen;

        for (idx, screen) in topo.screens.iter_mut().enumerate() {
            compute_screen_target_rects(
                &screen.rect,
                screen.output_idx,
                req_target,
                reg_en,
                &cached_regions,
                &mut target_rects,
            );
            if target_rects.is_empty() {
                topo.screen_has_presented[idx] = false;
                topo.screen_present_err_streak[idx] = 0;
                topo.screen_applied_regions[idx].clear();
                for (j, &hwnd) in screen.hwnds.iter().enumerate() {
                    if topo.screen_applied_rects[idx][j].is_some() {
                        unsafe {
                            let _ = ShowWindow(hwnd, SW_HIDE);
                        }
                        topo.screen_applied_rects[idx][j] = None;
                    }
                }
                continue;
            }
            any_visible_target = true;

            if !topo.use_swapchain {
                while screen.hwnds.len() < target_rects.len() {
                    if let Ok(extra_hwnd) = create_overlay_window(
                        screen.rect.left,
                        screen.rect.top,
                        1,
                        1,
                        false,
                    ) {
                        screen.hwnds.push(extra_hwnd);
                        topo.screen_applied_rects[idx].push(None);
                        lock_unpoisoned(&active_hwnds).push(extra_hwnd.0 as isize);
                    } else {
                        break;
                    }
                }
            }
            let active_hwnd_count = if topo.use_swapchain {
                1.min(screen.hwnds.len())
            } else {
                target_rects.len().min(screen.hwnds.len())
            };
            let sc_bounds = if topo.use_swapchain {
                if reg_en {
                    let raw_w_s = (screen.rect.right - screen.rect.left).max(1);
                    let raw_h_s = (screen.rect.bottom - screen.rect.top).max(1);
                    let reg_h = if target_rects
                        .iter()
                        .any(|&(_, _, _, wh, _, lt)| lt + wh > raw_h_s - 2)
                    {
                        raw_h_s
                    } else {
                        (raw_h_s - 2).max(1)
                    };
                    (screen.rect.left, screen.rect.top, raw_w_s, reg_h)
                } else {
                    let (wx, wy, ww, wh, _, _) = target_rects[0];
                    (wx, wy, ww, wh)
                }
            } else {
                (0, 0, 0, 0)
            };

            // A restored topmost palette can cover the filter even on a static
            // desktop. Reorder existing overlays before the no-frame fast path.
            // Newly created windows remain hidden until their first frame.
            if raise_overlays {
                for (j, &hwnd) in screen.hwnds[..active_hwnd_count].iter().enumerate() {
                    if topo.screen_applied_rects[idx][j].is_some() {
                        unsafe {
                            let _ = SetWindowPos(
                                hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE,
                            );
                        }
                    }
                }
            }

            let mut surplus_hidden = false;
            for j in active_hwnd_count..screen.hwnds.len() {
                if topo.screen_applied_rects[idx][j].is_some() {
                    unsafe {
                        let _ = ShowWindow(screen.hwnds[j], SW_HIDE);
                    }
                    topo.screen_applied_rects[idx][j] = None;
                    surplus_hidden = true;
                }
            }

            let geom_changed = if topo.use_swapchain {
                topo.screen_applied_clipped[idx] != reg_en
                    || topo.screen_applied_rects[idx][0] != Some(sc_bounds)
                    || topo.screen_applied_regions[idx] != target_rects
            } else {
                surplus_hidden
                    || topo.screen_applied_clipped[idx] != reg_en
                    || (0..active_hwnd_count).any(|j| {
                        let (wx, wy, ww, wh, _, _) = target_rects[j];
                        topo.screen_applied_rects[idx][j] != Some((wx, wy, ww, wh))
                    })
            };
            let mode_changed = topo.screen_applied_modes[idx] != cur_mode;

            let (mut frame_full, frame_rects) = if screen.has_new_frame.load(Ordering::Acquire) {
                let mut pd = lock_unpoisoned(&screen.pending_dirty);
                // Leave newer work queued for the next region snapshot.
                if pd.region_gen > cur_region_gen {
                    continue;
                }
                screen.has_new_frame.store(false, Ordering::Release);
                if pd.region_gen != cur_region_gen {
                    continue;
                }
                pd.take()
            } else {
                (false, Vec::new())
            };

            // Do not display an uninitialized texture while another output
            // is still acquiring its first frame.
            if !frame_full && frame_rects.is_empty()
                && (!topo.screen_has_presented[idx] || !(geom_changed || mode_changed))
            {
                continue;
            }
            let force_redraw = !topo.screen_has_presented[idx] || geom_changed || mode_changed;
            frame_full |= force_redraw;

            let mode_idx = normalize_mode(cur_mode);
            let is_mirror = mode_idx == MODE_MIRROR_H;
            draw_scissors.clear();
            target_draws.clear();
            if is_mirror {
                for &(_, _, win_w, win_h, local_left, local_top) in &target_rects {
                    let target_box = RECT {
                        left: local_left,
                        top: local_top,
                        right: local_left + win_w,
                        bottom: local_top + win_h,
                    };
                    if frame_full {
                        target_draws.push((target_box, vec![target_box]));
                        draw_scissors.push(target_box);
                    } else {
                        let mut t_sc = Vec::new();
                        for dr in &frame_rects {
                            if let Some(ov) = intersect_rect(dr, &target_box) {
                                let mr = mirror_rect_in_bounds(ov, target_box.left, target_box.right);
                                append_unique_rect(&mut t_sc, mr);
                                append_unique_rect(&mut draw_scissors, mr);
                            }
                        }
                        if !t_sc.is_empty() {
                            target_draws.push((target_box, t_sc));
                        }
                    }
                }
            } else if frame_full {
                for &(_, _, win_w, win_h, local_left, local_top) in &target_rects {
                    draw_scissors.push(RECT {
                        left: local_left,
                        top: local_top,
                        right: local_left + win_w,
                        bottom: local_top + win_h,
                    });
                }
            } else {
                for &(_, _, win_w, win_h, local_left, local_top) in &target_rects {
                    let target_box = RECT {
                        left: local_left,
                        top: local_top,
                        right: local_left + win_w,
                        bottom: local_top + win_h,
                    };
                    for dr in &frame_rects {
                        if let Some(ov) = intersect_rect(dr, &target_box) {
                            append_unique_rect(&mut draw_scissors, ov);
                        }
                    }
                }
            }

            if draw_scissors.is_empty() {
                continue;
            }

            any_rendered = true;
            let raw_w = (screen.rect.right - screen.rect.left).max(1);
            let raw_h = (screen.rect.bottom - screen.rect.top).max(1);
            let w = raw_w as f32;
            let h = raw_h as f32;

            let mut mapped = D3D11_MAPPED_SUBRESOURCE::default();
            let map_ok = {
                let ctx = lock_unpoisoned(&context);
                unsafe {
                    let vp = D3D11_VIEWPORT {
                        TopLeftX: 0.0,
                        TopLeftY: 0.0,
                        Width: w,
                        Height: h,
                        MinDepth: 0.0,
                        MaxDepth: 1.0,
                    };
                    ctx.0.RSSetState(&raster_state);
                    ctx.0.RSSetViewports(Some(&[vp]));
                    ctx.0.OMSetRenderTargets(Some(&[Some(screen.rtv.clone())]), None);
                    ctx.0.IASetInputLayout(&input_layout);
                    ctx.0.IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP);
                    let stride = std::mem::size_of::<Vertex>() as u32;
                    let offset = 0u32;
                    ctx.0.IASetVertexBuffers(0, 1, Some(&Some(screen.vbo.clone())), Some(&stride), Some(&offset));
                    ctx.0.VSSetShader(&vs, None);
                    ctx.0.PSSetShader(&pixel_shaders[mode_idx], None);

                    ctx.0.PSSetShaderResources(0, Some(&[Some(screen.ping_pong_srv.clone())]));
                    // A single viewport uses only scissor slot 0. Draw each dirty
                    // area separately, including regions beyond D3D11's 16 slots.
                    if is_mirror {
                        let rot = rotation_code(screen.transform.rotation);
                        for (t_box, t_scissors) in &target_draws {
                            let fp = FilterParams {
                                rotation: rot,
                                sum_lr: (t_box.left + t_box.right) as f32,
                                desktop_w: w,
                                desktop_h: h,
                            };
                            ctx.0.UpdateSubresource(
                                &filter_cb,
                                0,
                                None,
                                (&fp as *const FilterParams).cast(),
                                0,
                                0,
                            );
                            ctx.0.PSSetConstantBuffers(0, Some(&[Some(filter_cb.clone())]));
                            for scissor in t_scissors {
                                ctx.0.RSSetScissorRects(Some(std::slice::from_ref(scissor)));
                                ctx.0.Draw(4, 0);
                            }
                        }
                    } else {
                        for scissor in &draw_scissors {
                            ctx.0.RSSetScissorRects(Some(std::slice::from_ref(scissor)));
                            ctx.0.Draw(4, 0);
                        }
                    }
                    ctx.0.PSSetShaderResources(0, Some(&[None]));

                    if frame_full {
                        for &(_, _, win_w, win_h, local_left, local_top) in &target_rects {
                            let bx = D3D11_BOX {
                                left: local_left as u32,
                                top: local_top as u32,
                                front: 0,
                                right: (local_left + win_w).min(raw_w) as u32,
                                bottom: (local_top + win_h).min(raw_h) as u32,
                                back: 1,
                            };
                            ctx.0.CopySubresourceRegion(
                                &screen.stg_tex,
                                0,
                                local_left as u32,
                                local_top as u32,
                                0,
                                &screen.rt_tex,
                                0,
                                Some(&bx),
                            );
                        }
                    } else {
                        for sc_r in &draw_scissors {
                            let cl = sc_r.left.clamp(0, raw_w);
                            let ct = sc_r.top.clamp(0, raw_h);
                            let cr = sc_r.right.clamp(0, raw_w);
                            let cb = sc_r.bottom.clamp(0, raw_h);
                            if cr > cl && cb > ct {
                                let bx = D3D11_BOX {
                                    left: cl as u32,
                                    top: ct as u32,
                                    front: 0,
                                    right: cr as u32,
                                    bottom: cb as u32,
                                    back: 1,
                                };
                                ctx.0.CopySubresourceRegion(
                                    &screen.stg_tex,
                                    0,
                                    cl as u32,
                                    ct as u32,
                                    0,
                                    &screen.rt_tex,
                                    0,
                                    Some(&bx),
                                );
                            }
                        }
                    }
                    ctx.0.Map(&screen.stg_tex, 0, D3D11_MAP_READ, 0, Some(&mut mapped)).is_ok()
                }
            };

            if map_ok && !mapped.pData.is_null() {
                let pitch_bytes = mapped.RowPitch as usize;
                let base_ptr = mapped.pData as *const u8;
                let mut all_ok = true;

                unsafe {
                    // Pseudo-fullscreen has one window per output; SwapChain mode also
                    // always uses one window per output even for multi-region masks.
                    if !reg_en || topo.use_swapchain {
                        if is_grayscale_mode(cur_mode) {
                            if !screen.last_bgra.is_empty() {
                                screen.last_bgra.clear();
                                screen.last_bgra.shrink_to_fit();
                            }
                            screen.last_gray.resize(raw_w as usize * raw_h as usize, 0);
                            draw_scissors.retain_mut(|area| {
                                let left = area.left as usize * 4;
                                let len = (area.right - area.left) as usize * 4;
                                let band = changed_gray_band(
                                    &mut screen.last_gray, raw_w as usize, *area, |y| {
                                        // Read only the clipped pixels copied into the mapped
                                        // staging texture, respecting the driver's row padding.
                                        std::slice::from_raw_parts(base_ptr.add(y * pitch_bytes + left), len)
                                    },
                                );
                                if force_redraw {
                                    return true;
                                }
                                if let Some(changed) = band {
                                    *area = changed;
                                    return true;
                                }
                                false
                            });
                        } else {
                            if !screen.last_gray.is_empty() {
                                screen.last_gray.clear();
                                screen.last_gray.shrink_to_fit();
                            }
                            screen.last_bgra.resize(raw_w as usize * raw_h as usize, 0);
                            draw_scissors.retain_mut(|area| {
                                let left = area.left as usize * 4;
                                let len = (area.right - area.left) as usize * 4;
                                let band = changed_bgra_band(
                                    &mut screen.last_bgra, raw_w as usize, *area, |y| {
                                        std::slice::from_raw_parts(base_ptr.add(y * pitch_bytes + left), len)
                                    },
                                );
                                if force_redraw {
                                    return true;
                                }
                                if let Some(changed) = band {
                                    *area = changed;
                                    return true;
                                }
                                false
                            });
                        }
                    }
                    if let Some(ref sc_out) = screen.swapchain_out {
                        {
                            let ctx = lock_unpoisoned(&context);
                            ctx.0.Unmap(&screen.stg_tex, 0);
                        }
                        if !draw_scissors.is_empty() {
                            let (bx, by, bw, bh) = sc_bounds;
                            let hwnd = screen.hwnds[0];
                            let applied = &mut topo.screen_applied_rects[idx][0];
                            let revealing = *applied != Some(sc_bounds);
                            {
                                let ctx = lock_unpoisoned(&context);
                                if reg_en {
                                    ctx.0.ClearRenderTargetView(&sc_out.rtv, &[0.0, 0.0, 0.0, 0.0]);
                                    for &(_, _, win_w, win_h, local_left, local_top) in
                                        &target_rects
                                    {
                                        let copy_box = D3D11_BOX {
                                            left: local_left as u32,
                                            top: local_top as u32,
                                            front: 0,
                                            right: (local_left + win_w).min(raw_w) as u32,
                                            bottom: (local_top + win_h).min(raw_h) as u32,
                                            back: 1,
                                        };
                                        ctx.0.CopySubresourceRegion(
                                            &sc_out.backbuf,
                                            0,
                                            local_left as u32,
                                            local_top as u32,
                                            0,
                                            &screen.rt_tex,
                                            0,
                                            Some(&copy_box),
                                        );
                                    }
                                } else {
                                    ctx.0.CopyResource(&sc_out.backbuf, &screen.rt_tex);
                                }
                            }
                            let params = DXGI_PRESENT_PARAMETERS::default();
                            let hr = sc_out.swapchain.Present1(0, DXGI_PRESENT(0), &params);
                            let present_ok = hr.is_ok() && dcomp_device.Commit().is_ok();
                            if revealing {
                                if present_ok
                                    && active.load(Ordering::Acquire)
                                    && cur_region_gen == REGION_GEN.load(Ordering::Acquire)
                                    && SetWindowPos(
                                        hwnd,
                                        HWND_TOPMOST,
                                        bx,
                                        by,
                                        bw,
                                        bh,
                                        SWP_NOACTIVATE | SWP_SHOWWINDOW,
                                    )
                                    .is_ok()
                                {
                                    if ensure_capture_exclusion(hwnd).is_err() {
                                        let _ = ShowWindow(hwnd, SW_HIDE);
                                        *applied = None;
                                        LAST_ERROR_CODE.store(ERR_WDA_UNSUPPORTED, Ordering::SeqCst);
                                        IS_HEALTHY.store(false, Ordering::SeqCst);
                                        running.store(false, Ordering::SeqCst);
                                        all_ok = false;
                                    } else {
                                        *applied = Some(sc_bounds);
                                    }
                                } else {
                                    let _ = ShowWindow(hwnd, SW_HIDE);
                                    *applied = None;
                                    all_ok = false;
                                }
                            } else {
                                all_ok &= present_ok;
                            }
                        }
                    } else {
                        // Copy only the dirty bounding box to user RAM and Unmap stg_tex
                        // BEFORE issuing any Win32k/GDI/DWM syscalls (SetWindowPos, GetDC,
                        // SetDIBitsToDevice, GdiFlush) to avoid WDDM/Win32k lock contention.
                        let mut copy_bounds: Option<RECT> = None;
                        if !draw_scissors.is_empty() {
                            for j in 0..active_hwnd_count {
                                let (x, y, win_w, win_h, local_left, local_top) = target_rects[j];
                                let bounds = (x, y, win_w, win_h);
                                let revealing = topo.screen_applied_rects[idx][j] != Some(bounds);
                                let target_box = RECT {
                                    left: local_left.clamp(0, raw_w),
                                    top: local_top.clamp(0, raw_h),
                                    right: (local_left + win_w).clamp(0, raw_w),
                                    bottom: (local_top + win_h).clamp(0, raw_h),
                                };
                                let mut extend = |r: RECT| {
                                    if r.right <= r.left || r.bottom <= r.top {
                                        return;
                                    }
                                    copy_bounds = Some(match copy_bounds {
                                        None => r,
                                        Some(cur) => RECT {
                                            left: cur.left.min(r.left),
                                            top: cur.top.min(r.top),
                                            right: cur.right.max(r.right),
                                            bottom: cur.bottom.max(r.bottom),
                                        },
                                    });
                                };
                                if frame_full && (reg_en || revealing) {
                                    extend(target_box);
                                } else {
                                    for sc_r in &draw_scissors {
                                        if let Some(ov) = intersect_rect(sc_r, &target_box) {
                                            extend(ov);
                                        }
                                    }
                                }
                            }
                        }

                        let packed_meta = copy_bounds.map(|area| {
                            let (cw, _ch, cstride) =
                                pack_bgra_subrect(base_ptr, pitch_bytes, area, &mut gdi_copy_buf);
                            (area, cw as i32, cstride)
                        });
                        {
                            let ctx = lock_unpoisoned(&context);
                            ctx.0.Unmap(&screen.stg_tex, 0);
                        }

                        if let Some((copy_area, copy_w_px, copy_stride)) = packed_meta {
                            for j in 0..active_hwnd_count {
                                if draw_scissors.is_empty() {
                                    break;
                                }
                                let (x, y, win_w, win_h, local_left, local_top) = target_rects[j];
                                let hwnd = screen.hwnds[j];
                                let bounds = (x, y, win_w, win_h);
                                let applied = &mut topo.screen_applied_rects[idx][j];
                                let revealing = *applied != Some(bounds);
                                // Use alpha=1 (visually imperceptible) during initial allocation so
                                // Windows 10 Win32k/DWM allocates an active non-culled redirection
                                // surface rather than rejecting SetDIBitsToDevice on an alpha=0 window.
                                if revealing {
                                    if set_overlay_alpha(hwnd, 1).is_err()
                                        || SetWindowPos(hwnd, HWND_TOPMOST, x, y, win_w, win_h,
                                            SWP_NOACTIVATE | SWP_SHOWWINDOW).is_err()
                                    {
                                        let _ = ShowWindow(hwnd, SW_HIDE);
                                        *applied = None;
                                        all_ok = false;
                                        continue;
                                    }
                                    if ensure_capture_exclusion(hwnd).is_err() {
                                        let _ = ShowWindow(hwnd, SW_HIDE);
                                        *applied = None;
                                        LAST_ERROR_CODE.store(ERR_WDA_UNSUPPORTED, Ordering::SeqCst);
                                        IS_HEALTHY.store(false, Ordering::SeqCst);
                                        running.store(false, Ordering::SeqCst);
                                        all_ok = false;
                                        break;
                                    }
                                }
                                let win_hdc = GetDC(hwnd);
                                if win_hdc.is_invalid() {
                                    if revealing {
                                        let _ = ShowWindow(hwnd, SW_HIDE);
                                        *applied = None;
                                    }
                                    all_ok = false;
                                    continue;
                                }
                                let blit_slice = |dl: i32, dt: i32, dr: i32, db: i32| {
                                    let dl_c = dl.max(copy_area.left);
                                    let dt_c = dt.max(copy_area.top);
                                    let dr_c = dr.min(copy_area.right);
                                    let db_c = db.min(copy_area.bottom);
                                    let bw = dr_c - dl_c;
                                    let bh = db_c - dt_c;
                                    if bw <= 0 || bh <= 0 || copy_w_px <= 0 {
                                        return true;
                                    }
                                    let bmi = BITMAPINFO {
                                        bmiHeader: BITMAPINFOHEADER {
                                            biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                                            biWidth: copy_w_px,
                                            biHeight: -bh,
                                            biPlanes: 1,
                                            biBitCount: 32,
                                            biCompression: BI_RGB.0,
                                            ..Default::default()
                                        },
                                        ..Default::default()
                                    };
                                    let row_ptr = gdi_copy_buf
                                        .as_ptr()
                                        .add((dt_c - copy_area.top) as usize * copy_stride)
                                        as *const c_void;
                                    let res = SetDIBitsToDevice(
                                        win_hdc,
                                        dl_c - local_left,
                                        dt_c - local_top,
                                        bw as u32,
                                        bh as u32,
                                        dl_c - copy_area.left,
                                        0,
                                        0,
                                        bh as u32,
                                        row_ptr,
                                        &bmi,
                                        DIB_RGB_COLORS,
                                    );
                                    res > 0
                                };

                                let mut painted = true;
                                if frame_full && (reg_en || revealing) {
                                    painted = blit_slice(local_left, local_top, local_left + win_w, local_top + win_h);
                                } else {
                                    let target_box = RECT {
                                        left: local_left,
                                        top: local_top,
                                        right: local_left + win_w,
                                        bottom: local_top + win_h,
                                    };
                                    for sc_r in &draw_scissors {
                                        if let Some(ov) = intersect_rect(sc_r, &target_box) {
                                            if !blit_slice(ov.left, ov.top, ov.right, ov.bottom) {
                                                painted = false;
                                            }
                                        }
                                    }
                                }
                                let _ = ReleaseDC(hwnd, win_hdc);
                                if revealing {
                                    let _ = GdiFlush();
                                    if painted
                                        && active.load(Ordering::Acquire)
                                        && cur_region_gen == REGION_GEN.load(Ordering::Acquire)
                                        && set_overlay_alpha(hwnd, 255).is_ok()
                                    {
                                        *applied = Some(bounds);
                                    } else {
                                        let _ = ShowWindow(hwnd, SW_HIDE);
                                        *applied = None;
                                        painted = false;
                                    }
                                }
                                all_ok &= painted;
                            }
                        }
                    }
                }

                if !IS_HEALTHY.load(Ordering::Relaxed) {
                    break;
                }
                // A toggle during a blit cancels the frame, not a presentation error.
                if !active.load(Ordering::Acquire) || cur_region_gen != REGION_GEN.load(Ordering::Acquire) {
                    continue;
                }
                if all_ok {
                    if !draw_scissors.is_empty() {
                        FRAME_COUNT.fetch_add(1, Ordering::Relaxed);
                        CNT_PRESENT_OK.fetch_add(1, Ordering::Relaxed);
                        rebuild_limiter.note_healthy_present(Instant::now());
                    }
                    topo.screen_has_presented[idx] = true;
                    topo.screen_present_err_streak[idx] = 0;
                    topo.screen_applied_clipped[idx] = reg_en;
                    topo.screen_applied_modes[idx] = cur_mode;
                    if topo.use_swapchain {
                        topo.screen_applied_regions[idx].clear();
                        topo.screen_applied_regions[idx].extend_from_slice(&target_rects);
                    }
                } else {
                    LAST_ERROR_CODE.store(ERR_PRESENT, Ordering::SeqCst);
                    topo.screen_has_presented[idx] = false;
                    topo.screen_present_err_streak[idx] =
                        topo.screen_present_err_streak[idx].saturating_add(1);
                    CNT_PRESENT_ERR.fetch_add(1, Ordering::Relaxed);
                    if topo.screen_present_err_streak[idx] >= 5 {
                        IS_HEALTHY.store(false, Ordering::SeqCst);
                        running.store(false, Ordering::SeqCst);
                        break;
                    }
                }
            } else {
                if unsafe { device.GetDeviceRemovedReason().is_err() } {
                    LAST_ERROR_CODE.store(ERR_D3D_INIT, Ordering::SeqCst);
                    IS_HEALTHY.store(false, Ordering::SeqCst);
                    running.store(false, Ordering::SeqCst);
                    break;
                }
                LAST_ERROR_CODE.store(ERR_PRESENT, Ordering::SeqCst);
                topo.screen_has_presented[idx] = false;
                topo.screen_present_err_streak[idx] =
                    topo.screen_present_err_streak[idx].saturating_add(1);
                CNT_PRESENT_ERR.fetch_add(1, Ordering::Relaxed);
                if topo.screen_present_err_streak[idx] >= 5 {
                    IS_HEALTHY.store(false, Ordering::SeqCst);
                    running.store(false, Ordering::SeqCst);
                    break;
                }
            }
        }

        if any_rendered {
            last_activity = Instant::now();
            timer_period.set(true);
            // Yield between continuous dual-monitor frames so the Qt UI thread
            // and drawing-app input loop are never starved on busy systems.
            thread::yield_now();
        } else if !any_visible_target {
            timer_period.set(false);
            let lk = lock_unpoisoned(&shared_notify.0);
            if running.load(Ordering::Relaxed) && active.load(Ordering::Relaxed) {
                let _ = shared_notify.1.wait_timeout(lk, Duration::from_millis(16));
            }
        } else {
            let idle_wait = if last_activity.elapsed() >= Duration::from_millis(250) {
                timer_period.set(false);
                Duration::from_millis(16)
            } else {
                Duration::from_millis(4)
            };
            let any_pending_frame = topo.screens.iter().any(|s| s.has_new_frame.load(Ordering::Acquire));
            if !any_pending_frame {
                let lk = lock_unpoisoned(&shared_notify.0);
                let still_empty = !topo.screens.iter().any(|s| s.has_new_frame.load(Ordering::Acquire));
                if still_empty && running.load(Ordering::Relaxed) && active.load(Ordering::Relaxed) {
                    let _ = shared_notify.1.wait_timeout(lk, idle_wait);
                }
            }
        }
    }

    running.store(false, Ordering::SeqCst);
    active.store(false, Ordering::SeqCst);
    println!("[Render] Loop exited. Waiting for capture threads...");
    let _ = teardown_topology_state(topo, &active_hwnds);
    timer_period.set(false);
    println!("[Render] Exited cleanly.");
}

#[no_mangle]
pub extern "C" fn dcomp_filter_raise_overlays() {
    OVERLAY_RAISE_GEN.fetch_add(1, Ordering::Relaxed);
}

#[no_mangle]
pub extern "C" fn dcomp_filter_set_mode(mode: i32) {
    FILTER_MODE.store(mode, Ordering::SeqCst);
    let session_guard = lock_unpoisoned(&SESSION);
    if let Some(session) = session_guard.as_ref() {
        session.mode.store(mode, Ordering::SeqCst);
        notify_session(session);
    }
}

#[no_mangle]
pub extern "C" fn dcomp_filter_get_mode_count() -> i32 {
    MODE_COUNT as i32
}

#[no_mangle]
pub extern "C" fn dcomp_filter_set_target(screen_index: i32) -> bool {
    TARGET_SCREEN.store(screen_index, Ordering::SeqCst);
    let session_guard = lock_unpoisoned(&SESSION);
    if let Some(session) = session_guard.as_ref() {
        session.target_screen.store(screen_index, Ordering::SeqCst);
        notify_session(session);
    }
    true
}

fn update_regions_vec(new_regions: Vec<RegionRect>) {
    {
        let mut guard = lock_unpoisoned(&REGIONS);
        if *guard == new_regions {
            return;
        }
        *guard = new_regions;
        REGION_GEN.fetch_add(1, Ordering::Release);
    }
    let session_guard = lock_unpoisoned(&SESSION);
    if let Some(session) = session_guard.as_ref() {
        notify_session(session);
    }
}

#[no_mangle]
pub extern "C" fn dcomp_filter_set_region(x: i32, y: i32, w: i32, h: i32) -> bool {
    if w > 0 && h > 0 {
        update_regions_vec(vec![RegionRect { x, y, w, h }]);
    } else {
        update_regions_vec(Vec::new());
    }
    true
}

/// # Safety
/// When `rects` is non-null and `count > 0`, `rects` must point to at least
/// `count.min(MAX_REGIONS)` properly initialized `RegionRect` elements.
#[no_mangle]
pub unsafe extern "C" fn dcomp_filter_set_regions(rects: *const RegionRect, count: i32) -> bool {
    if rects.is_null() || count <= 0 {
        update_regions_vec(Vec::new());
        return true;
    }
    let n = (count as usize).min(MAX_REGIONS);
    let slice = std::slice::from_raw_parts(rects, n);
    let valid: Vec<RegionRect> = slice
        .iter()
        .copied()
        .filter(|r| r.w > 0 && r.h > 0)
        .collect();
    update_regions_vec(valid);
    true
}

#[no_mangle]
pub extern "C" fn dcomp_filter_is_active() -> bool {
    let session_guard = lock_unpoisoned(&SESSION);
    if let Some(session) = session_guard.as_ref() {
        session.active.load(Ordering::SeqCst)
            && session.running.load(Ordering::SeqCst)
            && IS_HEALTHY.load(Ordering::SeqCst)
    } else {
        false
    }
}

#[no_mangle]
pub extern "C" fn dcomp_filter_is_healthy() -> bool {
    IS_HEALTHY.load(Ordering::SeqCst)
}

#[no_mangle]
pub extern "C" fn dcomp_filter_get_last_error() -> u32 {
    LAST_ERROR_CODE.load(Ordering::SeqCst)
}

#[no_mangle]
pub extern "C" fn dcomp_filter_set_present_mode(mode: i32) -> bool {
    if mode != PRESENT_MODE_GDI && mode != PRESENT_MODE_SWAPCHAIN {
        return false;
    }
    let prev = PRESENT_MODE.swap(mode, Ordering::SeqCst);
    if prev != mode {
        PRESENT_MODE_GEN.fetch_add(1, Ordering::Release);
        let session_guard = lock_unpoisoned(&SESSION);
        if let Some(session) = session_guard.as_ref() {
            notify_session(session);
        }
    }
    true
}

#[no_mangle]
pub extern "C" fn dcomp_filter_get_present_mode() -> i32 {
    PRESENT_MODE.load(Ordering::SeqCst)
}

#[no_mangle]
pub extern "C" fn dcomp_filter_get_screen_count() -> i32 {
    unsafe {
        if let Ok(factory) = CreateDXGIFactory1::<IDXGIFactory1>() {
            let outputs = find_first_attached_outputs(&factory);
            if !outputs.is_empty() {
                return outputs.len() as i32;
            }
        }
    }
    1
}

/// Query physical desktop rectangle and GDI device name (`\\.\DISPLAYx`) for a
/// screen by its canonical DComp index (0-based, matching `dcomp_filter_set_target`).
///
/// # Safety
/// When non-null, `out_rect` must point to a writable `RegionRect`, and when
/// non-null with `name_cap > 0`, `out_device_name` must point to a writable
/// buffer of at least `name_cap` `u16` code units.
#[no_mangle]
pub unsafe extern "C" fn dcomp_filter_get_screen_info(
    screen_index: i32,
    out_rect: *mut RegionRect,
    out_device_name: *mut u16,
    name_cap: i32,
) -> bool {
    if screen_index < 0 {
        return false;
    }
    let Ok(factory) = CreateDXGIFactory1::<IDXGIFactory1>() else {
        return false;
    };
    let outputs = find_first_attached_outputs(&factory);
    let Some((_, desc)) = outputs.get(screen_index as usize) else {
        return false;
    };
    if !out_rect.is_null() {
        let r = desc.DesktopCoordinates;
        *out_rect = RegionRect {
            x: r.left,
            y: r.top,
            w: r.right - r.left,
            h: r.bottom - r.top,
        };
    }
    if !out_device_name.is_null() && name_cap > 0 {
        let cap = name_cap as usize;
        let src_len = desc
            .DeviceName
            .iter()
            .position(|&c| c == 0)
            .unwrap_or(desc.DeviceName.len());
        let copy_len = src_len.min(cap - 1);
        std::ptr::copy_nonoverlapping(desc.DeviceName.as_ptr(), out_device_name, copy_len);
        *out_device_name.add(copy_len) = 0;
    }
    true
}

#[no_mangle]
pub extern "C" fn dcomp_filter_get_frame_count() -> u64 {
    FRAME_COUNT.load(Ordering::Relaxed)
}

/// # Safety
/// When non-null, `out` must point to a writable array of at least 6 `u64` elements.
#[no_mangle]
pub unsafe extern "C" fn dcomp_filter_get_stats(out: *mut u64) {
    if out.is_null() {
        return;
    }
    *out.add(0) = CNT_ACQ_OK.load(Ordering::Relaxed);
    *out.add(1) = CNT_ACQ_TIMEOUT.load(Ordering::Relaxed);
    *out.add(2) = CNT_RES_SOME.load(Ordering::Relaxed);
    *out.add(3) = CNT_RES_NONE.load(Ordering::Relaxed);
    *out.add(4) = CNT_PRESENT_OK.load(Ordering::Relaxed);
    *out.add(5) = CNT_PRESENT_ERR.load(Ordering::Relaxed);
}

#[no_mangle]
pub extern "C" fn dcomp_filter_cleanup() {
    println!("[Cleanup] Starting cleanup...");
    let old_session = {
        let mut session_guard = lock_unpoisoned(&SESSION);
        session_guard.take()
    };
    let clean = match old_session {
        Some(session) => join_session_bounded(session, SESSION_JOIN_TIMEOUT),
        None => true,
    };
    if clean && !TEARDOWN_TIMED_OUT.load(Ordering::SeqCst) {
        IS_HEALTHY.store(true, Ordering::SeqCst);
    }
    println!("[Cleanup] Completed (clean={}).", clean);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn first_pointer_update_is_not_a_desktop_frame() {
        let mut info = DXGI_OUTDUPL_FRAME_INFO {
            LastMouseUpdateTime: 123,
            ..Default::default()
        };
        assert!(!has_desktop_pixels(&info));
        info.LastPresentTime = 456;
        assert!(has_desktop_pixels(&info));
        info.LastPresentTime = 0;
        info.AccumulatedFrames = 1;
        assert!(has_desktop_pixels(&info));
    }

    #[test]
    fn new_region_discards_pending_pixels_from_previous_capture() {
        let mut dirty = PendingDirty::default();
        let area = RECT { left: 10, top: 10, right: 50, bottom: 30 };
        dirty.begin_capture(1);
        dirty.push_full();
        dirty.begin_capture(2);
        dirty.push_rect(area);
        dirty.begin_capture(2);
        assert_eq!(dirty.take(), (false, vec![area]));
        dirty.push_rect(area);
        dirty.begin_capture(3);
        assert_eq!(dirty.take(), (false, vec![]));
    }

    #[test]
    fn desktop_and_surface_rects_round_trip_for_all_rotations() {
        let area = RECT { left: 1, top: 3, right: 4, bottom: 8 };
        let full = RECT { left: 0, top: 0, right: 6, bottom: 10 };
        for (rotation, size, expected) in [
            (DXGI_MODE_ROTATION_IDENTITY, (6, 10), area),
            (DXGI_MODE_ROTATION_ROTATE90, (10, 6), RECT { left: 3, top: 2, right: 8, bottom: 5 }),
            (DXGI_MODE_ROTATION_ROTATE180, (6, 10), RECT { left: 2, top: 2, right: 5, bottom: 7 }),
            (DXGI_MODE_ROTATION_ROTATE270, (10, 6), RECT { left: 2, top: 1, right: 7, bottom: 4 }),
        ] {
            let transform = OutputTransform { width: 6, height: 10, rotation };
            assert_eq!(transform.surface_size(), size);
            assert_eq!(transform.surface_rect(area), expected);
            assert_eq!(transform.desktop_rect(expected), area);
            assert_eq!(transform.surface_rect(full), RECT {
                left: 0, top: 0, right: size.0 as i32, bottom: size.1 as i32
            });
        }
    }

    #[test]
    fn region_spanning_portrait_and_landscape_uses_local_surface_bounds() {
        let portrait = RECT { left: -1080, top: -120, right: 0, bottom: 1800 };
        let landscape = RECT { left: 0, top: 0, right: 2560, bottom: 1440 };
        let regions = [RegionRect { x: -50, y: 1300, w: 150, h: 240 }];
        let mut out = Vec::new();
        compute_screen_target_rects(&landscape, 0, -1, true, &regions, &mut out);
        assert_eq!(out, vec![(0, 1300, 100, 140, 0, 1300)]);
        compute_screen_target_rects(&portrait, 1, -1, true, &regions, &mut out);
        assert_eq!(out, vec![(-50, 1300, 50, 240, 1030, 1420)]);
        let transform = OutputTransform::new(&DXGI_OUTPUT_DESC {
            DesktopCoordinates: portrait,
            Rotation: DXGI_MODE_ROTATION_ROTATE90,
            ..Default::default()
        });
        let (_, _, w, h, x, y) = out[0];
        let area = RECT { left: x, top: y, right: x + w, bottom: y + h };
        let surface = transform.surface_rect(area);
        assert_eq!(surface, RECT { left: 1420, top: 0, right: 1660, bottom: 50 });
        assert_eq!(transform.desktop_rect(surface), area);
    }

    #[test]
    fn test_compute_screen_target_rects_pseudo_fullscreen_multi_monitor() {
        let mut out = Vec::new();
        let mon0 = RECT { left: 0, top: 0, right: 2560, bottom: 1600 };
        let mon1 = RECT { left: 2560, top: 0, right: 4480, bottom: 1080 };
        let mon2 = RECT { left: -1920, top: -1080, right: 0, bottom: 0 };

        // Target all (-1): each monitor gets its own pseudo-fullscreen rect with a small bottom strip left uncovered
        compute_screen_target_rects(&mon0, 0, -1, false, &[], &mut out);
        assert_eq!(out, vec![(0, 0, 2560, 1597, 0, 0)]);

        compute_screen_target_rects(&mon1, 1, -1, false, &[], &mut out);
        assert_eq!(out, vec![(2560, 0, 1920, 1078, 0, 0)]);

        compute_screen_target_rects(&mon2, 2, -1, false, &[], &mut out);
        assert_eq!(out, vec![(-1920, -1080, 1920, 1078, 0, 0)]);

        // Targeted single screen (1) hides screen 0
        compute_screen_target_rects(&mon0, 0, 1, false, &[], &mut out);
        assert!(out.is_empty());
        compute_screen_target_rects(&mon1, 1, 1, false, &[], &mut out);
        assert_eq!(out, vec![(2560, 0, 1920, 1078, 0, 0)]);
    }

    #[test]
    fn portrait_overlay_leaves_the_bottom_strip_in_desktop_coordinates() {
        let portrait = RECT { left: 3840, top: -140, right: 5440, bottom: 2420 };
        let mut out = Vec::new();
        for target in [-1, 1] {
            compute_screen_target_rects(&portrait, 1, target, false, &[], &mut out);
            assert_eq!(out, vec![(3840, -140, 1600, 2556, 0, 0)]);
        }
    }

    #[test]
    fn canonical_output_sort_key_puts_primary_first_and_orders_display_numbers_naturally() {
        let mut items = vec![
            (
                "\\\\.\\DISPLAY10",
                RECT { left: 5440, top: 0, right: 7360, bottom: 1080 },
            ),
            (
                "\\\\.\\DISPLAY1",
                RECT { left: 3840, top: -140, right: 5440, bottom: 2420 },
            ),
            (
                "\\\\.\\DISPLAY3",
                RECT { left: -2560, top: 558, right: 0, bottom: 1998 },
            ),
            (
                "\\\\.\\DISPLAY2",
                RECT { left: 0, top: 0, right: 3840, bottom: 2160 },
            ),
        ];
        items.sort_by(|(na, ra), (nb, rb)| {
            canonical_output_sort_key(ra, na).cmp(&canonical_output_sort_key(rb, nb))
        });
        let ordered: Vec<&str> = items.into_iter().map(|(n, _)| n).collect();
        assert_eq!(
            ordered,
            vec![
                "\\\\.\\DISPLAY2",
                "\\\\.\\DISPLAY1",
                "\\\\.\\DISPLAY3",
                "\\\\.\\DISPLAY10",
            ]
        );
    }

    #[test]
    fn test_compute_screen_target_rects_multi_region() {
        let mut out = Vec::new();
        let mon0 = RECT { left: 0, top: 0, right: 1920, bottom: 1080 };
        let mon1 = RECT { left: 1920, top: 0, right: 3840, bottom: 1080 };
        let regions = vec![
            RegionRect { x: 100, y: 100, w: 500, h: 400 },
            RegionRect { x: 1700, y: 200, w: 600, h: 300 }, // spans mon0 & mon1
        ];
        compute_screen_target_rects(&mon0, 0, -1, true, &regions, &mut out);
        assert_eq!(out, vec![
            (100, 100, 500, 400, 100, 100),
            (1700, 200, 220, 300, 1700, 200),
        ]);
        compute_screen_target_rects(&mon1, 1, -1, true, &regions, &mut out);
        assert_eq!(out, vec![
            (1920, 200, 380, 300, 0, 200),
        ]);
    }

    #[test]
    fn pending_frames_do_not_duplicate_covered_pixels() {
        let small = RECT { left: 120, top: 100, right: 200, bottom: 300 };
        let big = RECT { left: 0, top: 0, right: 3840, bottom: 2156 };
        let mut pending = PendingDirty::default();
        for rect in [small, big, big, small] {
            pending.push_rect(rect);
        }
        assert_eq!(pending.take(), (false, vec![big]));
    }

    #[test]
    fn unchanged_overlay_is_not_blitted_again() {
        let full = RECT { left: 0, top: 0, right: 4, bottom: 5 };
        let mut last = vec![0; 20];
        let mut pixels = [[60u8; 16]; 5];
        assert_eq!(changed_gray_band(&mut last, 4, full, |y| &pixels[y]), Some(full));
        assert_eq!(changed_gray_band(&mut last, 4, full, |y| &pixels[y]), None);

        // A partial update must not change the cached pixels to its left.
        pixels[1][4..8].fill(120);
        pixels[2][0..4].fill(100);
        pixels[3][8..12].fill(80);
        let area = RECT { left: 1, right: 3, ..full };
        assert_eq!(changed_gray_band(&mut last, 4, area, |y| &pixels[y][4..12]),
            Some(RECT { top: 1, bottom: 4, ..area }));
        assert_eq!(changed_gray_band(&mut last, 4, full, |y| &pixels[y]),
            Some(RECT { top: 2, bottom: 3, ..full }));
        assert_eq!(changed_gray_band(&mut last, 4, full, |y| &pixels[y]), None);
    }

    #[test]
    fn test_dirty_rect_intersection_and_pending_accumulation() {
        let a = RECT { left: 100, top: 100, right: 400, bottom: 300 };
        let b = RECT { left: 250, top: 200, right: 600, bottom: 500 };
        assert_eq!(intersect_rect(&a, &b), Some(RECT { left: 250, top: 200, right: 400, bottom: 300 }));
        let disjoint = RECT { left: 500, top: 100, right: 700, bottom: 200 };
        assert_eq!(intersect_rect(&a, &disjoint), None);

        let mut pd = PendingDirty::default();
        for i in 0..20 {
            pd.push_rect(RECT { left: i * 10, top: 0, right: i * 10 + 5, bottom: 20 });
        }
        let (full, rects) = pd.take();
        assert!(!full);
        assert_eq!(rects.len(), MAX_DIRTY_RECTS);
        assert_eq!(rects.last().unwrap().right, 19 * 10 + 5);

        pd.push_rect(a);
        pd.push_full();
        pd.push_rect(b);
        let (full2, rects2) = pd.take();
        assert!(full2);
        assert!(rects2.is_empty());
    }

    #[test]
    fn test_pipeline() {
        println!("=== Starting test_pipeline ===");
        unsafe {
            let _ = SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
            let hdesk = OpenInputDesktop(0, 0, 0x01ff);
            if hdesk != 0 {
                let _ = SetThreadDesktop(hdesk);
            }

            let factory: IDXGIFactory6 = CreateDXGIFactory2(DXGI_CREATE_FACTORY_FLAGS(0)).expect("CreateDXGIFactory2 failed");
            let adapter = factory.EnumAdapters1(0).expect("adapter 0 failed");

            let feature_levels = [D3D_FEATURE_LEVEL_11_1, D3D_FEATURE_LEVEL_11_0];
            let mut dev = None;
            let mut ctx = None;
            let hr = D3D11CreateDevice(
                &adapter,
                D3D_DRIVER_TYPE_UNKNOWN,
                None,
                D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                Some(&feature_levels),
                D3D11_SDK_VERSION,
                Some(&mut dev),
                None,
                Some(&mut ctx),
            );
            assert!(hr.is_ok());
            let dev = dev.unwrap();

            let mut out_idx = 0;
            while let Ok(output) = adapter.EnumOutputs(out_idx) {
                let out_desc = output.GetDesc().unwrap();
                let out_name = String::from_utf16_lossy(&out_desc.DeviceName);
                let out_name = out_name.trim_matches('\0');
                println!("Testing Output [{}]: {} ({:?})", out_idx, out_name, out_desc.DesktopCoordinates);

                let output1: IDXGIOutput1 = output.cast().unwrap();
                match output1.DuplicateOutput(&dev) {
                    Ok(dup) => {
                        println!("  DuplicateOutput: SUCCESS on Output [{}]!", out_idx);
                        let mut _frame_count = 0;
                        let start = std::time::Instant::now();
                        while start.elapsed() < Duration::from_secs(2) {
                            let mut f_info = DXGI_OUTDUPL_FRAME_INFO::default();
                            let mut d_res = None;
                            match dup.AcquireNextFrame(20, &mut f_info, &mut d_res) {
                                Ok(_) => {
                                    _frame_count += 1;
                                    if _frame_count == 1 {
                                        let tex: ID3D11Texture2D = d_res.as_ref().unwrap().cast().unwrap();
                                        let mut desc = D3D11_TEXTURE2D_DESC::default();
                                        tex.GetDesc(&mut desc);
                                        let transform = OutputTransform::new(&out_desc);
                                        assert_eq!((desc.Width, desc.Height), transform.surface_size());
                                    }
                                    let _ = dup.ReleaseFrame();
                                }
                                Err(e) => {
                                    if e.code() != DXGI_ERROR_WAIT_TIMEOUT {
                                        println!("Acquire error: {:?}", e);
                                    }
                                }
                            }
                        }
                    }
                    Err(e) => {
                        println!("DuplicateOutput failed: {:?}", e);
                    }
                }
                out_idx += 1;
            }

            let dxgi_dev: IDXGIDevice = dev.cast().unwrap();
            let dcomp_dev: IDCompositionDevice = DCompositionCreateDevice(&dxgi_dev).unwrap();

            let hwnd = create_screen_overlay_window(0, 0, 800, 600).unwrap();
            let dcomp_target = dcomp_dev.CreateTargetForHwnd(hwnd, true).unwrap();
            let dcomp_visual = dcomp_dev.CreateVisual().unwrap();
            dcomp_target.SetRoot(&dcomp_visual).unwrap();

            let sc_desc = DXGI_SWAP_CHAIN_DESC1 {
                Width: 800,
                Height: 600,
                Format: DXGI_FORMAT_B8G8R8A8_UNORM,
                SampleDesc: DXGI_SAMPLE_DESC { Count: 1, Quality: 0 },
                BufferUsage: DXGI_USAGE_RENDER_TARGET_OUTPUT,
                BufferCount: 2,
                Scaling: DXGI_SCALING_STRETCH,
                SwapEffect: DXGI_SWAP_EFFECT_FLIP_DISCARD,
                AlphaMode: DXGI_ALPHA_MODE_PREMULTIPLIED,
                Flags: 0,
                ..Default::default()
            };
            let factory2: IDXGIFactory2 = adapter.GetParent().unwrap();
            let sc = factory2.CreateSwapChainForComposition(&dev, &sc_desc, None).unwrap();
            dcomp_visual.SetContent(&sc).unwrap();
            dcomp_dev.Commit().unwrap();

            let _ = DestroyWindow(hwnd);
        }
        println!("=== Finished test_pipeline ===");
    }

    #[test]
    fn all_embedded_shaders_have_dxbc_header() {
        assert!(VS_DXBC.len() >= 4 && &VS_DXBC[..4] == b"DXBC");
        assert!(
            crate::shader::PICKER_CS_DXBC.len() >= 4
                && &crate::shader::PICKER_CS_DXBC[..4] == b"DXBC"
        );
        assert_eq!(PS_DXBC.len(), MODE_COUNT);
        for (idx, bytecode) in PS_DXBC.iter().enumerate() {
            assert!(
                bytecode.len() >= 4 && &bytecode[..4] == b"DXBC",
                "PS_DXBC[{}] missing DXBC header",
                idx
            );
        }
    }

    #[test]
    fn mode_normalization_and_grayscale_classification() {
        assert_eq!(normalize_mode(-1), 0);
        assert_eq!(normalize_mode(10), 0);
        assert_eq!(normalize_mode(0), 0);
        assert_eq!(normalize_mode(9), 9);
        for m in 0..=4 {
            assert!(is_grayscale_mode(m), "mode {} should be grayscale", m);
        }
        for m in 5..=9 {
            assert!(!is_grayscale_mode(m), "mode {} should be color/mirror", m);
        }
    }

    #[test]
    fn mirror_rect_in_bounds_and_rotations_round_trip() {
        let r = RECT {
            left: 110,
            top: 20,
            right: 160,
            bottom: 80,
        };
        let mirrored = mirror_rect_in_bounds(r, 100, 300);
        assert_eq!(
            (mirrored.left, mirrored.top, mirrored.right, mirrored.bottom),
            (240, 20, 290, 80)
        );
        let back = mirror_rect_in_bounds(mirrored, 100, 300);
        assert_eq!((back.left, back.top, back.right, back.bottom), (110, 20, 160, 80));

        let rotations = [
            DXGI_MODE_ROTATION_IDENTITY,
            DXGI_MODE_ROTATION_ROTATE90,
            DXGI_MODE_ROTATION_ROTATE180,
            DXGI_MODE_ROTATION_ROTATE270,
        ];
        for (code, rot) in rotations.iter().enumerate() {
            assert_eq!(rotation_code(*rot), code as u32);
            let t = OutputTransform {
                width: 1920,
                height: 1080,
                rotation: *rot,
            };
            let px = 120;
            let py = 340;
            let left = 100;
            let right = 500;
            let mirrored_px = left + right - 1 - px;
            let (sx, sy) = geometry::mirror_desktop_pixel_to_surface(t, px, py, left, right);
            let (ex, ey) = t.surface_edge(mirrored_px, py);
            let (ex2, ey2) = t.surface_edge(mirrored_px + 1, py + 1);
            assert_eq!((sx, sy), (ex.min(ex2), ey.min(ey2)));
        }
    }

    #[test]
    fn changed_bgra_band_detects_red_and_green_only_changes() {
        let width = 4;
        let height = 3;
        let area = RECT {
            left: 0,
            top: 0,
            right: width as i32,
            bottom: height as i32,
        };
        let mut last = vec![0u32; width * height];
        let mut frame = vec![0u8; width * height * 4];
        // Baseline matches zeros -> None
        assert!(changed_bgra_band(&mut last, width, area, |y| {
            &frame[y * width * 4..(y + 1) * width * 4]
        })
        .is_none());
        // Change ONLY the red channel on row 1 (index +2 in BGRA)
        frame[(width + 2) * 4 + 2] = 200;
        let b1 = changed_bgra_band(&mut last, width, area, |y| {
            &frame[y * width * 4..(y + 1) * width * 4]
        });
        assert_eq!(b1.map(|r| (r.top, r.bottom)), Some((1, 2)));
        // Unchanged second pass -> None
        assert!(changed_bgra_band(&mut last, width, area, |y| {
            &frame[y * width * 4..(y + 1) * width * 4]
        })
        .is_none());
        // Change ONLY the green channel on row 2 (index +1 in BGRA)
        frame[(2 * width) * 4 + 1] = 150;
        let b2 = changed_bgra_band(&mut last, width, area, |y| {
            &frame[y * width * 4..(y + 1) * width * 4]
        });
        assert_eq!(b2.map(|r| (r.top, r.bottom)), Some((2, 3)));
    }

    unsafe extern "system" fn test_target_wnd_proc(
        hwnd: HWND,
        msg: u32,
        wparam: WPARAM,
        lparam: LPARAM,
    ) -> LRESULT {
        DefWindowProcW(hwnd, msg, wparam, lparam)
    }

    unsafe fn pump_test_messages() {
        let mut msg = MSG::default();
        while PeekMessageW(&mut msg, HWND::default(), 0, 0, PM_REMOVE).as_bool() {
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }

    unsafe fn create_test_underlying_window(x: i32, y: i32, w: i32, h: i32) -> HWND {
        let instance = GetModuleHandleW(None).unwrap();
        let class_name = windows::core::w!("ColorinkOverlayTestTargetClass");
        let wc = WNDCLASSW {
            lpfnWndProc: Some(test_target_wnd_proc),
            hInstance: instance.into(),
            lpszClassName: class_name,
            ..Default::default()
        };
        let _ = RegisterClassW(&wc);
        CreateWindowExW(
            WS_EX_TOPMOST,
            class_name,
            windows::core::w!("ColorinkOverlayTestTarget"),
            WS_POPUP | WS_VISIBLE,
            x,
            y,
            w,
            h,
            None,
            None,
            instance,
            None,
        )
        .unwrap()
    }

    #[test]
    fn overlay_window_styles_messages_and_click_through() {
        use windows::Win32::Foundation::POINT;
        unsafe {
            let _ = SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
            let hdesk = OpenInputDesktop(0, 0, 0x01ff);
            if hdesk != 0 {
                let _ = SetThreadDesktop(hdesk);
            }
            let target = create_test_underlying_window(120, 120, 220, 160);
            let hwnd = create_screen_overlay_window(120, 120, 220, 160).unwrap();

            let ex_style = GetWindowLongW(hwnd, GWL_EXSTYLE) as u32;
            let required = WS_EX_TOPMOST.0
                | WS_EX_TOOLWINDOW.0
                | WS_EX_TRANSPARENT.0
                | WS_EX_LAYERED.0
                | WS_EX_NOACTIVATE.0;
            assert_eq!(
                ex_style & required,
                required,
                "overlay missing required extended styles: got 0x{:08x}, expected bits 0x{:08x}",
                ex_style,
                required
            );

            assert_eq!(SendMessageW(hwnd, WM_NCHITTEST, WPARAM(0), LPARAM(0)), LRESULT(-1));
            assert_eq!(
                SendMessageW(hwnd, WM_MOUSEACTIVATE, WPARAM(0), LPARAM(0)),
                LRESULT(MA_NOACTIVATE as isize)
            );

            let mut affinity = 0u32;
            GetWindowDisplayAffinity(hwnd, &mut affinity).unwrap();
            assert_eq!(affinity, WDA_EXCLUDEFROMCAPTURE);

            set_overlay_alpha(hwnd, 255).unwrap();
            SetWindowPos(
                hwnd,
                HWND_TOPMOST,
                120,
                120,
                220,
                160,
                SWP_NOACTIVATE | SWP_SHOWWINDOW,
            )
            .unwrap();
            pump_test_messages();
            assert!(IsWindowVisible(hwnd).as_bool());
            assert_eq!(WindowFromPoint(POINT { x: 230, y: 200 }), target);
            assert_ne!(GetForegroundWindow(), hwnd);

            SetWindowPos(
                hwnd,
                HWND_TOPMOST,
                0,
                0,
                0,
                0,
                SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE,
            )
            .unwrap();
            pump_test_messages();
            assert_eq!(WindowFromPoint(POINT { x: 230, y: 200 }), target);
            assert_ne!(GetForegroundWindow(), hwnd);

            let _ = DestroyWindow(hwnd);
            let _ = DestroyWindow(target);
        }
    }

    #[test]
    fn swapchain_overlay_window_styles_messages_and_click_through() {
        use windows::Win32::Foundation::POINT;
        unsafe {
            let _ = SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
            let hdesk = OpenInputDesktop(0, 0, 0x01ff);
            if hdesk != 0 {
                let _ = SetThreadDesktop(hdesk);
            }
            let target = create_test_underlying_window(420, 120, 220, 160);
            let hwnd = create_overlay_window(420, 120, 220, 160, true).unwrap();

            let ex_style = GetWindowLongW(hwnd, GWL_EXSTYLE) as u32;
            let required = WS_EX_TOPMOST.0
                | WS_EX_TOOLWINDOW.0
                | WS_EX_TRANSPARENT.0
                | WS_EX_LAYERED.0
                | WS_EX_NOACTIVATE.0
                | WS_EX_NOREDIRECTIONBITMAP.0;
            assert_eq!(
                ex_style & required,
                required,
                "swapchain overlay missing required extended styles: got 0x{:08x}, expected bits 0x{:08x}",
                ex_style,
                required
            );

            assert_eq!(SendMessageW(hwnd, WM_NCHITTEST, WPARAM(0), LPARAM(0)), LRESULT(-1));
            assert_eq!(
                SendMessageW(hwnd, WM_MOUSEACTIVATE, WPARAM(0), LPARAM(0)),
                LRESULT(MA_NOACTIVATE as isize)
            );

            let mut affinity = 0u32;
            GetWindowDisplayAffinity(hwnd, &mut affinity).unwrap();
            assert_eq!(affinity, WDA_EXCLUDEFROMCAPTURE);

            SetWindowPos(
                hwnd,
                HWND_TOPMOST,
                420,
                120,
                220,
                160,
                SWP_NOACTIVATE | SWP_SHOWWINDOW,
            )
            .unwrap();
            pump_test_messages();
            assert!(IsWindowVisible(hwnd).as_bool());
            assert_eq!(WindowFromPoint(POINT { x: 530, y: 200 }), target);
            assert_ne!(GetForegroundWindow(), hwnd);

            let _ = DestroyWindow(hwnd);
            let _ = DestroyWindow(target);
        }
    }

    #[test]
    fn present_mode_setter_validates_bounds() {
        let prev = dcomp_filter_get_present_mode();
        assert!(dcomp_filter_set_present_mode(PRESENT_MODE_GDI));
        assert_eq!(dcomp_filter_get_present_mode(), PRESENT_MODE_GDI);
        assert!(dcomp_filter_set_present_mode(PRESENT_MODE_SWAPCHAIN));
        assert_eq!(dcomp_filter_get_present_mode(), PRESENT_MODE_SWAPCHAIN);
        assert!(!dcomp_filter_set_present_mode(-1));
        assert!(!dcomp_filter_set_present_mode(2));
        assert_eq!(dcomp_filter_get_present_mode(), PRESENT_MODE_SWAPCHAIN);
        assert!(dcomp_filter_set_present_mode(prev));
    }

    #[test]
    fn gdi_alpha_one_reveal_blit_succeeds_and_stays_click_through() {
        use windows::Win32::Foundation::POINT;
        unsafe {
            let _ = SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
            let hdesk = OpenInputDesktop(0, 0, 0x01ff);
            if hdesk != 0 {
                let _ = SetThreadDesktop(hdesk);
            }
            let target = create_test_underlying_window(720, 120, 160, 120);
            let hwnd = create_screen_overlay_window(720, 120, 160, 120).unwrap();

            set_overlay_alpha(hwnd, 1).unwrap();
            SetWindowPos(
                hwnd,
                HWND_TOPMOST,
                720,
                120,
                160,
                120,
                SWP_NOACTIVATE | SWP_SHOWWINDOW,
            )
            .unwrap();
            ensure_capture_exclusion(hwnd).unwrap();

            let pixels = vec![0xFF808080u32; 160 * 120];
            let bmi = BITMAPINFO {
                bmiHeader: BITMAPINFOHEADER {
                    biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                    biWidth: 160,
                    biHeight: -120,
                    biPlanes: 1,
                    biBitCount: 32,
                    biCompression: BI_RGB.0,
                    ..Default::default()
                },
                ..Default::default()
            };
            let hdc = GetDC(hwnd);
            let res = SetDIBitsToDevice(
                hdc,
                0,
                0,
                160,
                120,
                0,
                0,
                0,
                120,
                pixels.as_ptr().cast(),
                &bmi,
                DIB_RGB_COLORS,
            );
            let _ = ReleaseDC(hwnd, hdc);
            assert!(res > 0, "SetDIBitsToDevice failed with alpha=1 reveal: res={}", res);

            let _ = GdiFlush();
            set_overlay_alpha(hwnd, 255).unwrap();
            pump_test_messages();

            assert!(IsWindowVisible(hwnd).as_bool());
            assert_eq!(WindowFromPoint(POINT { x: 800, y: 180 }), target);
            assert_ne!(GetForegroundWindow(), hwnd);

            let _ = DestroyWindow(hwnd);
            let _ = DestroyWindow(target);
        }
    }

    #[test]
    fn topology_rebuild_limiter_backs_off_caps_and_resets_after_stability() {
        let mut limiter = TopologyRebuildLimiter::new();
        assert_eq!(limiter.try_begin_rebuild(false), Some(Duration::from_millis(50)));
        assert_eq!(limiter.try_begin_rebuild(false), Some(Duration::from_millis(150)));
        assert_eq!(limiter.try_begin_rebuild(false), Some(Duration::from_millis(300)));
        assert_eq!(limiter.try_begin_rebuild(false), Some(Duration::from_millis(300)));
        assert_eq!(limiter.try_begin_rebuild(false), Some(Duration::from_millis(300)));
        // 6th consecutive rebuild without stable frames hits circuit breaker
        assert_eq!(limiter.try_begin_rebuild(false), None);

        // User present-mode toggle resets the limiter immediately with zero backoff
        assert_eq!(limiter.try_begin_rebuild(true), Some(Duration::ZERO));
        assert_eq!(limiter.try_begin_rebuild(false), Some(Duration::from_millis(50)));

        // Sustained healthy frames reset consecutive rebuild streak
        let t0 = Instant::now();
        limiter.note_healthy_present(t0);
        limiter.note_healthy_present(t0 + Duration::from_secs(TOPOLOGY_STABLE_RESET_SECS));
        assert_eq!(limiter.try_begin_rebuild(false), Some(Duration::from_millis(50)));
    }

    #[test]
    fn pack_bgra_subrect_strips_row_padding_and_crops_exact_pixels() {
        // 4x3 image with pitch = 24 bytes (6 pixels stride = 4 real + 2 padding)
        let pitch = 24usize;
        let mut src = vec![0u8; pitch * 3];
        for y in 0..3usize {
            for x in 0..4usize {
                let off = y * pitch + x * 4;
                src[off] = (x + 1) as u8;
                src[off + 1] = (y + 10) as u8;
                src[off + 2] = 0xAA;
                src[off + 3] = 0xFF;
            }
        }
        let area = RECT { left: 1, top: 1, right: 3, bottom: 3 };
        let mut dst = Vec::new();
        let (cw, ch, stride) = pack_bgra_subrect(src.as_ptr(), pitch, area, &mut dst);
        assert_eq!((cw, ch, stride), (2, 2, 8));
        assert_eq!(
            dst,
            vec![
                2, 11, 0xAA, 0xFF, 3, 11, 0xAA, 0xFF,
                2, 12, 0xAA, 0xFF, 3, 12, 0xAA, 0xFF,
            ]
        );
    }

    #[test]
    fn bounded_session_join_does_not_deadlock_on_stalled_worker() {
        let running = Arc::new(AtomicBool::new(true));
        let active = Arc::new(AtomicBool::new(true));
        let mode = Arc::new(AtomicI32::new(0));
        let target_screen = Arc::new(AtomicI32::new(-1));
        let cv = Arc::new(Condvar::new());
        let lock = Arc::new(Mutex::new(()));
        let shared_notify = Arc::new((Mutex::new(()), Condvar::new()));
        let (exit_guard, exited) = ExitSignal::new_pair();
        let active_hwnds = Arc::new(Mutex::new(Vec::<isize>::new()));

        let release_stall = Arc::new((Mutex::new(false), Condvar::new()));
        let release_clone = Arc::clone(&release_stall);
        let handle = thread::spawn(move || {
            let _guard = exit_guard;
            let (m, c) = &*release_clone;
            let mut go = m.lock().unwrap();
            while !*go {
                go = c.wait(go).unwrap();
            }
        });

        let session = ActiveSession {
            running,
            active,
            mode,
            target_screen,
            cv,
            lock,
            shared_notify,
            exited,
            active_hwnds,
            render_handle: Some(handle),
        };

        let t0 = Instant::now();
        let clean = join_session_bounded(session, Duration::from_millis(80));
        let elapsed = t0.elapsed();
        assert!(!clean, "expected bounded join to time out on stalled worker");
        assert!(elapsed < Duration::from_millis(500), "bounded join blocked too long: {:?}", elapsed);
        assert_eq!(LAST_ERROR_CODE.load(Ordering::SeqCst), ERR_TIMEOUT);

        // Release stalled worker so reaper clears TEARDOWN_TIMED_OUT cleanly.
        {
            let (m, c) = &*release_stall;
            *m.lock().unwrap() = true;
            c.notify_all();
        }
        let wait_deadline = Instant::now() + Duration::from_millis(500);
        while TEARDOWN_TIMED_OUT.load(Ordering::SeqCst) && Instant::now() < wait_deadline {
            thread::sleep(Duration::from_millis(10));
        }
        assert!(!TEARDOWN_TIMED_OUT.load(Ordering::SeqCst));
        LAST_ERROR_CODE.store(ERR_NONE, Ordering::SeqCst);
        IS_HEALTHY.store(true, Ordering::SeqCst);
    }
}
