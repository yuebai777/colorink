//! Dedicated offscreen D3D11 compute device. No HWND or desktop capture.
use crate::shader::PICKER_CS_DXBC;
use windows::core::{Error, Result};
use windows::Win32::Graphics::Direct3D::*;
use windows::Win32::Graphics::Direct3D11::*;
use windows::Win32::Graphics::Dxgi::Common::*;

const HEADER_FLOATS: usize = 12; // 48B b0 constant buffer: 4 uint + 2 float4
const PROFILE_FLOATS: usize = 2048; // 8192B b1 constant buffer: float4 profile[512]
const PARAMS: usize = 8 + PROFILE_FLOATS;
const MAX_SIDE: u32 = 4096;

fn lab_inverse(t: f64) -> f64 {
    if t > 0.206893 {
        t * t * t
    } else {
        (t - 16.0 / 116.0) / 7.787
    }
}

/// CPU path shared by both backends. Use the same 16 bisections as
/// max_chroma_array without allocating intermediate arrays per iteration.
/// The D50-white-to-linear-sRGB matrix comes from ui/color_conversions.py.
///
/// # Safety
/// matrix must point to nine doubles, and levels to count writable doubles.
#[no_mangle]
pub unsafe extern "C" fn picker_lab_limits(
    matrix: *const f64,
    levels: *mut f64,
    count: usize,
    a: f64,
    b: f64,
) -> bool {
    if matrix.is_null() || levels.is_null() || count > 65536 {
        return false;
    }
    let m = &*matrix.cast::<[[f64; 3]; 3]>();
    for level in std::slice::from_raw_parts_mut(levels, count) {
        let fy = (*level + 16.0) / 116.0;
        let y = lab_inverse(fy);
        let (mut lo, mut hi) = (0.0, 150.0);
        for _ in 0..16 {
            let c = (lo + hi) * 0.5;
            let x = lab_inverse(fy + c * a / 500.0);
            let z = lab_inverse(fy - c * b / 200.0);
            if m.iter()
                .all(|row| (0.0..=1.0).contains(&(row[0] * x + row[1] * y + row[2] * z)))
            {
                lo = c;
            } else {
                hi = c;
            }
        }
        *level = lo;
    }
    true
}

/// # Safety
/// matrix points to one Lab matrix or two OKLab matrices (9 doubles each).
/// a and b each contain count doubles. dst is a distinct writable array.
#[no_mangle]
pub unsafe extern "C" fn picker_disc_limits(
    matrix: *const f64,
    ok: bool,
    lightness: f64,
    a: *const f64,
    b: *const f64,
    dst: *mut f64,
    count: usize,
) -> bool {
    if matrix.is_null() || a.is_null() || b.is_null() || dst.is_null() || count > 65536 {
        return false;
    }
    let first = &*matrix.cast::<[[f64; 3]; 3]>();
    let rgb = if ok {
        &*matrix.add(9).cast::<[[f64; 3]; 3]>()
    } else {
        first
    };
    let fy = (lightness + 16.0) / 116.0;
    let y = lab_inverse(fy);
    for i in 0..count {
        let (u, v) = (*a.add(i), *b.add(i));
        let (mut lo, mut hi) = (0.0, if ok { 0.6 } else { 150.0 });
        for _ in 0..16 {
            let c = (lo + hi) * 0.5;
            let (a, b) = (c * u, c * v);
            let [x, y, z] = if ok {
                first.map(|row| {
                    let t = lightness + row[1] * a + row[2] * b;
                    t * t * t
                })
            } else {
                [lab_inverse(fy + a / 500.0), y, lab_inverse(fy - b / 200.0)]
            };
            if rgb
                .iter()
                .all(|m| (0.0..=1.0).contains(&(m[0] * x + m[1] * y + m[2] * z)))
            {
                lo = c;
            } else {
                hi = c;
            }
        }
        *dst.add(i) = lo;
    }
    true
}

struct Target {
    width: u32,
    height: u32,
    output: ID3D11Texture2D,
    view: ID3D11UnorderedAccessView,
    readback: ID3D11Texture2D,
    lower: Option<ID3D11Texture2D>,
}

impl Target {
    unsafe fn new(device: &ID3D11Device, width: u32, height: u32) -> Result<Self> {
        let mut desc = D3D11_TEXTURE2D_DESC {
            Width: width,
            Height: height,
            MipLevels: 1,
            ArraySize: 1,
            Format: DXGI_FORMAT_R8G8B8A8_UNORM,
            SampleDesc: DXGI_SAMPLE_DESC {
                Count: 1,
                Quality: 0,
            },
            Usage: D3D11_USAGE_DEFAULT,
            BindFlags: D3D11_BIND_UNORDERED_ACCESS.0 as u32,
            ..Default::default()
        };
        let mut output = None;
        device.CreateTexture2D(&desc, None, Some(&mut output))?;
        let output = output.ok_or_else(Error::empty)?;
        let mut view = None;
        device.CreateUnorderedAccessView(&output, None, Some(&mut view))?;
        desc.Usage = D3D11_USAGE_STAGING;
        desc.BindFlags = 0;
        desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ.0 as u32;
        // Large fields use two half-height slots. Queue both GPU transfers
        // before mapping the first so the second can overlap the CPU copy.
        // Both slots always belong to this frame, even across a mode change.
        let mut lower = None;
        if width * height >= 512 * 1024 {
            desc.Height = height / 2;
            device.CreateTexture2D(&desc, None, Some(&mut lower))?;
        }
        let mut readback = None;
        device.CreateTexture2D(&desc, None, Some(&mut readback))?;
        Ok(Self {
            width,
            height,
            output,
            view: view.ok_or_else(Error::empty)?,
            readback: readback.ok_or_else(Error::empty)?,
            lower,
        })
    }
}

pub struct Picker {
    device: ID3D11Device,
    context: ID3D11DeviceContext,
    params: ID3D11Buffer,
    profile: ID3D11Buffer,
    last_profile_bits: Vec<u32>,
    target: Option<Target>,
}

impl Picker {
    unsafe fn new() -> Result<Self> {
        let (mut device, mut context) = (None, None);
        D3D11CreateDevice(
            None,
            D3D_DRIVER_TYPE_HARDWARE,
            None,
            D3D11_CREATE_DEVICE_FLAG(0),
            Some(&[D3D_FEATURE_LEVEL_11_0]),
            D3D11_SDK_VERSION,
            Some(&mut device),
            None,
            Some(&mut context),
        )?;
        let device = device.ok_or_else(Error::empty)?;
        let context = context.ok_or_else(Error::empty)?;
        let mut shader = None;
        device.CreateComputeShader(PICKER_CS_DXBC, None, Some(&mut shader))?;
        context.CSSetShader(&shader.ok_or_else(Error::empty)?, None);
        let mut params = None;
        device.CreateBuffer(
            &D3D11_BUFFER_DESC {
                ByteWidth: (HEADER_FLOATS * 4) as u32,
                BindFlags: D3D11_BIND_CONSTANT_BUFFER.0 as u32,
                Usage: D3D11_USAGE_DEFAULT,
                ..Default::default()
            },
            None,
            Some(&mut params),
        )?;
        let mut profile = None;
        device.CreateBuffer(
            &D3D11_BUFFER_DESC {
                ByteWidth: (PROFILE_FLOATS * 4) as u32,
                BindFlags: D3D11_BIND_CONSTANT_BUFFER.0 as u32,
                Usage: D3D11_USAGE_DEFAULT,
                ..Default::default()
            },
            None,
            Some(&mut profile),
        )?;
        let params = params.ok_or_else(Error::empty)?;
        let profile = profile.ok_or_else(Error::empty)?;
        context.CSSetConstantBuffers(0, Some(&[Some(params.clone()), Some(profile.clone())]));
        Ok(Self {
            device,
            context,
            params,
            profile,
            last_profile_bits: Vec::new(),
            target: None,
        })
    }

    unsafe fn draw(
        &mut self,
        width: u32,
        height: u32,
        mode: u32,
        params: &[f32],
        dst: *mut u8,
    ) -> Result<()> {
        // Grow in 64px blocks to avoid allocating a staging texture on every
        // pixel of resize, and shrink when dimensions drop substantially so
        // one-off large renders do not hold oversized GPU/staging memory forever.
        let req_w = width.next_multiple_of(64);
        let req_h = height.next_multiple_of(64);
        let need_alloc = match &self.target {
            None => true,
            Some(t) => {
                let too_small = req_w > t.width || req_h > t.height;
                let cur_area = u64::from(t.width) * u64::from(t.height);
                let req_area = u64::from(req_w) * u64::from(req_h);
                let oversized = (t.width > 256 && req_w * 2 <= t.width)
                    || (t.height > 256 && req_h * 2 <= t.height)
                    || (cur_area > 256 * 256 && req_area * 4 <= cur_area);
                too_small || oversized
            }
        };
        if need_alloc {
            let (new_w, new_h) = match &self.target {
                Some(t) if req_w <= t.width && req_h <= t.height => (req_w, req_h),
                Some(t) => {
                    let w = if t.width > 256 && req_w * 2 <= t.width {
                        req_w
                    } else {
                        req_w.max(t.width)
                    };
                    let h = if t.height > 256 && req_h * 2 <= t.height {
                        req_h
                    } else {
                        req_h.max(t.height)
                    };
                    (w, h)
                }
                None => (req_w, req_h),
            };
            // Drop old textures first so VRAM is released before allocating new ones.
            self.target = None;
            self.target = Some(Target::new(&self.device, new_w, new_h)?);
        }
        let target = self.target.as_ref().ok_or_else(Error::empty)?;
        let ctx = &self.context;
        let mut header = [0.0f32; HEADER_FLOATS];
        header[0..3].copy_from_slice(&[mode, width, height].map(f32::from_bits));
        header[4..12].copy_from_slice(&params[..8]);
        ctx.UpdateSubresource(&self.params, 0, None, header.as_ptr().cast(), 0, 0);
        if mode >= 8 {
            let prof = &params[8..8 + PROFILE_FLOATS];
            let changed = self.last_profile_bits.len() != PROFILE_FLOATS
                || self
                    .last_profile_bits
                    .iter()
                    .zip(prof.iter())
                    .any(|(&prev, &cur)| prev != cur.to_bits());
            if changed {
                ctx.UpdateSubresource(&self.profile, 0, None, prof.as_ptr().cast(), 0, 0);
                self.last_profile_bits.clear();
                self.last_profile_bits.extend(prof.iter().map(|v| v.to_bits()));
            }
        }
        ctx.CSSetUnorderedAccessViews(0, 1, Some(&Some(target.view.clone())), None);
        ctx.Dispatch(width.div_ceil(8), height.div_ceil(8), 1);
        ctx.CSSetUnorderedAccessViews(0, 1, Some(&None), None);
        let rows = if target.lower.is_some() {
            height.min(target.height / 2)
        } else {
            height
        };
        let copy = |slot: &ID3D11Texture2D, top, bottom| {
            let area = D3D11_BOX {
                top,
                right: width,
                bottom,
                back: 1,
                ..Default::default()
            };
            ctx.CopySubresourceRegion(slot, 0, 0, 0, 0, &target.output, 0, Some(&area));
        };
        copy(&target.readback, 0, rows);
        if let Some(lower) = &target.lower {
            if rows < height {
                copy(lower, rows, height);
            }
        }
        let row = width as usize * 4;
        let read = |slot: &ID3D11Texture2D, top: u32, bottom: u32| -> Result<()> {
            let mut mapped = D3D11_MAPPED_SUBRESOURCE::default();
            ctx.Map(slot, 0, D3D11_MAP_READ, 0, Some(&mut mapped))?;
            if mapped.pData.is_null() {
                ctx.Unmap(slot, 0);
                return Err(Error::empty());
            }
            let src = mapped.pData.cast::<u8>();
            let pitch = mapped.RowPitch as usize;
            if pitch < row {
                ctx.Unmap(slot, 0);
                return Err(Error::empty());
            }
            let dest = dst.add(top as usize * row);
            let count = (bottom - top) as usize;
            if pitch == row {
                std::ptr::copy_nonoverlapping(src, dest, row * count);
            } else {
                for y in 0..count {
                    std::ptr::copy_nonoverlapping(src.add(y * pitch), dest.add(y * row), row);
                }
            }
            ctx.Unmap(slot, 0);
            Ok(())
        };
        read(&target.readback, 0, rows)?;
        if let Some(lower) = &target.lower {
            if rows < height {
                read(lower, rows, height)?;
            }
        }
        self.device.GetDeviceRemovedReason()
    }
}

#[no_mangle]
pub extern "C" fn picker_create() -> *mut Picker {
    unsafe { Picker::new() }
        .map(|p| Box::into_raw(Box::new(p)))
        .unwrap_or(std::ptr::null_mut())
}

/// # Safety
/// The caller owns a live, exclusively accessed picker handle, count floats
/// of input, and a writable output buffer of at least len bytes.
#[no_mangle]
pub unsafe extern "C" fn picker_render(
    handle: *mut Picker,
    width: u32,
    height: u32,
    mode: u32,
    params: *const f32,
    count: usize,
    dst: *mut u8,
    len: usize,
) -> bool {
    if handle.is_null()
        || params.is_null()
        || dst.is_null()
        || mode > 9
        || count != (if mode >= 8 { PARAMS } else { 8 })
        || !(1..=MAX_SIDE).contains(&width)
        || !(1..=MAX_SIDE).contains(&height)
        || len < (width * height * 4) as usize
    {
        return false;
    }
    (*handle)
        .draw(
            width,
            height,
            mode,
            std::slice::from_raw_parts(params, count),
            dst,
        )
        .is_ok()
}

/// # Safety
/// Pass the handle from picker_create once after all draws have completed.
#[no_mangle]
pub unsafe extern "C" fn picker_destroy(handle: *mut Picker) {
    if !handle.is_null() {
        drop(Box::from_raw(handle));
    }
}
