# Consent panel buttons: dialog/panelexec1, synced from TDMCP/dialog_panel.py.
# One DAT watches both glslCOMPs (panel = glsl*, panel values = select inside).
#
# The panel values become uniforms on the owner so the shader only draws:
#   inside -> uHover (vec1)   the rollover highlight
#   select -> uPress (vec2)   the pushed look while the mouse button is down
#
# The answer fires on release, and only if the pointer is still inside, so a
# press can be cancelled by dragging out, as every native button allows. The
# extension owns the queue and the answer; this only says which button.
#
# parent.TDMCP is the component wherever it sits; never an absolute path.
#   glsl1 = Deny, glsl2 = Allow full control (uRole, vec0, set on each comp)

_UNIFORM = {'inside': 'vec1valuex', 'select': 'vec2valuex'}


def _set(panelValue, on):
	par = _UNIFORM.get(panelValue.name)
	if par:
		setattr(panelValue.owner.par, par, 1 if on else 0)


def onOffToOn(panelValue):
	_set(panelValue, True)


def onOnToOff(panelValue):
	_set(panelValue, False)
	if panelValue.name == 'select' and panelValue.owner.panel.inside.val:
		allow = panelValue.owner.name == 'glsl2'
		parent.TDMCP.ext.MCPServerExt.ConsentChoice(allow)


def whileOn(panelValue):
	return


def whileOff(panelValue):
	return


def onValueChange(panelValue, prev):
	return
