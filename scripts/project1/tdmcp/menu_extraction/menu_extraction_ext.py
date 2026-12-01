import json
import os
import re
from datetime import datetime
from typing import Dict, List, Tuple

# Menus that enumerate live machine state rather than a fixed vocabulary:
# device menus (audio endpoints, DMX interfaces), installed fonts, and the
# screengrab window list. Cataloging them ships the extraction machine's
# session data (window titles, hardware GUIDs) and is wrong on every other
# install anyway. Issue #25.
#
# localaddress/targetaddress enumerate the extraction machine's own network
# interfaces. They slipped past this gate until #52: neither name was listed
# here, and a bare dotted-quad matches none of the value shapes below.
#
# Serial ports and audio output channels enumerate hardware too. An
# extraction on a Mac put /dev/cu.Bluetooth-Incoming-Port into seven serial
# menus and sixteen channel numbers into two audio ones (2026-11-14); a
# Windows extraction had always shipped that machine's com1 and com2.
SESSION_PAR_NAMES = {'device', 'font', 'localaddress', 'targetaddress', 'serialport'}
SESSION_MENU_PARS = {('screengrabTOP', 'source'),
					 ('audiodeviceoutCHOP', 'outputs'), ('audioplayCHOP', 'outputs'),
					 ('serialCHOP', 'port'), ('serialDAT', 'port'), ('hokuyoCHOP', 'port')}

# The catalog's layout. Raise it whenever the extractor records something new,
# so a release export can refuse a catalog an older extractor wrote: the build
# stamp alone passed one with no tuplet data (TouchDesigner/TDMCP#13).
#   1  menu entries by operator type
#   2  + _tuplets (component names), _pars (style and label of every
#        parameter), and the platform it was extracted on
CATALOG_FORMAT = 2
# Extract a release catalog on Windows. Some operators exist fully only there:
# a macOS extraction has no menus for the ZED and Kinect operators and a
# one-entry joystick menu.
RELEASE_PLATFORM = 'Windows'

# Value shapes that only occur in machine-derived menus. Catches dynamic
# menus the blocklists above don't know about yet; zero matches across the
# static catalog (verified against the full 2025.32820 extraction).
_SESSION_VALUE_RE = re.compile(
	r'\{[0-9a-fA-F]{8}-'  # audio endpoint GUID
	r'|\|\|'              # name||label||index device rows
	r'|[A-Za-z]:[/\\]'    # filesystem path
	r'|://'               # URL
	r'|@'                 # email/account
	r'| - '               # "Document - App" window title separator
	# A whole value that is an IP, so the next unknown network parameter can't
	# repeat #52. Loopback and 0.0.0.0 are universal, not machine-derived.
	r'|^(?!127\.|0\.0\.0\.0$)\d{1,3}(?:\.\d{1,3}){3}$'
	r'|^/dev/'            # a Unix device node (serial port)
	r'|^(?i:com)\d+$'     # a Windows serial port
)


def _delay_ref():
	"""Time reference for run(delayFrames=...).

	/ui/local/time is TouchDesigner's own UI clock and is independent of
	the root timeline, so it keeps counting while the project is paused,
	which is how TD sits for most of an editing session. /sys is not
	independent: measured on 2025.33230, a paused root froze /sys-referenced
	runs and plain delayMilliSeconds too, while /ui-referenced runs fired.
	None outside TD, where run() is stubbed anyway."""
	try:
		return op('/ui')
	except Exception:
		return None


def is_session_menu(op_type: str, par_name: str, values: List[str]) -> bool:
	"""True when a menu enumerates machine/session state (issue #25)."""
	if par_name in SESSION_PAR_NAMES or (op_type, par_name) in SESSION_MENU_PARS:
		return True
	return any(_SESSION_VALUE_RE.search(v) for v in values if isinstance(v, str))


def find_session_values(catalog: Dict[str, Dict[str, List[str]]]) -> List[Tuple[str, str]]:
	"""Return (op_type, par_name) pairs in a catalog that fail is_session_menu."""
	return [
		(op_type, par_name)
		for op_type, menus in catalog.items() if not op_type.startswith('_')
		for par_name, values in menus.items()
		if is_session_menu(op_type, par_name, values)
	]


def dump_catalog(catalog: dict) -> str:
	"""The catalog as JSON with one operator type per line, so a re-extraction
	diffs by operator and the file stays a third the size of indented JSON."""
	def line(key, value):
		return '{}: {}'.format(json.dumps(key), json.dumps(value, separators=(',', ':')))

	rows = []
	for key, value in catalog.items():
		if key in ('_tuplets', '_pars'):
			inner = ',\n'.join('  ' + line(k, v) for k, v in value.items())
			rows.append('{}: {{\n{}\n}}'.format(json.dumps(key), inner) if inner
						else '{}: {{}}'.format(json.dumps(key)))
		else:
			rows.append(line(key, value))
	return '{\n' + ',\n'.join(rows) + '\n}\n'


def catalog_release_problem(catalog: dict) -> str:
	"""Why this catalog must not ship in a release, or '' when it may."""
	meta = catalog.get('_metadata') or {}
	fmt = meta.get('format', 1)
	if not isinstance(fmt, int) or fmt < CATALOG_FORMAT:
		return ('the menu catalog is format {}, and this extractor writes format {}: '
				'it lacks data get_help needs'.format(fmt, CATALOG_FORMAT))
	if not catalog.get('_tuplets') or not catalog.get('_pars'):
		return 'the menu catalog has no tuplet or parameter data'
	platform = meta.get('extractedOn', 'unknown')
	if platform != RELEASE_PLATFORM:
		return ('the menu catalog was extracted on {}; a release catalog comes from {}, '
				'where every operator has its full menus'.format(platform, RELEASE_PLATFORM))
	return ''


def build_matches_stamp(stamp: str, build) -> bool:
	"""True when a catalog's extractedFrom stamp names the given TD build.

	Same substring check as the save_to_file.py staleness gate, so the
	extractor and the export gate agree on what "current" means.
	"""
	return str(build) in (stamp or '')


class MenuExtraction:
	"""Extracts menu values from all TD operator types for MCP get_help."""

	def __init__(self, ownerComp):
		self.ownerComp = ownerComp
		self._running = False
		self._queue = []
		self._results = {}
		self._tuplets = {}
		self._pars = {}
		self._pending_run = None

	@property
	def ProgressTable(self):
		return self.ownerComp.op('table_progress')

	# ------------------------------------------------------------------
	# Parameter callbacks
	# ------------------------------------------------------------------

	def onParPulse(self, par):
		if par.name == 'Extractall':
			self._start_full()
		elif par.name == 'Stop':
			self._stop()
		elif par.name == 'Reset':
			self._reset()
		elif par.name == 'Extractsingle':
			self._extract_single(self.ownerComp.par.Singletype.eval())

	# ------------------------------------------------------------------
	# Public API
	# ------------------------------------------------------------------

	def FindSessionValues(self, catalog: Dict[str, Dict[str, List[str]]]) -> List[Tuple[str, str]]:
		"""Promoted wrapper for the export gate in scripts/save_to_file.py."""
		return find_session_values(catalog)

	# ------------------------------------------------------------------
	# Data helpers
	# ------------------------------------------------------------------

	def CatalogReleaseProblem(self, catalog: dict) -> str:
		"""Promoted so the export harness can call
		op('menu_extraction').CatalogReleaseProblem(catalog) without reaching
		into this module."""
		return catalog_release_problem(catalog)

	def _get_all_op_types(self):
		"""Get all operator types from TDParameterHelp.json."""
		config = getattr(app, 'configFolder', None) or os.path.join(app.installFolder, 'Config')
		path = os.path.join(config, 'TDParameterHelp.json')
		with open(path) as f:
			data = json.load(f)
		types = []
		for family_ops in data.get('help', {}).values():
			types.extend(k for k in family_ops if k.strip())
		return sorted(types)

	def _get_processed(self):
		"""Get set of already-processed op types from progress table."""
		t = self.ProgressTable
		return set(t[r, 0].val for r in range(1, t.numRows))

	def _load_existing(self):
		"""Load existing menu_values.json, stripping metadata."""
		path = os.path.join(project.folder, 'TDMCP', 'data', 'menu_values.json')
		if os.path.exists(path):
			with open(path) as f:
				data = json.load(f)
			data.pop('_metadata', None)
			# Tuplet components ride in the same file under a reserved key
			# (see _extract_type); keep them beside the menus they belong to.
			self._tuplets = data.pop('_tuplets', None) or {}
			self._pars = data.pop('_pars', None) or {}
			return data
		self._tuplets, self._pars = {}, {}
		return {}

	def _existing_stamp(self) -> str:
		"""extractedFrom stamp of the on-disk catalog ('' when absent)."""
		path = os.path.join(project.folder, 'TDMCP', 'data', 'menu_values.json')
		try:
			with open(path) as f:
				return json.load(f).get('_metadata', {}).get('extractedFrom', '')
		except Exception:
			return ''

	def _save_results(self):
		"""Write sorted menu_values.json with metadata — atomically (#38), so
		a crash or concurrent read never sees a torn catalog."""
		output = dict(sorted(self._results.items()))
		output['_tuplets'] = dict(sorted(self._tuplets.items()))
		output['_pars'] = dict(sorted(self._pars.items()))
		output['_metadata'] = {
			'extractedFrom': 'TouchDesigner {}'.format(app.build),
			'extractedDate': datetime.now().strftime('%Y-%m-%d'),
			'extractedOn': str(getattr(app, 'osName', '') or 'unknown'),
			'format': CATALOG_FORMAT,
			'note': 'Menu values by operator type; under _tuplets the component '
					'names of every multi-value parameter; under _pars the style '
					'and label of every parameter. Re-extract when TD version changes.',
		}
		path = os.path.join(project.folder, 'TDMCP', 'data', 'menu_values.json')
		tmp = path + '.tmp'
		with open(tmp, 'w', encoding='utf-8') as f:
			f.write(dump_catalog(output))
		os.replace(tmp, path)

	def _record_progress(self, op_type, menu_count):
		self.ProgressTable.appendRow([op_type, menu_count])

	# ------------------------------------------------------------------
	# Extraction logic
	# ------------------------------------------------------------------

	def _extract_type(self, parent_comp, op_type):
		"""Create temp op, read menu pars, record results, destroy."""
		try:
			temp_op = parent_comp.create(getattr(td, op_type, None), 'temp')
		except Exception:
			self._record_progress(op_type, 0)
			return

		menus = {}
		for p in temp_op.pars():
			if not p.menuNames:
				continue
			names = list(p.menuNames)
			# Skip sized/tuple pars whose menuNames are just component par names
			if all(hasattr(temp_op.par, mn) for mn in names):
				continue
			# Skip toggles that report as menus (off/on)
			if set(names) == {'off', 'on'}:
				continue
			# Skip session/device-derived menus — window titles, audio
			# endpoints, installed fonts. Issue #25.
			if is_session_menu(op_type, p.name, names):
				continue
			menus[p.name] = names

		if menus:
			self._results[op_type] = menus
		elif op_type in self._results:
			del self._results[op_type]

		# Multi-value parameters and the names of their components, from the
		# live operator. TDParameterHelp.json types most of them 'XYZW', and so
		# does Par.style, whatever the real size: gridPOP's size has three
		# components and circlePOP's rad two, and get_help invented sizew and
		# radz from the type alone (TouchDesigner/TDMCP#13).
		tuplets = {}
		for p in temp_op.pars():
			group = p.tuplet
			if len(group) > 1 and p.tupletName not in tuplets:
				tuplets[p.tupletName] = [q.name for q in group]
		if tuplets:
			self._tuplets[op_type] = tuplets
		else:
			self._tuplets.pop(op_type, None)

		# Every parameter the operator really has: [style, label], with a
		# third element 1 for the Common page. Measured against 2025.33230,
		# TDParameterHelp.json typed 711 of 15,661 parameters differently from
		# the operator, listed 728 that do not exist, and omitted 766 that do.
		# get_help takes names and types from here when the running build is
		# the one this was extracted on, and keeps the JSON for summaries.
		pars = {}
		for p in temp_op.pars():
			if p.tupletName in pars:
				continue
			page = getattr(getattr(p, 'page', None), 'name', '')
			entry = [str(p.style), p.label]
			if page == 'Common':
				entry.append(1)
			pars[p.tupletName] = entry
		if pars:
			self._pars[op_type] = pars
		else:
			self._pars.pop(op_type, None)

		self._record_progress(op_type, len(menus))
		temp_op.destroy()

	# ------------------------------------------------------------------
	# Full extraction
	# ------------------------------------------------------------------

	def _start_full(self):
		if self._running:
			self._update_status('Already running')
			return
		all_types = self._get_all_op_types()
		# A catalog stamped by a different TD build must be rebuilt from
		# scratch: the progress table persists in the .toe, so it would
		# otherwise mark every type done and _save_results() would re-stamp
		# the untouched stale catalog with the current build — forging its
		# way past the export staleness gate. Starting empty (not merging
		# _load_existing) also drops op types the new build removed.
		stale = not build_matches_stamp(self._existing_stamp(), app.build)
		if stale:
			self._reset()
		processed = self._get_processed()
		self._queue = [t for t in all_types if t not in processed]
		if stale:
			self._results, self._tuplets, self._pars = {}, {}, {}
		else:
			self._results = self._load_existing()
		total = len(all_types)
		done = len(processed)
		self.ownerComp.par.Total = total
		self.ownerComp.par.Processed = done
		self._running = True
		self._update_status('Running ({}/{})'.format(done, total))
		self._process_next_batch()

	def _process_next_batch(self):
		if not self._running:
			return
		if not self._queue:
			self._save_results()
			self._update_status('Complete')
			self._running = False
			return

		# Clamp to a positive integer (#38): zero/negative would slice an empty
		# batch and reschedule forever without draining the queue.
		try:
			batch_size = max(1, int(self.ownerComp.par.Batchsize.eval()))
		except (TypeError, ValueError):
			batch_size = 10
		batch = self._queue[:batch_size]
		self._queue = self._queue[batch_size:]
		if not batch:  # no progress possible — never reschedule on a stall
			self._update_status('Error: batch made no progress')
			self._running = False
			return

		temp = self.ownerComp.create(baseCOMP, 'temp_extract')
		errors = []
		for op_type in batch:
			try:
				self._extract_type(temp, op_type)
			except Exception as e:
				errors.append('{}: {}'.format(op_type, e))
		temp.destroy()

		processed = self.ownerComp.par.Processed.eval() + len(batch)
		total = self.ownerComp.par.Total.eval()
		self.ownerComp.par.Processed = processed
		err_str = ' ({} errors)'.format(len(errors)) if errors else ''
		self._update_status('Running ({}/{}){}'. format(processed, total, err_str))

		self._save_results()
		self._pending_run = run("args[0]._process_next_batch()", self, delayRef=_delay_ref(), delayFrames=2)

	# ------------------------------------------------------------------
	# Single extraction
	# ------------------------------------------------------------------

	def _extract_single(self, op_type):
		"""Re-extract one operator type and update JSON."""
		if self._running:
			# A full run shares _results, the temp comp name, the progress
			# table, and the JSON file — running both concurrently corrupts
			# all four (#38).
			self._update_status('Full extraction running — stop it before extracting a single type')
			return
		if not op_type:
			self._update_status('No type specified')
			return
		# _save_results stamps the catalog with the RUNNING build, so patching
		# one type into a catalog extracted under a different build would
		# re-stamp ~700 stale types as current and forge the release
		# staleness gate. Refuse — same philosophy as _start_full's reset.
		stamp = self._existing_stamp()
		if stamp and not build_matches_stamp(stamp, app.build):
			self._update_status(
				'Catalog stamped from "{}" but running {} — run Extractall '
				'first'.format(stamp, app.build))
			return
		self._results = self._load_existing()
		temp = self.ownerComp.create(baseCOMP, 'temp_extract')
		try:
			# Remove old progress entry
			t = self.ProgressTable
			for r in range(t.numRows - 1, 0, -1):
				if t[r, 0].val == op_type:
					t.deleteRow(r)
			self._extract_type(temp, op_type)
			self._save_results()
			count = len(self._results.get(op_type, {}))
			self._update_status('Updated {} ({} menus)'.format(op_type, count))
		except Exception as e:
			self._update_status('Error: {}'.format(e))
		finally:
			temp.destroy()

	# ------------------------------------------------------------------
	# Controls
	# ------------------------------------------------------------------

	def _kill_pending(self):
		"""Invalidate a scheduled batch callback so a stopped/reset run can't
		be resurrected by an in-flight run() (#38)."""
		if self._pending_run is not None:
			try:
				self._pending_run.kill()
			except Exception:
				pass
			self._pending_run = None

	def _stop(self):
		self._running = False
		self._kill_pending()
		self._update_status('Paused')

	def _reset(self):
		self._running = False
		self._kill_pending()
		self._queue = []
		self._results = {}
		self._tuplets = {}
		self._pars = {}
		t = self.ProgressTable
		t.clear()
		t.appendRow(['optype', 'menucount'])
		self.ownerComp.par.Processed = 0
		self.ownerComp.par.Total = 0
		self._update_status('Idle')

	def _update_status(self, msg):
		self.ownerComp.par.Status = msg
