// Standby: the piece is waiting for the next visitor (scene_director's
// Sessionstandby), so this is all that is on screen between visitors: one candle,
// breathing slowly, so the room can tell the installation is alive and not crashed.
//
// The flame and the platform sit exactly where s3Candle1_pixel draws them. Act 3
// ends on that candle, so fading to standby reads as everything else leaving and
// the flame staying behind for the next person.
// Work space q: x in screen-height units (aspect-correct), y = uv.y (0 bottom, 1 top).
uniform vec4 uStandby;   // x fade 0..1, y brightness, z breathe depth, w breathe seconds
uniform float uTime;
out vec4 fragColor;
const float A = 16.0 / 9.0;
// cardPalette1's card 0: the candle's colour before any card is drawn
const vec3 EDGE = vec3(1.0, 0.42, 0.10);
const vec3 MID = vec3(1.0, 0.80, 0.45);
const vec3 CORE = vec3(1.0, 0.96, 0.88);
const vec3 LIGHT = vec3(1.0, 0.74, 0.44);

float hash(float n) { return fract(sin(n) * 43758.5453); }
float noise1(float x) { float i = floor(x), f = fract(x); f = f * f * (3.0 - 2.0 * f); return mix(hash(i), hash(i + 1.0), f); }

float ellipseLine(vec2 q, vec2 c, vec2 r, float w)
{
    vec2 d = q - c;
    float f = (d.x * d.x) / (r.x * r.x) + (d.y * d.y) / (r.y * r.y) - 1.0;
    vec2 g = 2.0 * vec2(d.x / (r.x * r.x), d.y / (r.y * r.y));
    float dist = abs(f) / max(length(g), 1e-4);
    return 1.0 - smoothstep(w * 0.5, w * 1.5, dist);
}

void main()
{
    vec2 q = vec2((vUV.s - 0.5) * A, vUV.t);
    float px = 1.0 / 720.0;
    vec2 base = vec2(0.0, 0.335);

    // slow, never fully dark: a flame that goes out would read as a fault
    float period = max(1.0, uStandby.w);
    float breathe = 1.0 - uStandby.z * (0.5 - 0.5 * cos(fract(uTime / period) * 6.28318530718));
    float flick = 1.0 + 0.05 * (noise1(uTime * 3.1) - 0.5);

    // ---- flame: s3Candle1's teardrop, small, swelling with the breath
    float H = (0.075 + 0.055 * breathe) * flick;
    vec2 d = q - base;
    float y = d.y / H;
    float sway = 0.10 * H * (noise1(uTime * 0.9 + y * 1.2) - 0.5) * clamp(y, 0.0, 1.0);
    float R0 = 0.34 * H * pow(0.75, 0.85);
    float bottom = R0 * sqrt(max(0.0, 1.0 - pow((0.25 - y) / 0.55, 2.0)));
    float top = 0.34 * H * pow(clamp(1.0 - y, 0.0, 1.0), 0.85);
    float prof = y < 0.25 ? bottom : top;
    float e = abs(d.x - sway) / max(prof, 1e-4);
    float inside = step(-0.3, y) * step(y, 1.0) * step(1e-4, prof);
    float body = (1.0 - smoothstep(0.45, 1.0, e)) * inside;
    float core = (1.0 - smoothstep(0.0, 0.55, e)) * smoothstep(-0.2, 0.08, y) * (1.0 - smoothstep(0.3, 0.75, y)) * inside;
    float level = uStandby.y / 0.35;   // 1 at the default Brightness
    vec3 col = (body * mix(EDGE, MID, clamp(1.0 - e, 0.0, 1.0)) + core * CORE) * (0.35 + 0.55 * breathe);

    // ---- what it lights: a glow in the air, and the edge of the platform
    float r = length((q - base - vec2(0.0, 0.4 * H)) * vec2(1.0, 0.85));
    float glow = 0.30 * exp(-r / 0.045) + 0.11 * exp(-r / 0.20);
    col += LIGHT * glow * breathe * flick;
    float lit = exp(-r / 0.42) * breathe;
    float lines = ellipseLine(q, vec2(0.0, 0.32), vec2(0.601, 0.245), 1.6 * px)
                + 0.6 * ellipseLine(q, vec2(0.0, 0.25), vec2(0.601, 0.245), 1.4 * px) * step(q.y, 0.25);
    vec2 pd = (q - vec2(0.0, 0.32)) / vec2(0.601, 0.245);
    float plat = (1.0 - smoothstep(0.85, 1.0, length(pd))) * 0.06;
    col += LIGHT * (0.55 * lines + plat) * lit;

    col *= level * uStandby.x;

    // The glow is a very dark, very wide falloff, and 8-bit output quantises it
    // into visible stepped rings. A sub-LSB noise dither breaks the steps up;
    // without it the standby frame reads as banded garbage rather than a glow.
    float n = fract(sin(dot(gl_FragCoord.xy, vec2(12.9898, 78.233))) * 43758.5453);
    col += (n - 0.5) / 255.0;

    fragColor = TDOutputSwizzle(vec4(max(col, 0.0), 1.0));
}
