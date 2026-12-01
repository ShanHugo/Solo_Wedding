"""Update to the latest published TDMCP release, from the About page.

Update (pulse) checks GitHub's latest release and reports in Update Status. If
the release is newer than this build, it asks before doing anything, then:

1. downloads the release's tdmcp.json manifest and tdmcp.tox to a temp dir,
2. refuses a .tox whose SHA-256 differs from the manifest, or one saved by a
   newer TouchDesigner than the one running (it would not load),
3. loads it beside this component under a temporary name, inactive,
4. copies every user-owned setting across, deletes this component and gives
   the new one its name and place, and turns the server back on if it was on.

The component stays embedded: nothing here writes externaltox, and the new
component's init clears it anyway (MCPServerExt._DropExternalToxLink).

A private repo answers 404 without credentials, so a token is read from the
TDMCP_GITHUB_TOKEN environment variable — never from a parameter, which would
be saved into the user's .toe.

For development, TDMCP_UPDATE_SOURCE names a folder holding an export's
tdmcp.json and tdmcp.tox, such as the dev repo itself; Update then reads the
pair from there instead of GitHub and goes through the same checks and the
same swap, so every test project on the machine takes the latest export in
one click. Only a newer version is installed, from either source. The
environment again, for the same reason as the token.

Nothing runs unless the user pulses Update: no check at startup.
"""
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

REPO = 'TouchDesigner/TDMCP'
RELEASE_API = 'https://api.github.com/repos/{repo}/releases/latest'
TOX_ASSET = 'tdmcp.tox'
MANIFEST_ASSET = 'tdmcp.json'
# Releases up to 1.1.57 named them TDMCP.tox and TDMCP.json, and components up
# to 1.1.57 download only those names, so releases attach both for a while.
# This side reads the lowercase name first and falls back to the old one.
LEGACY_NAMES = {TOX_ASSET: 'TDMCP.tox', MANIFEST_ASSET: 'TDMCP.json'}
TOKEN_ENV = 'TDMCP_GITHUB_TOKEN'
SOURCE_ENV = 'TDMCP_UPDATE_SOURCE'
SKIP_STYLES = ('Pulse', 'Header')
_VERSION = re.compile(r'(\d+)\.(\d+)\.(\d+)(?:-dev(?:\.(\d+))?)?')


# -- pure helpers (unit-tested) ---------------------------------------------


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


def version_key(v):
    """Sort key for X.Y.Z and X.Y.Z-dev[.N]; None for anything else.

    A clean release sorts above every -dev.N of the same X.Y.Z, and a bare
    -dev counts as -dev.0 — the same rules the export uses to count builds.
    """
    m = _VERSION.fullmatch((v or '').strip())
    if not m:
        return None
    major, minor, patch, dev = m.groups()
    is_dev = '-dev' in v
    return (int(major), int(minor), int(patch),
            0 if is_dev else 1, int(dev or 0))


def build_key(b):
    """'2025.33070' -> (2025, 33070); None when unparseable."""
    try:
        return tuple(int(x) for x in str(b).split('.'))
    except ValueError:
        return None


def is_newer(latest, current):
    lk, ck = version_key(latest), version_key(current)
    return lk is not None and ck is not None and lk > ck


def check_manifest(manifest, tox_bytes, tag, running_build):
    """Why this download must not be loaded, or None when it is fine."""
    if manifest.get('version') != tag:
        return 'manifest is for {}, release is {}'.format(manifest.get('version'), tag)
    if hashlib.sha256(tox_bytes).hexdigest() != manifest.get('sha256'):
        return 'tdmcp.tox does not match the release checksum'
    need, have = build_key(manifest.get('saveBuild')), build_key(running_build)
    if need is None or have is None:
        return 'cannot compare TouchDesigner builds ({} vs {})'.format(
            manifest.get('saveBuild'), running_build)
    if need > have:
        return 'release needs TouchDesigner {} or newer; this is {}'.format(
            manifest.get('saveBuild'), running_build)
    return None


def source_folder(env=os.environ):
    """The folder TDMCP_UPDATE_SOURCE names, or None: Update then reads GitHub."""
    return env.get(SOURCE_ENV, '').strip() or None


def local_release(folder):
    """A release-shaped record for an export folder: the manifest's version
    is the tag, and _asset reads the files from the folder. Raises
    FileNotFoundError when the manifest is missing."""
    manifest = json.loads(_folder_file(Path(folder), MANIFEST_ASSET).read_bytes())
    return {'tag_name': manifest.get('version'), 'folder': str(folder)}


def _folder_file(folder, name):
    """`name` in `folder`, or its pre-1.1.58 name when only that exists."""
    path = folder / name
    legacy = LEGACY_NAMES.get(name)
    if not path.exists() and legacy and (folder / legacy).exists():
        return folder / legacy
    return path


def describe(release):
    """'release 1.1.57', or '1.1.57-dev.23 in <folder>' for a folder source."""
    tag = (release.get('tag_name') or '').strip()
    folder = release.get('folder')
    return '{} in {}'.format(tag, folder) if folder else 'release {}'.format(tag)


def capture_settings(comp):
    """Values the user owns: everything not read-only, a pulse or on About."""
    saved = {}
    for p in comp.customPars:
        if p.readOnly or p.style in SKIP_STYLES or p.page.name == 'About':
            continue
        if p.mode == ParMode.EXPRESSION:
            saved[p.name] = ('expr', p.expr)
            continue
        val = p.eval()
        if isinstance(val, OP):
            # A reference into the old component is the .tox's own default.
            if val.path.startswith(comp.path + '/'):
                continue
            val = val.path
        saved[p.name] = ('val', val)
    return saved


def restore_settings(comp, saved):
    for name, (kind, v) in saved.items():
        p = getattr(comp.par, name, None)
        if p is None or name == 'Active':
            continue
        if kind == 'expr':
            p.expr = v
        else:
            p.val = v if v is not None else ''


# -- network ----------------------------------------------------------------

def _get(url, ctx, accept='application/vnd.github+json', timeout=15):
    req = Request(url, headers={'Accept': accept, 'User-Agent': 'TDMCP-updater'})
    token = os.environ.get(TOKEN_ENV, '').strip()
    if token:
        # Unredirected: asset downloads redirect to a signed storage URL that
        # rejects a request carrying GitHub credentials.
        req.add_unredirected_header('Authorization', 'Bearer ' + token)
    with (urlopen(req, timeout=timeout, context=ctx) if ctx
          else urlopen(req, timeout=timeout)) as r:
        return r.read()


def _latest_release(ctx):
    folder = source_folder()
    if folder:
        return local_release(folder)
    return json.loads(_get(RELEASE_API.format(repo=REPO), ctx))


def _asset(release, name, ctx):
    """One release asset by name: read from a folder source, else downloaded
    through the API URL, which works for private repos too."""
    if release.get('folder'):
        return _folder_file(Path(release['folder']), name).read_bytes()
    assets = {a.get('name'): a for a in release.get('assets') or []}
    for candidate in (name, LEGACY_NAMES.get(name)):
        if candidate and candidate in assets:
            return _get(assets[candidate]['url'], ctx, accept='application/octet-stream', timeout=60)
    raise ValueError('release {} has no {}'.format(release.get('tag_name'), name))


def _reason(exc):
    if isinstance(exc, FileNotFoundError):
        return 'missing {} ({})'.format(exc.filename, SOURCE_ENV)
    if isinstance(exc, HTTPError):
        if exc.code == 404:
            return 'no published release found (private repo? set {})'.format(TOKEN_ENV)
        return 'GitHub answered {}'.format(exc.code)
    if isinstance(exc, URLError):
        return str(exc.reason)
    return str(exc)


# -- TD entry points --------------------------------------------------------

def _status(comp, text):
    par = getattr(comp.par, 'Updatestatus', None)
    if par is not None:
        par.val = text


def update(comp):
    """Update pulse. Reports first, then defers the network call one frame so
    the status is visible while it runs."""
    _status(comp, 'Checking for updates...')
    run(_check, comp.path, delayRef=_delay_ref(), delayFrames=1)


def _check(path):
    comp = op(path)
    if comp is None:
        return
    current = comp.par.Version.eval()
    # TD's bundled OpenSSL finds no CA bundle; skills_installer already knows
    # the workaround. Module DATs cannot import each other, so go via the COMP.
    ctx = comp.mod.skills_installer._ssl_context()
    try:
        release = _latest_release(ctx)
    except Exception as e:
        _status(comp, 'Check failed: ' + _reason(e))
        return
    tag = (release.get('tag_name') or '').strip()
    if version_key(tag) is None:
        _status(comp, 'Latest release has an unexpected tag: {!r}'.format(tag))
        return
    if not is_newer(tag, current):
        _status(comp, 'Up to date: {} (latest {})'.format(current, describe(release)))
        return
    _status(comp, 'Update available: {} (you have {})'.format(describe(release), current))
    choice = ui.messageBox(
        'Update TDMCP',
        'Replace TDMCP {} with {}?\n\nYour settings are kept. The server '
        'restarts, so connected agents must reconnect, and the change is '
        'part of your project only once you save it.'.format(current, describe(release)),
        buttons=['Not now', 'Update'])
    if choice == 1:
        _install(comp, release, tag, ctx)


def _install(comp, release, tag, ctx):
    tmp = tempfile.mkdtemp(prefix='tdmcp-update-')
    try:
        try:
            manifest = json.loads(_asset(release, MANIFEST_ASSET, ctx))
            tox = _asset(release, TOX_ASSET, ctx)
        except Exception as e:
            _status(comp, 'Download failed: ' + _reason(e))
            return
        problem = check_manifest(manifest, tox, tag, app.build)
        if problem:
            _status(comp, 'Not updated: ' + problem)
            return
        path = Path(tmp) / TOX_ASSET
        path.write_bytes(tox)
        _swap(comp, str(path), tag)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _swap(comp, tox_path, tag):
    """Load first, delete last: a .tox that fails to load leaves this one."""
    name, parent, old_ver = comp.name, comp.parent(), comp.par.Version.eval()
    saved = capture_settings(comp)
    fresh = parent.loadTox(tox_path)
    fresh.name = name + '_update'
    fresh.nodeX, fresh.nodeY = comp.nodeX, comp.nodeY
    fresh.color = comp.color
    restore_settings(fresh, saved)
    active = saved.get('Active', ('val', False))[1]
    comp.destroy()          # this module's own DAT goes with it; nothing below needs it
    fresh.name = name
    _status(fresh, 'Updated {} -> {}'.format(old_ver, tag))
    # A frame later: in the loadTox frame the parameter callbacks have not
    # cooked, so the restored settings never reached the generated commands
    # and scope menu, and a server switched on there can be lost.
    later = "c = op({!r}); c.ext.MCPServerExt._RefreshSkillsUI()".format(fresh.path)
    if active:
        later += "; c.par.Active = True"
    run(later, delayRef=_delay_ref(), delayFrames=2)
