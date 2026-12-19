// HLSL shaders and runtime D3DCompile helper for the DComp grayscale engine.

use std::ffi::c_void;

use windows::Win32::Graphics::Direct3D::Fxc::{D3DCompile, D3DCOMPILE_OPTIMIZATION_LEVEL3};
use windows::Win32::Graphics::Direct3D::ID3DBlob;

pub(crate) const SHADER_SRC: &str = r#"
struct VS_IN {
    float2 pos : POSITION;
    float2 uv  : TEXCOORD0;
};
struct VS_OUT {
    float4 pos : SV_POSITION;
    float2 uv  : TEXCOORD0;
};

Texture2D screenTex : register(t0);

VS_OUT VS(VS_IN v) {
    VS_OUT o;
    o.pos = float4(v.pos, 0.0, 1.0);
    o.uv = v.uv;
    return o;
}

float3 srgb_to_linear(float3 c) {
    float3 lo = c / 12.92;
    float3 hi = pow((c + 0.055) / 1.055, float3(2.4, 2.4, 2.4));
    return lerp(lo, hi, step(0.04045, c));
}

float linear_to_srgb(float c) {
    if (c <= 0.0031308) return 12.92 * c;
    return 1.055 * pow(c, 1.0 / 2.4) - 0.055;
}

float4 PS_OKLCh(VS_OUT input) : SV_TARGET {
    float3 col = screenTex.Load(int3(int2(input.uv), 0)).rgb;
    float3 lin = srgb_to_linear(col);
    float3 lms = float3(
        dot(lin, float3(0.4122214708, 0.5363325363, 0.0514459929)),
        dot(lin, float3(0.2119034982, 0.6806995451, 0.1073969566)),
        dot(lin, float3(0.0883024619, 0.2817188376, 0.6299787005))
    );
    lms = sign(lms) * pow(abs(lms), 1.0 / 3.0);
    float L = dot(lms, float3(0.2104542553, 0.7936177850, -0.0040720468));
    float lin_gray = clamp(L * L * L, 0.0, 1.0);
    float gray = linear_to_srgb(lin_gray);
    return float4(gray, gray, gray, 1.0);
}

float4 PS_Luma(VS_OUT input) : SV_TARGET {
    float3 col = screenTex.Load(int3(int2(input.uv), 0)).rgb;
    float gray = dot(col, float3(0.2126, 0.7152, 0.0722));
    return float4(gray, gray, gray, 1.0);
}
"#;

pub(crate) fn compile_shader(
    src: &str,
    entry: &str,
    target: &str,
) -> windows::core::Result<ID3DBlob> {
    unsafe {
        let mut blob = None;
        let mut error = None;
        let entry_c = std::ffi::CString::new(entry).unwrap();
        let target_c = std::ffi::CString::new(target).unwrap();
        let hr = D3DCompile(
            src.as_ptr() as *const c_void,
            src.len(),
            None,
            None,
            None,
            windows::core::PCSTR(entry_c.as_ptr() as *const u8),
            windows::core::PCSTR(target_c.as_ptr() as *const u8),
            D3DCOMPILE_OPTIMIZATION_LEVEL3,
            0,
            &mut blob,
            Some(&mut error),
        );
        if let Err(e) = hr {
            return Err(e);
        }
        Ok(blob.unwrap())
    }
}
