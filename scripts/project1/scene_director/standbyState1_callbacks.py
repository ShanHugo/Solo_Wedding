"""
Script CHOP Callbacks - scene_director/standbyState1

Between visitors TD holds a breathing standby frame instead of leaving the
last visitor's ending on screen. The operator drives it from scene_director's
Show page: Sessionstart leaves standby and restarts the piece from Act 1,
Sessionstandby returns to standby. The state lives in scene_director's
storage ('in_session'); a freshly opened project starts in standby.

The piece also ends on its own: Endafterembraceseconds after the Act 3
embrace latches (long enough for the gold ring to expand and settle), or at
Act3maxseconds into Act 3 if nobody embraces, the session closes and TD
fades back to standby for the next visitor. Pinned rehearsal (Manualoverride)
never ends itself.

Manualstandby on the ManualControl page forces it either way for rehearsal.

Outputs:
  standby    0/1 target state
  fade       0..1 eased, drives the cross-fade to the standby frame and the
             BGM duck

me - this DAT
scriptOp - the OP which is cooking
"""

SD_PATH = '/project1/scene_director'
LINETRACK_PATH = '/project1/scene_director/lineTrack1'
TIMER_PATH = '/project1/scene_director/sceneTimer1'
EMBRACE_PATH = '/project1/care_third_state/embrace_sense/embraceState1'

_state = {'fade': 0.0, 'last_time': None, 'embraced_at': None}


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
	page = scriptOp.appendCustomPage('Autoend')
	p = page.appendToggle('Autoend', label='Return To Standby When The Piece Ends')
	p[0].default = True
	p[0].val = True
	p = page.appendFloat('Endafterembraceseconds', label='End This Long After The Embrace (s)')
	p[0].default = 15.0
	p[0].val = 15.0
	p[0].normMin = 0.0
	p[0].normMax = 60.0
	p = page.appendFloat('Act3maxseconds', label='End Act 3 Anyway After (s)')
	p[0].default = 120.0
	p[0].val = 120.0
	p[0].normMin = 30.0
	p[0].normMax = 300.0
	return


def _chan(path, name, default=0.0):
	o = op(path)
	c = o[name] if o is not None else None
	return c.eval() if c is not None else default


def _auto_end(sd, scriptOp, now):
	"""Close the session once Act 3 has played out."""
	if not sd.fetch('in_session', False) or not scriptOp.par.Autoend.eval() or sd.par.Manualoverride.eval():
		_state['embraced_at'] = None
		return
	if int(round(_chan(LINETRACK_PATH, 'td_act'))) != 3:
		_state['embraced_at'] = None
		return
	# embraceState1 clears 'embraced' again after Autoresetseconds, so the moment
	# it latched is remembered here
	if _state['embraced_at'] is None and _chan(EMBRACE_PATH, 'embraced') > 0.5:
		_state['embraced_at'] = now
	done = _state['embraced_at'] is not None and now - _state['embraced_at'] >= scriptOp.par.Endafterembraceseconds.eval()
	if done or _chan(TIMER_PATH, 'scene_elapsed_seconds') >= scriptOp.par.Act3maxseconds.eval():
		sd.store('in_session', False)
		_state['embraced_at'] = None


def onCook(scriptOp):
	scriptOp.clear()
	scriptOp.numSamples = 1
	scriptOp.rate = 60

	now = absTime.seconds
	dt = 0.0 if _state['last_time'] is None else max(0.0, now - _state['last_time'])
	_state['last_time'] = now

	sd = op(SD_PATH)
	if sd is not None:
		_auto_end(sd, scriptOp, now)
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
