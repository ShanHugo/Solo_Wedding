"""
Script CHOP Callbacks - scene_director/standbyState1

Between visitors TD holds a breathing standby frame instead of leaving the
last visitor's ending on screen. The operator drives it from scene_director's
Show page: Sessionstart leaves standby and restarts the piece from Act 1,
Sessionstandby returns to standby. The state lives in scene_director's
storage ('in_session'); a freshly opened project starts in standby.

Manualstandby on the ManualControl page forces it either way for rehearsal.

Outputs:
  standby    0/1 target state
  fade       0..1 eased, drives the cross-fade to the standby frame and the
             BGM duck

me - this DAT
scriptOp - the OP which is cooking
"""

SD_PATH = '/project1/scene_director'

_state = {'fade': 0.0, 'last_time': None}


def onSetupParameters(scriptOp):
	page = scriptOp.appendCustomPage('Standby')
	p = page.appendFloat('Fadeseconds', label='Fade To / From Standby (s)')
	p[0].default = 1.5
	p[0].val = 1.5
	p[0].normMin = 0.0
	p[0].normMax = 10.0
	p = page.appendFloat('Brightness', label='Standby Brightness')
	p[0].default = 0.35
	p[0].val = 0.35
	p[0].normMin = 0.0
	p[0].normMax = 1.0
	p = page.appendFloat('Breathedepth', label='Breathe Depth')
	p[0].default = 0.45
	p[0].val = 0.45
	p[0].normMin = 0.0
	p[0].normMax = 1.0
	p = page.appendFloat('Breatheseconds', label='Breathe Period (s)')
	p[0].default = 7.0
	p[0].val = 7.0
	p[0].normMin = 1.0
	p[0].normMax = 20.0
	p = page.appendFloat('Bgmlevel', label='BGM Level While Standing By')
	p[0].default = 0.35
	p[0].val = 0.35
	p[0].normMin = 0.0
	p[0].normMax = 1.0
	return


def onCook(scriptOp):
	scriptOp.clear()
	scriptOp.numSamples = 1
	scriptOp.rate = 60

	now = absTime.seconds
	dt = 0.0 if _state['last_time'] is None else max(0.0, now - _state['last_time'])
	_state['last_time'] = now

	sd = op(SD_PATH)
	mode = str(sd.par.Manualstandby.eval()) if (sd is not None and hasattr(sd.par, 'Manualstandby')) else 'auto'
	if mode == 'on':
		target = 1.0
	elif mode == 'off':
		target = 0.0
	else:
		target = 0.0 if (sd is not None and sd.fetch('in_session', False)) else 1.0

	dur = max(0.0, scriptOp.par.Fadeseconds.eval())
	if dur <= 0.0 or dt <= 0.0:
		_state['fade'] = target
	else:
		step = dt / dur
		if target > _state['fade']:
			_state['fade'] = min(target, _state['fade'] + step)
		else:
			_state['fade'] = max(target, _state['fade'] - step)

	for name, val in [
		('standby', target),
		('fade', _state['fade']),
	]:
		chan = scriptOp.appendChan(name)
		chan[0] = val
	return


def onGetCookLevel(scriptOp):
	return CookLevel.ALWAYS
