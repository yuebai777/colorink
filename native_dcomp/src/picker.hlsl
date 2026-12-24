// Offscreen picker textures, independent of the desktop capture pipeline.
// Match ui/color_conversions.py and ui/slice_prewarm.py. Qt owns the wheel clip.
cbuffer PickerParams : register(b0) {
    uint mode, width, height, reserved;
    float4 geom, color;
};
cbuffer DiscProfile : register(b1) {
    float4 profile[512]; // 2048 smoothed Lab disc radii
};
RWTexture2D<float4> pixels : register(u0);

float3 linear_rgb(float L, float2 ab, bool ok) {
    if (ok) {
        float3 v = L + float3(.3963377774, -.1055613458, -.0894841775)*ab.x
                     + float3(.2158037573, -.0638541728, -1.2914855480)*ab.y;
        return mul(float3x3(4.0767416621, -3.3077115913, .2309699292,
                          -1.2684380046, 2.6097574011, -.3413193965,
                          -.0041960863, -.7034186147, 1.7076147010), v*v*v);
    }
    float3 f = (L+16)/116 + float3(ab.x/500, 0, -ab.y/200);
    float3 xyz = float3(.96422,1,.82521) * (f > .206893 ? f*f*f : (f-16./116)/7.787);
    float3 d65 = mul(float3x3(.9555766558,-.0230393428,.0631636684,
                         -.0282895469,1.0099416212,.0210076609,
                         .0122981793,-.0204830040,1.3299098908), xyz);
    return mul(float3x3(3.2404542,-1.5371385,-.4985314,
                         -.969266,1.8760108,.041556,
                         .0556434,-.2040259,1.0572252), d65);
}

float3 encode(float3 rgb) {
    float3 c = floor(saturate(rgb)*8191)/8191;
    return c <= .0031308 ? 12.92*c : 1.055*pow(c,1./2.4)-.055;
}

float3 plane(float2 uv) {
    return linear_rgb(color.x, lerp(geom.xy, geom.zw, uv), mode == 7);
}

[numthreads(8,8,1)]
void CS(uint3 id : SV_DispatchThreadID) {
    if (id.x >= width || id.y >= height) return;
    float2 size = float2(width,height);
    float2 uv = float2(id.xy) / max(size-1,1);
    float2 pos = (float2(id.xy)+.5)/size;
    float3 rgb;
    float alpha = 1;
    if (mode <= 3) {
        // HSV, HSL, VHSV, HLS triangle. color.rgb is the pure hue.
        float s = uv.x, v = 1-uv.y;
        if (mode == 3) {
            float2 xy = geom.xy + pos*geom.zw;
            v = saturate(.5 - xy.y*color.w);
            s = saturate(xy.x/max(1.e-6, .5-abs(v-.5)));
        }
        if (mode == 2) s += (v-1)*.5*s*s;
        rgb = mode == 0 ? v*lerp(1, color.rgb, s)
            : mode == 2 ? v+(color.rgb-1)*s
            : v+(color.rgb-.5)*((1-abs(2*v-1))*s);
        rgb = floor(saturate(rgb)*255)/255;
    } else if (mode <= 5) {
        float2 cl = geom.xy + pos*geom.zw;
        float L = saturate(cl.y) * (mode == 4 ? 100 : 1);
        rgb = encode(linear_rgb(L, max(0,cl.x)*color.xy, mode == 5));
    } else if (mode <= 7) {
        // Lab plane. Estimate subpixel coverage only near a gamut boundary.
        float3 c = plane(uv);
        rgb = encode(c);
        float3 margin = min(c,1-c);
        float d = min(margin.x,min(margin.y,margin.z));
        alpha = d >= 0 ? 1 : 0;
        if (abs(d) < .1) {
            float2 stepUV = 1/max(size-1,1);
            float3 dx = (plane(uv+float2(stepUV.x,0))-plane(uv-float2(stepUV.x,0)))*.5;
            float3 dy = (plane(uv+float2(0,stepUV.y))-plane(uv-float2(0,stepUV.y)))*.5;
            float3 dist = margin / max(sqrt(dx*dx+dy*dy),1.e-10);
            alpha = saturate(.5+min(dist.x,min(dist.y,dist.z)));
        }
    } else {
        float2 p = (pos-.5)*float2(2,-2);
        float r = length(p);
        float angle = r > 0 ? atan2(p.y,p.x) : 0;
        float coord = frac(angle / 6.28318530718)*2048 - .5;
        uint bin = uint(int(floor(coord)) & 2047);
        uint next = (bin + 1) & 2047;
        float chroma = lerp(profile[bin/4][bin%4], profile[next/4][next%4], frac(coord));
        rgb = encode(linear_rgb(color.x, p*chroma/max(1,r), mode == 9));
        alpha = saturate((1-r)*width*.5+.5);
    }
    pixels[id.xy] = float4(rgb, alpha);
}
