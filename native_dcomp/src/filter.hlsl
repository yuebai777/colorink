// DirectComposition inspection filter shaders (offline compiled to DXBC by build.rs).

cbuffer FilterParams : register(b0) {
    uint rotation;
    float sum_lr;
    float desktop_w;
    float desktop_h;
};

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
    float3 sc = max(c, 0.0);
    float3 lo = sc / 12.92;
    float3 hi = pow((sc + 0.055) / 1.055, float3(2.4, 2.4, 2.4));
    return lerp(lo, hi, step(0.04045, sc));
}

float linear_to_srgb_scalar(float c) {
    float sc = saturate(c);
    if (sc <= 0.0031308) return 12.92 * sc;
    return 1.055 * pow(sc, 1.0 / 2.4) - 0.055;
}

float3 linear_to_srgb3(float3 c) {
    float3 sc = saturate(c);
    float3 lo = 12.92 * sc;
    float3 hi = 1.055 * pow(sc, float3(1.0 / 2.4, 1.0 / 2.4, 1.0 / 2.4)) - 0.055;
    return lerp(lo, hi, step(0.0031308, sc));
}

float3 rgb_to_oklab(float3 srgb) {
    float3 lin = srgb_to_linear(srgb);
    float3 lms = float3(
        dot(lin, float3(0.4122214708, 0.5363325363, 0.0514459929)),
        dot(lin, float3(0.2119034982, 0.6806995451, 0.1073969566)),
        dot(lin, float3(0.0883024619, 0.2817188376, 0.6299787005))
    );
    lms = sign(lms) * pow(abs(lms), 1.0 / 3.0);
    return float3(
        dot(lms, float3(0.2104542553, 0.7936177850, -0.0040720468)),
        dot(lms, float3(1.9779984951, -2.4285922050, 0.4505937099)),
        dot(lms, float3(0.0259040371, 0.7827717662, -0.8086757660))
    );
}

float4 posterize_oklab(VS_OUT input, float levels) {
    float3 col = screenTex.Load(int3(int2(input.uv), 0)).rgb;
    float L = saturate(rgb_to_oklab(col).x);
    float bin = floor(min(L * levels, levels - 1.0));
    float qL = bin / (levels - 1.0);
    float gray = linear_to_srgb_scalar(saturate(qL * qL * qL));
    return float4(gray, gray, gray, 1.0);
}

// Mode 0: OKLCh perceptual grayscale
float4 PS_OKLCh(VS_OUT input) : SV_TARGET {
    float3 col = screenTex.Load(int3(int2(input.uv), 0)).rgb;
    float L = rgb_to_oklab(col).x;
    float lin_gray = saturate(L * L * L);
    float gray = linear_to_srgb_scalar(lin_gray);
    return float4(gray, gray, gray, 1.0);
}

// Mode 1: BT.709 Luma grayscale
float4 PS_Luma(VS_OUT input) : SV_TARGET {
    float3 col = screenTex.Load(int3(int2(input.uv), 0)).rgb;
    float gray = dot(col, float3(0.2126, 0.7152, 0.0722));
    return float4(gray, gray, gray, 1.0);
}

// Modes 2..4: OKLab L value posterization (3 / 5 / 7 bands)
float4 PS_Posterize3(VS_OUT input) : SV_TARGET { return posterize_oklab(input, 3.0); }
float4 PS_Posterize5(VS_OUT input) : SV_TARGET { return posterize_oklab(input, 5.0); }
float4 PS_Posterize7(VS_OUT input) : SV_TARGET { return posterize_oklab(input, 7.0); }

// Mode 5: OKLab chroma heatmap (blue -> cyan -> green -> yellow -> red)
float4 PS_ChromaHeatmap(VS_OUT input) : SV_TARGET {
    float3 col = screenTex.Load(int3(int2(input.uv), 0)).rgb;
    float2 ab = rgb_to_oklab(col).yz;
    float t = saturate(length(ab) / 0.28);
    float3 c0 = float3(0.08, 0.12, 0.32);
    float3 c1 = float3(0.05, 0.55, 0.85);
    float3 c2 = float3(0.15, 0.80, 0.35);
    float3 c3 = float3(0.98, 0.85, 0.15);
    float3 c4 = float3(0.95, 0.15, 0.12);
    float3 rgb;
    if (t < 0.25) {
        rgb = lerp(c0, c1, t * 4.0);
    } else if (t < 0.50) {
        rgb = lerp(c1, c2, (t - 0.25) * 4.0);
    } else if (t < 0.75) {
        rgb = lerp(c2, c3, (t - 0.50) * 4.0);
    } else {
        rgb = lerp(c3, c4, (t - 0.75) * 4.0);
    }
    return float4(rgb, 1.0);
}

// Modes 6..8: Machado 2009 severity-1.0 CVD simulations in linear sRGB
float4 PS_CvdProtan(VS_OUT input) : SV_TARGET {
    float3 lin = srgb_to_linear(screenTex.Load(int3(int2(input.uv), 0)).rgb);
    float3 sim = float3(
        dot(lin, float3(0.152286, 1.052583, -0.204868)),
        dot(lin, float3(0.114503, 0.786281, 0.099216)),
        dot(lin, float3(-0.003882, -0.048116, 1.051998))
    );
    return float4(linear_to_srgb3(sim), 1.0);
}

float4 PS_CvdDeutan(VS_OUT input) : SV_TARGET {
    float3 lin = srgb_to_linear(screenTex.Load(int3(int2(input.uv), 0)).rgb);
    float3 sim = float3(
        dot(lin, float3(0.367322, 0.860646, -0.227968)),
        dot(lin, float3(0.280085, 0.672501, 0.047413)),
        dot(lin, float3(-0.011820, 0.042940, 0.968881))
    );
    return float4(linear_to_srgb3(sim), 1.0);
}

float4 PS_CvdTritan(VS_OUT input) : SV_TARGET {
    float3 lin = srgb_to_linear(screenTex.Load(int3(int2(input.uv), 0)).rgb);
    float3 sim = float3(
        dot(lin, float3(1.255528, -0.076749, -0.178779)),
        dot(lin, float3(-0.078411, 0.930809, 0.147602)),
        dot(lin, float3(0.004733, 0.691367, 0.303900))
    );
    return float4(linear_to_srgb3(sim), 1.0);
}

// Mode 9: Real-time horizontal mirror within current target rect
float4 PS_MirrorH(VS_OUT input) : SV_TARGET {
    float mx = sum_lr - input.pos.x;
    float my = input.pos.y;
    float2 suv;
    if (rotation == 1) {
        suv = float2(my, desktop_w - mx);
    } else if (rotation == 2) {
        suv = float2(desktop_w - mx, desktop_h - my);
    } else if (rotation == 3) {
        suv = float2(desktop_h - my, mx);
    } else {
        suv = float2(mx, my);
    }
    uint tex_w = 1, tex_h = 1;
    screenTex.GetDimensions(tex_w, tex_h);
    int2 coord = clamp(int2(floor(suv)), int2(0, 0), int2(int(tex_w) - 1, int(tex_h) - 1));
    return float4(screenTex.Load(int3(coord, 0)).rgb, 1.0);
}
