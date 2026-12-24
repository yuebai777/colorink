// Pure coordinate transforms, region clipping, and dirty-rect coalescing.

use windows::Win32::Foundation::RECT;
use windows::Win32::Graphics::Direct3D11::{
    ID3D11Buffer, ID3D11Device, D3D11_BIND_VERTEX_BUFFER, D3D11_BUFFER_DESC,
    D3D11_SUBRESOURCE_DATA, D3D11_USAGE_IMMUTABLE,
};
use windows::Win32::Graphics::Dxgi::Common::{
    DXGI_MODE_ROTATION, DXGI_MODE_ROTATION_ROTATE180, DXGI_MODE_ROTATION_ROTATE270,
    DXGI_MODE_ROTATION_ROTATE90,
};
use windows::Win32::Graphics::Dxgi::DXGI_OUTPUT_DESC;

pub(crate) const MAX_REGIONS: usize = 64;
pub(crate) const MAX_DIRTY_RECTS: usize = 16;

#[repr(C)]
pub(crate) struct Vertex {
    pub x: f32,
    pub y: f32,
    pub u: f32,
    pub v: f32,
}

// Desktop Duplication returns an unrotated surface, even when DesktopCoordinates
// and ModeDesc describe a portrait desktop. Keep all clipping in desktop pixels.
#[derive(Clone, Copy)]
pub(crate) struct OutputTransform {
    pub width: i32,
    pub height: i32,
    pub rotation: DXGI_MODE_ROTATION,
}

impl OutputTransform {
    pub(crate) fn new(desc: &DXGI_OUTPUT_DESC) -> Self {
        let r = desc.DesktopCoordinates;
        Self {
            width: r.right - r.left,
            height: r.bottom - r.top,
            rotation: desc.Rotation,
        }
    }

    pub(crate) fn surface_size(self) -> (u32, u32) {
        match self.rotation {
            DXGI_MODE_ROTATION_ROTATE90 | DXGI_MODE_ROTATION_ROTATE270 => {
                (self.height as u32, self.width as u32)
            }
            _ => (self.width as u32, self.height as u32),
        }
    }

    // Transform pixel edges (exclusive right/bottom), not integer pixel indices.
    // Interpolation at the pixel center then gives the correct texel for Load.
    pub(crate) fn surface_edge(self, x: i32, y: i32) -> (i32, i32) {
        match self.rotation {
            DXGI_MODE_ROTATION_ROTATE90 => (y, self.width - x),
            DXGI_MODE_ROTATION_ROTATE180 => (self.width - x, self.height - y),
            DXGI_MODE_ROTATION_ROTATE270 => (self.height - y, x),
            _ => (x, y),
        }
    }

    pub(crate) fn surface_rect(self, r: RECT) -> RECT {
        let (x1, y1) = self.surface_edge(r.left, r.top);
        let (x2, y2) = self.surface_edge(r.right, r.bottom);
        RECT {
            left: x1.min(x2),
            top: y1.min(y2),
            right: x1.max(x2),
            bottom: y1.max(y2),
        }
    }

    pub(crate) fn desktop_rect(self, r: RECT) -> RECT {
        let (w, h) = self.surface_size();
        let inverse = match self.rotation {
            DXGI_MODE_ROTATION_ROTATE90 => DXGI_MODE_ROTATION_ROTATE270,
            DXGI_MODE_ROTATION_ROTATE270 => DXGI_MODE_ROTATION_ROTATE90,
            other => other,
        };
        Self {
            width: w as i32,
            height: h as i32,
            rotation: inverse,
        }
        .surface_rect(r)
    }

    pub(crate) fn create_quad(self, device: &ID3D11Device) -> windows::core::Result<ID3D11Buffer> {
        let vertex = |x, y, px, py| {
            let (u, v) = self.surface_edge(px, py);
            Vertex {
                x,
                y,
                u: u as f32,
                v: v as f32,
            }
        };
        let vertices = [
            vertex(-1.0, 1.0, 0, 0),
            vertex(1.0, 1.0, self.width, 0),
            vertex(-1.0, -1.0, 0, self.height),
            vertex(1.0, -1.0, self.width, self.height),
        ];
        let desc = D3D11_BUFFER_DESC {
            ByteWidth: std::mem::size_of_val(&vertices) as u32,
            Usage: D3D11_USAGE_IMMUTABLE,
            BindFlags: D3D11_BIND_VERTEX_BUFFER.0 as u32,
            ..Default::default()
        };
        let init_data = D3D11_SUBRESOURCE_DATA {
            pSysMem: vertices.as_ptr().cast(),
            ..Default::default()
        };
        let mut vbo = None;
        unsafe {
            device.CreateBuffer(&desc, Some(&init_data), Some(&mut vbo))?;
        }
        vbo.ok_or_else(|| windows::Win32::Foundation::E_FAIL.into())
    }
}

#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct RegionRect {
    pub x: i32,
    pub y: i32,
    pub w: i32,
    pub h: i32,
}

#[derive(Clone, Debug, Default)]
pub(crate) struct PendingDirty {
    pub region_gen: u64,
    pub full_dirty: bool,
    pub rects: Vec<RECT>,
}

impl PendingDirty {
    pub(crate) fn begin_capture(&mut self, region_gen: u64) {
        if self.region_gen != region_gen {
            self.full_dirty = false;
            self.rects.clear();
            self.region_gen = region_gen;
        }
    }

    pub(crate) fn push_full(&mut self) {
        self.full_dirty = true;
        self.rects.clear();
    }

    pub(crate) fn push_rect(&mut self, r: RECT) {
        if !self.full_dirty {
            append_unique_rect(&mut self.rects, r);
        }
    }

    pub(crate) fn take(&mut self) -> (bool, Vec<RECT>) {
        let full = self.full_dirty;
        self.full_dirty = false;
        let rects = std::mem::take(&mut self.rects);
        (full, rects)
    }
}

pub(crate) fn intersect_rect(a: &RECT, b: &RECT) -> Option<RECT> {
    let left = a.left.max(b.left);
    let top = a.top.max(b.top);
    let right = a.right.min(b.right);
    let bottom = a.bottom.min(b.bottom);
    if right > left && bottom > top {
        Some(RECT {
            left,
            top,
            right,
            bottom,
        })
    } else {
        None
    }
}

pub(crate) fn append_unique_rect(dst: &mut Vec<RECT>, candidate: RECT) {
    if candidate.right <= candidate.left || candidate.bottom <= candidate.top {
        return;
    }
    // Several captured frames can be pending before one draw. In particular,
    // avoid shading and reading back the same full 4K surface multiple times.
    if dst
        .iter()
        .any(|r| intersect_rect(r, &candidate) == Some(candidate))
    {
        return;
    }
    dst.retain(|r| intersect_rect(r, &candidate) != Some(*r));
    if dst.len() < MAX_DIRTY_RECTS {
        dst.push(candidate);
    } else {
        let last = dst.last_mut().unwrap();
        last.left = last.left.min(candidate.left);
        last.top = last.top.min(candidate.top);
        last.right = last.right.max(candidate.right);
        last.bottom = last.bottom.max(candidate.bottom);
    }
}

// A layered-window blit can itself mark the entire overlay dirty in DXGI,
// even with the window excluded from capture. Break that feedback loop by
// updating only the band of rows whose output pixels actually changed.
// Both shaders produce opaque gray BGRA, so one byte per pixel is exact.
pub(crate) fn changed_gray_band<'a>(
    last_gray: &mut [u8],
    width: usize,
    area: RECT,
    mut read_row: impl FnMut(usize) -> &'a [u8],
) -> Option<RECT> {
    let mut top = area.bottom;
    let mut bottom = area.top;
    for y in area.top..area.bottom {
        let offset = y as usize * width;
        let old = &mut last_gray[offset + area.left as usize..offset + area.right as usize];
        let mut changed = 0u8;
        for (gray, pixel) in old.iter_mut().zip(read_row(y as usize).chunks_exact(4)) {
            changed |= *gray ^ pixel[0];
            *gray = pixel[0];
        }
        if changed != 0 {
            top = top.min(y);
            bottom = y + 1;
        }
    }
    (bottom > top).then_some(RECT {
        top,
        bottom,
        ..area
    })
}

pub(crate) fn rotation_code(rotation: DXGI_MODE_ROTATION) -> u32 {
    match rotation {
        DXGI_MODE_ROTATION_ROTATE90 => 1,
        DXGI_MODE_ROTATION_ROTATE180 => 2,
        DXGI_MODE_ROTATION_ROTATE270 => 3,
        _ => 0,
    }
}

pub(crate) fn mirror_rect_in_bounds(r: RECT, bounds_left: i32, bounds_right: i32) -> RECT {
    let sum_lr = bounds_left + bounds_right;
    RECT {
        left: sum_lr - r.right,
        top: r.top,
        right: sum_lr - r.left,
        bottom: r.bottom,
    }
}

#[cfg(test)]
pub(crate) fn mirror_desktop_pixel_to_surface(
    transform: OutputTransform,
    px: i32,
    py: i32,
    bounds_left: i32,
    bounds_right: i32,
) -> (i32, i32) {
    let mx = (bounds_left + bounds_right) as f32 - (px as f32 + 0.5);
    let my = py as f32 + 0.5;
    let (su, sv) = match rotation_code(transform.rotation) {
        1 => (my, transform.width as f32 - mx),
        2 => (transform.width as f32 - mx, transform.height as f32 - my),
        3 => (transform.height as f32 - my, mx),
        _ => (mx, my),
    };
    let (surf_w, surf_h) = transform.surface_size();
    let cx = (su.floor() as i32).clamp(0, surf_w as i32 - 1);
    let cy = (sv.floor() as i32).clamp(0, surf_h as i32 - 1);
    (cx, cy)
}

pub(crate) fn changed_bgra_band<'a>(
    last_bgra: &mut [u32],
    width: usize,
    area: RECT,
    mut read_row: impl FnMut(usize) -> &'a [u8],
) -> Option<RECT> {
    let mut top = area.bottom;
    let mut bottom = area.top;
    for y in area.top..area.bottom {
        let offset = y as usize * width;
        let old = &mut last_bgra[offset + area.left as usize..offset + area.right as usize];
        let mut changed = 0u32;
        for (prev, pixel) in old.iter_mut().zip(read_row(y as usize).chunks_exact(4)) {
            let cur = u32::from_ne_bytes([pixel[0], pixel[1], pixel[2], pixel[3]]);
            changed |= *prev ^ cur;
            *prev = cur;
        }
        if changed != 0 {
            top = top.min(y);
            bottom = y + 1;
        }
    }
    (bottom > top).then_some(RECT {
        top,
        bottom,
        ..area
    })
}

pub(crate) fn compute_screen_target_rects(
    screen_rect: &RECT,
    output_idx: usize,
    req_target: i32,
    reg_en: bool,
    regions: &[RegionRect],
    out: &mut Vec<(i32, i32, i32, i32, i32, i32)>,
) {
    out.clear();
    if reg_en {
        for r in regions {
            if r.w <= 0 || r.h <= 0 {
                continue;
            }
            let ix1 = r.x.max(screen_rect.left);
            let iy1 = r.y.max(screen_rect.top);
            let ix2 = (r.x + r.w).min(screen_rect.right);
            let iy2 = (r.y + r.h).min(screen_rect.bottom);
            if ix2 > ix1 && iy2 > iy1 {
                let win_w = ix2 - ix1;
                let win_h = iy2 - iy1;
                let local_left = ix1 - screen_rect.left;
                let local_top = iy1 - screen_rect.top;
                out.push((ix1, iy1, win_w, win_h, local_left, local_top));
            }
        }
    } else {
        if req_target >= 0 && req_target as usize != output_idx {
            return;
        }
        let x = screen_rect.left;
        let y = screen_rect.top;
        let win_w = (screen_rect.right - screen_rect.left).max(1);
        let raw_h = (screen_rect.bottom - screen_rect.top).max(1);
        // 伪全屏：每个显示器底部保留 2~4 物理像素不覆盖滤镜，避免触发 Windows DWM 全屏独占/DirectFlip 引起的卡顿
        let margin_h = if raw_h > 8 {
            (raw_h / 500).clamp(2, 4)
        } else {
            0
        };
        let win_h = raw_h - margin_h;
        out.push((x, y, win_w, win_h, 0, 0));
    }
}
