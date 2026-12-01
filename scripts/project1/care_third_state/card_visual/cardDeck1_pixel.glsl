// Act 3 card deck: four cards A-D in a row above the table, then the picked card
// in the hand. Added onto the table layer (s3CardLayer1 adds), so black is empty.
// Line 1 asks the visitor to look at the image, not the text: the faces are
// pictures only, in the table's gold line work.
// Work space q: x in screen-height units (aspect-correct), y = uv.y (0 bottom, 1 top).
uniform vec4 uDeck;    // card_sense/cardState1 Deck pars: row centre y, spacing (fraction of width), card w, card h (screen-height units)
uniform vec4 uPick;    // picked 0-4, pick_fade, cardLockState1 lock_progress, act3PhaseState1 table_visible
uniform vec4 uHover;   // eased hover highlight for cards A-D
uniform vec4 uCard;    // card_x, card_y (hand / release point), slot_x, slot_y - all screen fraction, 1 = top
uniform vec2 uState;   // act3PhaseState1 moved (card has become light), shown (carrying or placed)
uniform float uTime;
out vec4 fragColor;
const float A = 16.0 / 9.0;
const vec3 GOLD = vec3(0.86, 0.66, 0.36);
const float PI = 3.14159265;

float hash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }

float sdRoundBox(vec2 p, vec2 b, float r)
{
    vec2 q = abs(p) - b + r;
    return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r;
}

float stroke(float d, float w) { return 1.0 - smoothstep(w * 0.5, w * 1.5, abs(d)); }

// Picture for card id in card space s (x -1..1 across the width, y up), stroke width w.
float face(int id, vec2 s, float w)
{
    if (id == 1) {
        // A: a circle with a piece missing
        vec2 c = s - vec2(0.0, 0.1);
        float a = atan(c.y, c.x);
        float gap = smoothstep(0.38, 0.50, abs(a - 0.75));
        return stroke(length(c) - 0.55, w) * gap;
    }
    if (id == 2) {
        // B: sunset over the sea - half sun, horizon, broken reflection
        float hz = -0.05;
        vec2 c = s - vec2(0.0, hz);
        float sun = stroke(length(c) - 0.42, w) * step(0.0, c.y);
        sun += 0.18 * (1.0 - smoothstep(0.38, 0.42, length(c))) * step(0.0, c.y);
        float horizon = stroke(s.y - hz, w) * (1.0 - smoothstep(0.75, 0.8, abs(s.x)));
        float refl = 0.0;
        for (int i = 1; i <= 3; i++) {
            float y = hz - 0.22 * float(i);
            float half_w = 0.36 - 0.09 * float(i);
            refl += stroke(s.y - y, w) * (1.0 - smoothstep(half_w - 0.04, half_w, abs(s.x))) * (1.0 - 0.2 * float(i));
        }
        return sun + horizon + refl;
    }
    if (id == 3) {
        // C: a single beam of light falling into the dark
        float top = 1.25, bot = -0.95;
        float t = clamp((top - s.y) / (top - bot), 0.0, 1.0);
        float half_w = mix(0.04, 0.42, t);
        float inside = (1.0 - smoothstep(half_w * 0.75, half_w, abs(s.x))) * step(bot, s.y) * step(s.y, top);
        float beam = inside * mix(0.55, 0.12, t);
        float pool = exp(-pow(length((s - vec2(0.0, bot)) * vec2(1.0, 3.0)) / 0.35, 2.0)) * 0.6;
        return beam + pool;
    }
    // D: night sky - a crescent and scattered stars
    vec2 m = s - vec2(0.3, 0.75);
    float moon = (1.0 - smoothstep(0.26, 0.29, length(m))) * smoothstep(0.24, 0.27, length(m - vec2(0.12, 0.08)));
    float stars = 0.0;
    vec2 g = s * 4.0;
    vec2 cell = floor(g);
    vec2 f = fract(g) - 0.5;
    float h = hash(cell);
    if (h > 0.55) {
        vec2 o = vec2(hash(cell + 3.1), hash(cell + 7.7)) - 0.5;
        float r = length(f - o * 0.6);
        float tw = 0.6 + 0.4 * sin(uTime * (1.0 + 2.0 * h) + h * 20.0);
        stars = (1.0 - smoothstep(0.02, 0.07, r)) * tw;
    }
    return moon * 0.9 + stars;
}

// One card at centre p0 (q space); returns its light. hover 0..1 lifts and brightens it.
vec3 card(vec2 q, vec2 p0, int id, float hover)
{
    float scale = 1.0 + 0.06 * hover;
    vec2 b = 0.5 * uDeck.zw * scale;
    vec2 p = q - p0;
    float d = sdRoundBox(p, b, 0.012);
    float px = 1.0 / 720.0;
    float inside = 1.0 - smoothstep(-px, px, d);
    vec3 col = GOLD * stroke(d, 2.0 * px) * (0.45 + 0.55 * hover);
    col += GOLD * inside * (0.05 + 0.05 * hover);
    col += GOLD * exp(-max(d, 0.0) * 55.0) * 0.35 * hover;
    vec2 s = p / b.x;                    // x -1..1 across the card width
    float pic = face(id, s, 2.0 * px / b.x) * inside;
    col += GOLD * pic * (0.75 + 0.25 * hover);
    return col;
}

void main()
{
    vec2 uv = vUV.st;
    vec2 q = vec2((uv.x - 0.5) * A, uv.y);
    int picked = int(uPick.x + 0.5);
    float pickFade = uPick.y;
    float lockP = uPick.z;
    float tableVis = uPick.w;
    vec3 col = vec3(0.0);

    // the row: every card not in the hand, fading out once one is picked or locked
    float rowAlpha = (picked > 0 ? 1.0 - pickFade : 1.0) * (1.0 - lockP) * tableVis;
    if (rowAlpha > 0.001) {
        for (int i = 0; i < 4; i++) {
            if (i + 1 == picked) continue;
            vec2 c = vec2((uDeck.y * (float(i) - 1.5)) * A, uDeck.x);
            col += card(q, c, i + 1, uHover[i]) * rowAlpha;
        }
    }

    // the picked card: follows the hand, then settles into the slot as it locks
    float heldAlpha = (picked > 0 ? 1.0 : 0.0) * uState.y * (1.0 - uState.x) * tableVis;
    if (heldAlpha > 0.001) {
        vec2 hand = vec2((uCard.x - 0.5) * A, uCard.y);
        vec2 slot = vec2((uCard.z - 0.5) * A, uCard.w);
        col += card(q, mix(hand, slot, lockP), picked, 1.0 - lockP) * heldAlpha;
    }

    fragColor = TDOutputSwizzle(vec4(col, 1.0));
}
