"""
Script CHOP Callbacks - scene_director/lineTrack1

Subdivides each act's own duration (from sceneTimer1's scene_elapsed_seconds)
into the individual scripted dialogue lines for that act, so TD always knows
"which line should be showing right now" purely from its own internal
timeline.

Line-start times (seconds since the CURRENT act began) are exposed as
custom pars so timing can be retuned without touching code. Line 1 of every
act always starts at scene_elapsed_seconds == 0, so it needs no par.

Encoding: code = act*100 + line*10 + background (each 1-9),
  e.g. "111" = Act 1, Line 1, Background 1

A visitor's run starts from scene_director's Sessionstart button, which
restarts sceneTimer1; every act resets its own state on entry.

td_code / td_act / td_line are also written to scene_director storage each
cook, for readers that must not cook lineTrack1.

Outputs:
  td_act        - 1/2/3, current act
  td_line       - 1-based line index within the current act
  td_bg         - current background code (Backgroundcode par)
  td_code       - the full 3-digit comparison code, act*100+line*10+bg

me - this OP
scriptOp - the OP which is cooking
"""

SCENETIMER_PATH = '/project1/scene_director/sceneTimer1'
SCENETIMER_CB_PATH = '/project1/scene_director/sceneTimer1_callbacks'
TEXT_DAT_PATH = '/project1/scene_director/currentLineText1'
SD_PATH = '/project1/scene_director'

LINES_PER_ACT = {1: 3, 2: 4, 3: 3}

LINES = {
	1: {
		1: "你是否願意與眼前這個人結為伴侶......不論對方生病或是健康、富有或貧窮，始終忠於對方，直到離開世界？",
		2: "我願意......",
		3: "牽我的手，走我們的路，牽你的手，不怕艱苦。",
	},
	2: {
		1: "他們看著我帶另一半來，都不知道該說些什麼。看我餵對方吃飯，他們也覺得尷尬。",
		2: "我好累！我擔心的是自己想不開，我都覺得自己快要憂鬱症了！",
		3: "我真的受不了了！",
		4: "大姊，我懂......我想跟大姊說，其實你並不孤單。",
	},
	3: {
		1: "請跟著直覺抽一張牌。先不要看文字，只看圖像。",
		2: "照顧者常常給出太多，今天，讓我們回到「你自己」的身上。",
		3: "當你付出愛，也要讓愛回到自己身上。",
	},
}

def onSetupParameters(scriptOp):
	page = scriptOp.appendCustomPage('LineSchedule')

	def add(name, label, default):
		p = page.appendFloat(name, label=label)
		p[0].default = default
		p[0].val = default
		p[0].normMin = 0.0
		p[0].normMax = 150.0

	add('Act1line2start', 'Act 1 Line 2 Start (s into act)', 50.0)
	add('Act1line3start', 'Act 1 Line 3 Start (s into act)', 100.0)
	add('Act2line2start', 'Act 2 Line 2 Start (s into act)', 37.5)
	add('Act2line3start', 'Act 2 Line 3 Start (s into act)', 75.0)
	add('Act2line4start', 'Act 2 Line 4 Start (s into act)', 112.5)
	add('Act3line2start', 'Act 3 Line 2 Start (s into act)', 50.0)
	add('Act3line3start', 'Act 3 Line 3 Start (s into act)', 100.0)

	p = page.appendInt('Backgroundcode', label='Background Code (all lines)')
	p[0].default = 1
	p[0].val = 1
	p[0].normMin = 1
	p[0].normMax = 9

	return


def _line_thresholds(act, scriptOp):
	p = scriptOp.par
	if act == 1:
		return [p.Act1line2start.eval(), p.Act1line3start.eval()]
	if act == 2:
		return [p.Act2line2start.eval(), p.Act2line3start.eval(), p.Act2line4start.eval()]
	return [p.Act3line2start.eval(), p.Act3line3start.eval()]


def _current_line(act, scene_elapsed, scriptOp):
	line = 1
	for i, t in enumerate(_line_thresholds(act, scriptOp)):
		if scene_elapsed >= t:
			line = i + 2
	return line


def _seek_timeline_to(act, line, scriptOp):
	"""Move sceneTimer1's start_time so its elapsed lands at the start of
	(act, line). act is 1/2/3, line is 1-based."""
	st = op(SCENETIMER_PATH)
	stmod = op(SCENETIMER_CB_PATH).module
	if st is None or stmod is None:
		return False
	d1 = max(0.1, st.par.Scene1duration.eval())
	d2 = max(0.1, st.par.Scene2duration.eval())
	base = (0.0, 0.0, d1, d1 + d2)[act]
	if line <= 1:
		line_start = 0.0
	else:
		line_start = getattr(scriptOp.par, 'Act%dline%dstart' % (act, line)).eval()
	target_elapsed = base + line_start
	stmod._state['start_time'] = absTime.seconds - target_elapsed
	return True


def onCook(scriptOp):
	scriptOp.clear()
	scriptOp.numSamples = 1
	scriptOp.rate = 60

	st = op(SCENETIMER_PATH)
	if st is None:
		return

	active_scene_index = int(round(st['active_scene_index'].eval()))
	scene_elapsed = st['scene_elapsed_seconds'].eval()
	act = active_scene_index + 1  # 0/1/2 -> 1/2/3

	# --- rehearsal overrides (scene_director): Manualoverride already pins which
	# act is SHOWN, so the subtitle has to follow it or the two disagree - which is
	# exactly what happened when a manual "Act 1" test ran with td_act still 2.
	# Manuallines additionally pins the line, for stepping through the script.
	sd_comp = op(SD_PATH)
	manual_act = False
	try:
		if getattr(sd_comp.par, 'Manualoverride', None) is not None and sd_comp.par.Manualoverride.eval():
			act = {'scene1': 1, 'scene2': 2, 'scene3': 3}.get(str(sd_comp.par.Manualscene.eval()), act)
			manual_act = True
	except Exception:
		pass

	line = _current_line(act, scene_elapsed, scriptOp)
	manual_line = False
	try:
		if getattr(sd_comp.par, 'Manuallines', None) is not None and sd_comp.par.Manuallines.eval():
			line = max(1, min(LINES_PER_ACT.get(act, 1), int(sd_comp.par.Manualline.eval())))
			manual_line = True
	except Exception:
		pass
	bg = int(scriptOp.par.Backgroundcode.eval())
	code = act * 100 + line * 10 + bg

	sd = op(SD_PATH)
	sd.store('td_code', code)
	sd.store('td_act', act)
	sd.store('td_line', line)

	for name, val in [
		('td_act', float(act)),
		('td_line', float(line)),
		('td_bg', float(bg)),
		('td_code', float(code)),
	]:
		chan = scriptOp.appendChan(name)
		chan[0] = val

	text_dat = op(TEXT_DAT_PATH)
	if text_dat is not None:
		txt = LINES.get(act, {}).get(line, '')
		if text_dat.text != txt:
			text_dat.text = txt

	return


def onGetCookLevel(scriptOp):
	return CookLevel.ALWAYS
