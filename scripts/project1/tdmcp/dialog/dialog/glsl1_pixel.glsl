// Consent panel button, drawn by a glslCOMP (a panel with its own pixel shader).
// Synced from TDMCP/dialog_button.glsl; edit the file, TD recompiles.
//
// One shader, two roles. The label is a textCOMP child of the glslCOMP, so
// this draws only the plate: a rounded rectangle from a signed distance
// field, anti-aliased with fwidth so it stays crisp at any DPI scale.
//
// Uniforms, set on the glslCOMP's Vectors page (vec0..vec2):
//   uRole   0 = Deny, the ghost button: ground fill, rule-strong outline.
//           1 = Allow full control: amber fill, no outline.
//   uHover  1 while the pointer is inside (dialog/panelexec1, inside).
//   uPress  1 while the mouse button is down (panelexec1, select).
//
// Rollover: Deny brightens its outline toward ink and gains a faint ink wash;
// Allow lightens the amber. Pressed (only while still inside): Deny goes to a
// full ink outline and a stronger wash, Allow darkens, and both plates shrink
// by a pixel so the push reads. Colours are the chrome's tokens (dialog.html).

uniform float uRole;
uniform float uHover;
uniform float uPress;

const vec3 GROUND      = vec3(0.090, 0.094, 0.110);  // #17181c, 10% under TD's grid blue
const vec3 RULE_STRONG = vec3(0.290, 0.302, 0.341);  // #4a4d57
const vec3 INK         = vec3(0.925, 0.929, 0.937);  // #ecedef
const vec3 AMBER       = vec3(0.878, 0.659, 0.290);  // #e0a84a

const float RADIUS  = 10.5;  // 2.2vh of the 480px chrome
const float BORDER  = 2.0;   // .4vh
const float INSET   = 1.5;   // keeps the anti-aliased edge inside the panel

out vec4 oFragColor;

// Signed distance to a rounded box centred at the origin: negative inside.
float RoundedBox(vec2 p, vec2 halfSize, float r)
{
	vec2 q = abs(p) - halfSize + r;
	return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r;
}

void main()
{
	vec2 size = TDPanelSize();
	vec2 p = (TDPanelUV() - 0.5) * size;

	float hover = clamp(uHover, 0.0, 1.0);
	float press = clamp(uPress, 0.0, 1.0) * hover;   // a drag-out cancels

	vec2 halfSize = size * 0.5 - INSET - press;      // shrink a pixel when pushed
	float d = RoundedBox(p, halfSize, RADIUS);
	float w = fwidth(d);
	float fill = 1.0 - smoothstep(-w, w, d);
	float ring = fill * smoothstep(-BORDER - w, -BORDER + w, d);

	// Deny: ghost plate.
	vec3 denyFill = mix(GROUND, INK, 0.08 * hover + 0.06 * press);
	vec3 denyRing = mix(RULE_STRONG, INK, 0.5 * hover + 0.5 * press);

	// Allow: amber plate, lighter on hover, darker when pushed.
	vec3 allowFill = mix(AMBER, vec3(1.0), 0.12 * hover);
	allowFill = mix(allowFill, vec3(0.0), 0.18 * press);
	vec3 allowRing = allowFill;

	float role = clamp(uRole, 0.0, 1.0);
	vec3 plate = mix(denyFill, allowFill, role);
	vec3 edge  = mix(denyRing, allowRing, role);

	vec3 rgb = mix(plate, edge, ring);
	oFragColor = TDOutputSwizzle(vec4(rgb * fill, fill));   // premultiplied
}
