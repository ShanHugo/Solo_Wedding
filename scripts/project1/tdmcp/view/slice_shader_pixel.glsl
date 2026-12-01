// Slice viewer: extract Z slice from 3D texture
uniform int uSlice;
out vec4 fragColor;
void main()
{
	ivec2 uv = ivec2(gl_FragCoord.xy);
#if TD_3D_INPUTS > 0
	fragColor = texelFetch(sTD3DInputs[0], ivec3(uv, uSlice), 0);
#else
	fragColor = vec4(0.);
#endif
}
