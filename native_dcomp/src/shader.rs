// Precompiled DXBC shaders (built offline by build.rs via fxc.exe).
// Runtime has zero dependency on d3dcompiler_47.dll.

pub(crate) const MODE_OKLCH: usize = 0;
pub(crate) const MODE_LUMA: usize = 1;
pub(crate) const MODE_POSTERIZE_3: usize = 2;
pub(crate) const MODE_POSTERIZE_5: usize = 3;
pub(crate) const MODE_POSTERIZE_7: usize = 4;
#[allow(dead_code)]
pub(crate) const MODE_CHROMA_HEATMAP: usize = 5;
#[allow(dead_code)]
pub(crate) const MODE_CVD_PROTAN: usize = 6;
#[allow(dead_code)]
pub(crate) const MODE_CVD_DEUTAN: usize = 7;
#[allow(dead_code)]
pub(crate) const MODE_CVD_TRITAN: usize = 8;
pub(crate) const MODE_MIRROR_H: usize = 9;
pub(crate) const MODE_COUNT: usize = 10;

pub(crate) const VS_DXBC: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/filter_vs.cso"));
pub(crate) const PICKER_CS_DXBC: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/picker_cs.cso"));

pub(crate) const PS_DXBC: [&[u8]; MODE_COUNT] = [
    include_bytes!(concat!(env!("OUT_DIR"), "/filter_ps_oklch.cso")),
    include_bytes!(concat!(env!("OUT_DIR"), "/filter_ps_luma.cso")),
    include_bytes!(concat!(env!("OUT_DIR"), "/filter_ps_posterize3.cso")),
    include_bytes!(concat!(env!("OUT_DIR"), "/filter_ps_posterize5.cso")),
    include_bytes!(concat!(env!("OUT_DIR"), "/filter_ps_posterize7.cso")),
    include_bytes!(concat!(env!("OUT_DIR"), "/filter_ps_chroma_heatmap.cso")),
    include_bytes!(concat!(env!("OUT_DIR"), "/filter_ps_cvd_protan.cso")),
    include_bytes!(concat!(env!("OUT_DIR"), "/filter_ps_cvd_deutan.cso")),
    include_bytes!(concat!(env!("OUT_DIR"), "/filter_ps_cvd_tritan.cso")),
    include_bytes!(concat!(env!("OUT_DIR"), "/filter_ps_mirror_h.cso")),
];

pub(crate) fn normalize_mode(mode: i32) -> usize {
    if mode >= 0 && (mode as usize) < MODE_COUNT {
        mode as usize
    } else {
        MODE_OKLCH
    }
}

pub(crate) fn is_grayscale_mode(mode: i32) -> bool {
    matches!(
        normalize_mode(mode),
        MODE_OKLCH | MODE_LUMA | MODE_POSTERIZE_3 | MODE_POSTERIZE_5 | MODE_POSTERIZE_7
    )
}
