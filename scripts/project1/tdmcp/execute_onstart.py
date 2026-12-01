"""
Execute DAT callbacks for MCPServer component.

Defers to MCPServerExt.EnsureCerts() when Usehttps is already on at
project load, so the webserver gets cert paths before the binding
cascades. Cert toggling (Usehttps/Active) stays in user control.
"""


def onStart():
	comp = me.parent()
	if not comp.par.Usehttps.eval():
		return
	ext = comp.ext.MCPServerExt
	if ext:
		ext.EnsureCerts(prompt=True)
	return
