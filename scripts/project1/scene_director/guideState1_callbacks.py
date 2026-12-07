"""
Script CHOP Callbacks - scene_director/guideState1

The visitor now watches this screen, so each step that needs an action from
them has a one-line hint at the bottom of the frame. A hint only appears when
the visitor has been on that step for Idleseconds without getting it done,
and fades out the moment they do - someone who already knows what to do never
sees one.

Steps, in the order the piece asks for them:
  Act 1  read the vows into the microphone      (voiceOut1 speaking)
         palms together in front of the chest   (handPose1 hands_joined_strict)
  Act 2  pinch the light in the bowl            (feedingState1 carrying)
         bring it to the mouth                  (feedingState1 feeding_count)
         shout the line                         (feedingState1 shouted)
         press both hands slowly down           (wearinessState1 cloud_alpha)
  Act 3  pinch one of the four cards            (cardState1 picked)
         put it into the slot on the table      (cardLockState1 locked)
         embrace yourself                       (embraceState1 embraced)

The text is written straight into guideText1 / guideShadowText1 and is only
swapped while the line is invisible, so a hint never changes under the eye.

Outputs:
  alpha   0..1 hint opacity (drives guideFade1)
  step    index of the hint being shown (0 = none), for debugging

me - this DAT
scriptOp - the OP which is cooking
"""

SD = '/project1/scene_director'
VOICE = '/project1/voice_sense/voiceOut1'
HANDPOSE = '/project1/care_first_state/hand_pose_detection/handPose1'
FEED = '/project1/care_second_state/feeding_state/feedingState1'
WEARY = '/project1/care_second_state/feeding_state/wearinessState1'
CARD = '/project1/care_third_state/card_sense/cardState1'
LOCK = '/project1/care_third_state/card_sense/cardLockState1'
PHASE = '/project1/care_third_state/card_sense/act3PhaseState1'
EMBRACE = '/project1/care_third_state/embrace_sense/embraceState1'

HINTS = {
	'a1_speak': '對著麥克風，唸出誓詞',
	'a1_join': '雙手在胸前合十',
	'a2_scoop': '伸手捏起碗裡的光',
	'a2_mouth': '把光送到嘴邊',
	'a2_shout': '大聲喊出「我真的受不了了！」',
	'a2_press': '雙手慢慢往下壓',
	'a3_pick': '伸手捏起一張牌',
	'a3_place': '把牌放進桌上的牌槽',
	'a3_embrace': '雙手抱住自己',
}
ORDER = list(HINTS)

_state = {
	'act': None,
	'joined': False,
	'spoken': 0.0,      # seconds of speech heard this act
	'key': None,        # (step, progress token) currently waiting
	'since': None,      # when that key became current
	'shown': '',        # step whose text is in the TOPs
	'alpha': 0.0,
	'last_time': None,
}


def onSetupParameters(scriptOp):
	page = scriptOp.appendCustomPage('Guide')
	p = page.appendToggle('Enable', label='Show Hints')
	p[0].default = True
	p[0].val = True
	p = page.appendFloat('Idleseconds', label='Show After Stuck For (s)')
	p[0].default = 6.0
	p[0].val = 6.0
	p[0].normMin = 0.0
	p[0].normMax = 20.0
	p = page.appendFloat('Fadeseconds', label='Fade In / Out (s)')
	p[0].default = 0.8
	p[0].val = 0.8
	p[0].normMin = 0.0
	p[0].normMax = 3.0
	return


def _ch(path, name, default=0.0):
	o = op(path)
	c = o[name] if o is not None else None
	return c.eval() if c is not None else default


def _current_step(act, dt):
	"""(step, progress token, extra wait) the visitor is on, or None."""
	if act == 1:
		if _ch(HANDPOSE, 'hands_joined_strict') > 0.5:
			_state['joined'] = True
		if _ch(VOICE, 'speaking') > 0.5:
			_state['spoken'] += dt
		if _state['spoken'] < 1.5:
			return ('a1_speak', 0, 0.0)
		return None if _state['joined'] else ('a1_join', 0, 0.0)
	if act == 2:
		feed = op(FEED)
		if (feed is not None and feed.fetch('burst_pub', 0.0) > 0.5 and feed.fetch('shouted_pub', 0.0) < 0.5
				and int(round(_ch(SD + '/lineTrack1', 'td_line'))) == int(feed.par.Burstonline.eval())):
			return ('a2_shout', 0, 0.0)
		if _ch(WEARY, 'cloud_alpha') > 0.3:
			# the press only counts once the outburst has been held for Burstholdseconds
			w = op(WEARY)
			hold = w.par.Burstholdseconds.eval() if (w is not None and hasattr(w.par, 'Burstholdseconds')) else 0.0
			return ('a2_press', 0, hold)
		if _ch(WEARY, 'weary') < 0.5:
			count = int(round(_ch(FEED, 'feeding_count')))
			if _ch(FEED, 'carrying') > 0.5:
				return ('a2_mouth', count, 0.0)
			return ('a2_scoop', count, 0.0)
		return None
	if act == 3:
		if _ch(LOCK, 'locked') > 0.5:
			if _ch(PHASE, 'landed') > 0.5 and _ch(EMBRACE, 'embraced') < 0.5:
				return ('a3_embrace', 0, 0.0)
			return None
		if _ch(CARD, 'picked') < 0.5:
			return ('a3_pick', 0, 0.0)
		return ('a3_place', 0, 0.0)
	return None


def _set_text(step):
	txt = HINTS.get(step, '')
	for name in ('guideText1', 'guideShadowText1'):
		t = op(SD + '/' + name)
		if t is not None and t.par.text.eval() != txt:
			t.par.text = txt
	_state['shown'] = step


def onCook(scriptOp):
	scriptOp.clear()
	scriptOp.numSamples = 1
	scriptOp.rate = 60

	now = absTime.seconds
	dt = 0.0 if _state['last_time'] is None else max(0.0, min(0.1, now - _state['last_time']))
	_state['last_time'] = now

	act = int(round(_ch(SD + '/lineTrack1', 'td_act')))
	if act != _state['act']:
		_state['act'] = act
		_state['joined'] = False
		_state['spoken'] = 0.0
		_state['key'] = None
	standby = _ch(SD + '/standbyState1', 'standby') > 0.5

	want = ''
	try:
		cur = None if (standby or not scriptOp.par.Enable.eval()) else _current_step(act, dt)
		if cur is None:
			_state['key'] = None
		else:
			step, token, extra = cur
			if _state['key'] != (step, token):
				_state['key'] = (step, token)
				_state['since'] = now
			if now - _state['since'] >= scriptOp.par.Idleseconds.eval() + extra:
				want = step
	except Exception as e:
		scriptOp.store('last_error', '[t=%.1fs] %s' % (absTime.seconds, e))

	# fade out before swapping the text, fade in once the right text is up
	fade = scriptOp.par.Fadeseconds.eval()
	step_amt = 1.0 if fade <= 0.0 else dt / fade
	if want and want == _state['shown']:
		_state['alpha'] = min(1.0, _state['alpha'] + step_amt)
	else:
		_state['alpha'] = max(0.0, _state['alpha'] - step_amt)
		if _state['alpha'] <= 0.0 and want != _state['shown']:
			_set_text(want)

	for name, val in [
		('alpha', _state['alpha']),
		('step', float(ORDER.index(_state['shown']) + 1) if _state['shown'] in HINTS else 0.0),
	]:
		chan = scriptOp.appendChan(name)
		chan[0] = val
	return


def onGetCookLevel(scriptOp):
	return CookLevel.ALWAYS
