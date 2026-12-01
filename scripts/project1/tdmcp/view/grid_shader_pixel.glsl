#define TEX_FEEDBACK 0
#define TEX_SOURCE 1

layout(location = 0) out vec4 fragColor;

uniform float uCurrentCell;
uniform float uGridCols;
uniform float uGridRows;

void main() {
	vec2 uv = vUV.st;
	int cols = int(uGridCols);
	int rows = int(uGridRows);
	int activeCell = int(uCurrentCell);

	// Grid cell for this pixel (row 0 = top of image)
	int col = min(int(uv.x * float(cols)), cols - 1);
	int row = min(int((1.0 - uv.y) * float(rows)), rows - 1);
	int cell = row * cols + col;

	if (cell == activeCell && activeCell >= 0) {
		// Active cell: sample source into this cell
		float cellW = 1.0 / float(cols);
		float cellH = 1.0 / float(rows);
		vec2 localUV;
		localUV.x = (uv.x - float(col) * cellW) / cellW;
		localUV.y = (uv.y - float(rows - 1 - row) * cellH) / cellH;
		fragColor = TDOutputSwizzle(texture(sTD2DInputs[TEX_SOURCE], localUV));
	} else {
		// Preserve from feedback
		fragColor = TDOutputSwizzle(texture(sTD2DInputs[TEX_FEEDBACK], uv));
	}
}
