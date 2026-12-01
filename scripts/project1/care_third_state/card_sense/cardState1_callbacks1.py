"""
Script CHOP Callbacks - card_sense/cardState1

First action of Act 3: pick one of four cards and place it on the table.
Reuses Act 2's single-hand pinch/grab detector (bowl_zone/handGrab1) rather
than spinning up another MediaPipe instance, since Act 2 and Act 3 never
run concurrently (scene_director shows one scene at a time).

  1. four cards (A-D) lie in a row above the table (Deck page pars); the
     card under the hand lights up (hover)
  2. a pinch that STARTS over a card picks that card - it follows the hand,
     and the other three fade out. A pinch started anywhere else does
     nothing until a card has been picked
  3. releasing the pinch "places" the card at the release position; once a
     card is picked, pinching again anywhere picks it back up
  4. cardLockState1 locks it once it is placed near the table slot

The deck geometry lives here so the picking test and cardDeck1's drawing
read the same numbers: centres are in screen fraction (0..1, 1 = top),
card size in screen-height units (cardSlot1's 0.11 x 0.19 of the
width, so a placed card fills the slot exactly).

Outputs:
  carrying  - 1.0 while the card is being actively drawn/held
  placed    - 1.0 once a card has been placed (stays 1 until a new draw starts)
  card_x, card_y - current display position of the card (hand pos while
                    carrying, frozen release pos once placed)
  picked    - 0 before a pick, then 1-4 for cards A-D (latched for the act)
  hover     - 0-4, the card under the hand while nothing is picked yet
  hover1..hover4 - eased 0..1 highlight per card
  pick_fade - 0..1, eases in after the pick; fades the other three cards out

me - this DAT
scriptOp - the OP which is cooking
"""

HAND_PATH = '/project1/care_third_state/card_sense/selectHandGrab1'
SWITCH_PATH = '/project1/scene_director/switchScene1'
ACTIVE_SCENE_INDICES = (2,)  # Act 3 only - see gate note in onCook

_state = {
	'was_active': False,
	'carrying': False,
	'placed': False,
	'card_x': 0.5,
	'card_y': 0.5,
	'picked': 0,
	'picked_at': None,
	'prev_grab': False,
	'hover_s': [0.0, 0.0, 0.0, 0.0],
	'last_time': None,
}


def onSetupParameters(scriptOp):
	page = scriptOp.appendCustomPage('Deck')

	def add(name, label, default, lo, hi):
		p = page.appendFloat(name, label=label)
		p[0].default = default
		p[0].val = default
		p[0].normMin = lo
		p[0].normMax = hi

	add('Deckcentery', 'Card Row Centre Y (fraction, 1 = top)', 0.76, 0.4, 0.95)
	add('Deckspacing', 'Card Spacing (fraction of width)', 0.15, 0.05, 0.25)
	add('Cardwidth', 'Card Width (screen-height units)', 0.196, 0.05, 0.4)
	add('Cardheight', 'Card Height (screen-height units)', 0.338, 0.05, 0.6)
	add('Pickmargin', 'Pick Area Scale (1 = card outline)', 1.25, 1.0, 2.0)
	add('Pickfadeseconds', 'Other Cards Fade Out (s)', 0.8, 0.0, 3.0)
	return


def deck_centers(scriptOp):
	cy = scriptOp.par.Deckcentery.eval()
	sp = scriptOp.par.Deckspacing.eval()
	return [(0.5 + (i - 1.5) * sp, cy) for i in range(4)]


def _hover(scriptOp, hand_x, hand_y):
	"""1-4 for the card under the hand, else 0."""
	aspect = 16.0 / 9.0
	m = scriptOp.par.Pickmargin.eval()
	hx = 0.5 * scriptOp.par.Cardwidth.eval() / aspect * m
	hy = 0.5 * scriptOp.par.Cardheight.eval() * m
	for i, (cx, cy) in enumerate(deck_centers(scriptOp)):
		if abs(hand_x - cx) <= hx and abs(hand_y - cy) <= hy:
			return i + 1
	return 0


def _reset():
	_state['carrying'] = False
	_state['placed'] = False
	_state['card_x'] = 0.5
	_state['card_y'] = 0.5
	_state['picked'] = 0
	_state['picked_at'] = None
	_state['prev_grab'] = False
	_state['hover_s'] = [0.0, 0.0, 0.0, 0.0]


def _publish(scriptOp, hover):
	now = absTime.seconds
	fade_s = max(1e-3, scriptOp.par.Pickfadeseconds.eval())
	pick_fade = 0.0 if _state['picked_at'] is None else min(1.0, (now - _state['picked_at']) / fade_s)
	chans = [
		('carrying', 1.0 if _state['carrying'] else 0.0),
		('placed', 1.0 if _state['placed'] else 0.0),
		('card_x', _state['card_x']),
		('card_y', _state['card_y']),
		('picked', float(_state['picked'])),
		('hover', float(hover)),
		('pick_fade', pick_fade),
	]
	chans += [('hover%d' % (i + 1), v) for i, v in enumerate(_state['hover_s'])]
	for name, val in chans:
		chan = scriptOp.appendChan(name)
		chan[0] = val


def onCook(scriptOp):
	scriptOp.clear()
	scriptOp.numSamples = 1
	scriptOp.rate = 60

	now = absTime.seconds
	dt = 0.0 if _state['last_time'] is None else max(0.0, min(0.1, now - _state['last_time']))
	_state['last_time'] = now

	# gate: handGrab1 is shared with Act 2, where pinching the bowl light (it sits
	# almost exactly over this card slot on screen) used to register as drawing and
	# placing the card - locking Act 3 before Act 3 ever started
	sw = op(SWITCH_PATH)
	active = sw is None or int(round(sw.par.index.eval())) in ACTIVE_SCENE_INDICES
	if active and not _state['was_active']:
		# entering Act 3: always start from an undrawn card
		_reset()
	_state['was_active'] = active
	if not active:
		_publish(scriptOp, 0)
		return

	hover = 0
	try:
		hand = op(HAND_PATH)
		hand_active = hand['hand_active'].eval() if hand is not None else 0.0
		grab_active = hand['grab_active'].eval() if hand is not None else 0.0
		hand_x = hand['hand_x'].eval() if hand is not None else 0.5
		hand_y = hand['hand_y'].eval() if hand is not None else 0.5

		present = hand_active > 0.5
		grabbing = present and grab_active > 0.5
		if present and _state['picked'] == 0:
			hover = _hover(scriptOp, hand_x, hand_y)
		pinch_started = grabbing and not _state['prev_grab']
		_state['prev_grab'] = grabbing

		if grabbing:
			if not _state['carrying']:
				if _state['picked'] == 0:
					# only a pinch that starts on a card draws it
					if pinch_started and hover:
						_state['picked'] = hover
						_state['picked_at'] = now
						_state['carrying'] = True
						_state['placed'] = False
				else:
					_state['carrying'] = True
					_state['placed'] = False
			if _state['carrying']:
				_state['card_x'] = hand_x
				_state['card_y'] = hand_y
		elif _state['carrying']:
			_state['carrying'] = False
			_state['placed'] = True
	except Exception as e:
		scriptOp.store('last_error', '[t=%.1fs] %s' % (absTime.seconds, e))

	# eased highlight, so the card under the hand brightens rather than snaps
	k = min(1.0, dt * 10.0)
	for i in range(4):
		target = 1.0 if hover == i + 1 else 0.0
		_state['hover_s'][i] += (target - _state['hover_s'][i]) * k

	_publish(scriptOp, hover)
	return


def onGetCookLevel(scriptOp):
	return CookLevel.ALWAYS
