"""
Script CHOP Callbacks - voice_sense/voiceState1

Turns the microphone's RMS level into the few named values the acts read, so
nothing else in the project has to know where the voice comes from. To take it
from Plugdata later, add a source here - the acts do not change.

The quiet end of the scale adapts: the 20th percentile of the last Floorwindow
seconds is taken as the room's own level. That alone does not catch the BGM: the
laptop microphone gates itself to nothing, then lets the speakers through for a
few seconds after every word. But TD knows how loud its own BGM is, and measured
against that the leak sits 2-8 dB below it and a voice 5-17 dB above, so the BGM's
level plus Bgmleakdb is also silence.

Outputs:
  db        smoothed level, dBFS
  floor_db  level that currently counts as silence
  volume    0..1 voice level above the floor (1 = Louddb)
  speaking  0/1, volume above Speakthreshold
  shout     0..1, from Shoutdb up to Shoutfulldb
  peak_db   loudest level since Resetpeak, for setting Louddb / Shoutfulldb on site

me - this DAT
scriptOp - the OP which is cooking
"""

import math

LEVEL_PATH = '/project1/voice_sense/micLevel1'
BGM_PATH = '/project1/voice_sense/bgmLevel1'

_state = {
	'db': -90.0,
	'last_time': None,
	'history': [],       # (time, db) sampled at 10 Hz, for the room level
	'last_sample': -1e9,
	'room': -90.0,
	'peak': -90.0,
	'bgm': -90.0,
}


def onSetupParameters(scriptOp):
	page = scriptOp.appendCustomPage('Voice')
	p = page.appendMenu('Source', label='Voice Source')
	p[0].menuNames = ['mic', 'test']
	p[0].menuLabels = ['Microphone', 'Test Level (no microphone)']
	p[0].default = 'mic'
	p[0].val = 'mic'

	def add(name, label, default, lo, hi):
		p = page.appendFloat(name, label=label)
		p[0].default = default
		p[0].val = default
		p[0].normMin = lo
		p[0].normMax = hi

	add('Testdb', 'Test Level (dB)', -90.0, -90.0, 0.0)
	add('Quietdb', 'Always Silence Below (dB)', -50.0, -80.0, -20.0)
	add('Louddb', 'Full Volume At (dB)', -25.0, -50.0, 0.0)
	add('Shoutdb', 'Shout Starts At (dB)', -29.0, -50.0, 0.0)
	add('Shoutfulldb', 'Full Shout At (dB)', -21.0, -40.0, 0.0)
	add('Speakthreshold', 'Counts As Speaking Above Volume', 0.15, 0.0, 1.0)
	add('Bgmleakdb', 'Silence Below The BGM Level Plus (dB)', -1.0, -30.0, 20.0)
	add('Floormargin', 'Silence Sits This Far Above The Room (dB)', 8.0, 0.0, 20.0)
	add('Floorwindow', 'Room Level Window (s)', 15.0, 2.0, 60.0)
	page.appendPulse('Resetpeak', label='Reset Peak')
	return


def onPulse(par):
	if par.name == 'Resetpeak':
		_state['peak'] = -90.0
	return


def _ramp(v, lo, hi):
	return max(0.0, min(1.0, (v - lo) / max(1e-3, hi - lo)))


def onCook(scriptOp):
	scriptOp.clear()
	scriptOp.numSamples = 1
	scriptOp.rate = 60
	par = scriptOp.par

	now = absTime.seconds
	dt = 0.0 if _state['last_time'] is None else max(0.0, min(0.1, now - _state['last_time']))
	_state['last_time'] = now

	raw = -90.0
	if str(par.Source.eval()) == 'test':
		raw = par.Testdb.eval()
	else:
		lv = op(LEVEL_PATH)
		if lv is not None and lv.numChans:
			# the filter's tail decays to ~1e-23 in a silent room: floor it before the log
			raw = 20.0 * math.log10(max(3e-5, abs(lv[0].eval())))
	raw = max(-90.0, min(0.0, raw))

	# fast up, slower down, so a word reads as one swell rather than flicker
	tau = 0.04 if raw > _state['db'] else 0.30
	_state['db'] += (raw - _state['db']) * (1.0 - math.exp(-dt / tau))

	_state['peak'] = max(_state['peak'], _state['db'])

	if now - _state['last_sample'] >= 0.1:
		_state['last_sample'] = now
		hist = _state['history']
		hist.append((now, _state['db']))
		cutoff = now - par.Floorwindow.eval()
		while hist and hist[0][0] < cutoff:
			hist.pop(0)
		vals = sorted(v for _, v in hist)
		_state['room'] = vals[int(len(vals) * 0.2)]

	# straight up with the BGM, 12 dB/s down, so the gaps between notes do not open it
	bgm = -90.0
	bl = op(BGM_PATH)
	if bl is not None and bl.numChans:
		bgm = 20.0 * math.log10(max(3e-5, max(abs(c.eval()) for c in bl.chans())))
	_state['bgm'] = max(bgm, _state['bgm'] - 12.0 * dt)

	loud = par.Louddb.eval()
	# capped: however noisy the room, a raised voice still registers
	floor = min(loud - 5.0, max(par.Quietdb.eval(), _state['room'] + par.Floormargin.eval(),
								_state['bgm'] + par.Bgmleakdb.eval()))
	volume = _ramp(_state['db'], floor, loud)
	shout = _ramp(_state['db'], max(par.Shoutdb.eval(), floor), par.Shoutfulldb.eval())

	for name, val in [
		('db', _state['db']),
		('floor_db', floor),
		('volume', volume),
		('speaking', 1.0 if volume > par.Speakthreshold.eval() else 0.0),
		('shout', shout),
		('peak_db', _state['peak']),
	]:
		chan = scriptOp.appendChan(name)
		chan[0] = val
	return


def onGetCookLevel(scriptOp):
	return CookLevel.ALWAYS
