"""Per-user runtime state locations for TDMCP (#68).

Nothing TDMCP writes at runtime belongs beside the project. A never-saved
project reports TouchDesigner's launch directory as project.folder (the
Desktop, for a user who double-clicks the icon), so a fresh drop of the
component used to leave a hidden folder there before Active was even on.

One folder, beside TouchDesigner's own preferences folder so a TD major
upgrade does not orphan it, and never cloud-synced:

    Windows   %LOCALAPPDATA%/Derivative/TDMCP
    macOS     ~/Library/Application Support/Derivative/TDMCP

Layout, keyed by server port because MCP clients cache their registration per
server URL, not per project (two components on different ports never share;
two projects on one port intentionally do):

    <home>/oauth_clients_<port>.json     client registrations (#46; public PKCE ids, no secrets)
    <home>/oauth_tokens_<port>.json      live access tokens (#60; secrets, 0600 where honoured)
    <home>/logs/tdmcp_<port>.log (+.1)   per-port event log (#52)
    <home>/cache/<port>/                 view_operator captures, pruned on server start

It is the one TDMCP-owned location on the machine; "delete this folder" resets
everything, tokens included.

`app` is a TouchDesigner global looked up at call time, so this module imports
under pytest and tests assign `paths.app` to a stand-in. Every path is
forward-slashed, as TD reports its own.
"""
import os
import shutil
import sys

VENDOR_DIRNAME = 'Derivative'
APP_DIRNAME = 'TDMCP'
# The pre-#68 sidecar beside the project. Read exactly once, by
# import_legacy_store, never written. The only place the string may appear in
# TDMCP/*.py (TestSourceHygiene pins this).
LEGACY_STORE_RELPATH = '.tdmcp/oauth_clients.json'


def join(*parts):
    """os.path.join with forward slashes (same contract as tools_view._join_posix)."""
    return os.path.join(*parts).replace('\\', '/')


def _preferences_folder():
    """app.preferencesFolder, or '' outside TD or when the lookup raises.

    Trailing separators stripped so dirname() steps out of TouchDesigner099."""
    try:
        value = app.preferencesFolder  # noqa: F821 — TD global
    except Exception:
        return ''
    if not isinstance(value, str):
        return ''
    return value.replace('\\', '/').rstrip('/')


def fallback_home(platform=None, environ=None, expanduser=None):
    """Home when TD's preferences folder is unavailable. Injectable for tests."""
    platform = platform or sys.platform
    environ = os.environ if environ is None else environ
    expanduser = expanduser or os.path.expanduser
    if platform.startswith('win'):
        base = environ.get('LOCALAPPDATA') or join(expanduser('~'), 'AppData', 'Local')
    elif platform == 'darwin':
        base = join(expanduser('~'), 'Library', 'Application Support')
    else:
        base = environ.get('XDG_DATA_HOME') or join(expanduser('~'), '.local', 'share')
    return join(base, VENDOR_DIRNAME, APP_DIRNAME)


def home():
    """<dirname(app.preferencesFolder)>/TDMCP, else fallback_home().

    Never raises, never creates."""
    prefs = _preferences_folder()
    if prefs:
        parent = os.path.dirname(prefs)
        if parent:
            return join(parent, APP_DIRNAME)
    return fallback_home()


def _port_key(port):
    """str(int(port)) within 1..65535; ValueError otherwise, so a junk Port can
    never shape a filename."""
    try:
        n = int(port)
    except (TypeError, ValueError):
        raise ValueError('port must be an integer, got {!r}'.format(port))
    if not 1 <= n <= 65535:
        raise ValueError('port out of range: {}'.format(n))
    return str(n)


def oauth_store_path(port):
    """<home>/oauth_clients_<port>.json"""
    return join(home(), 'oauth_clients_{}.json'.format(_port_key(port)))


def token_store_path(port):
    """<home>/oauth_tokens_<port>.json: live access tokens (#60). Secrets, so
    the file is written 0600 where the OS honours it; the home itself is a
    per-user folder on both platforms."""
    return join(home(), 'oauth_tokens_{}.json'.format(_port_key(port)))


def log_path(port):
    """<home>/logs/tdmcp_<port>.log (rotation appends .1)"""
    return join(home(), 'logs', 'tdmcp_{}.log'.format(_port_key(port)))


def image_cache_dir(port):
    """<home>/cache/<port>"""
    return join(home(), 'cache', _port_key(port))


def legacy_store_path(project_folder):
    """<project_folder>/.tdmcp/oauth_clients.json — the pre-#68 location."""
    return join(str(project_folder), LEGACY_STORE_RELPATH)


def ensure_dir(path):
    """os.makedirs(exist_ok=True); returns path.

    OSError propagates: callers decide how to surface it (MCPServerExt notes it
    once in Configstatus and degrades to memory)."""
    os.makedirs(path, exist_ok=True)
    return path


def import_legacy_store(src, dst):
    """Copy-once import of a pre-#68 store.

    True only when dst did not exist, src did, and the copy succeeded (written
    to dst+'.tmp' then os.replace, as OAuthProvider._save_clients writes).
    Never deletes or modifies src; any OSError -> False. The caller logs it."""
    try:
        if os.path.exists(dst) or not os.path.isfile(src):
            return False
        parent = os.path.dirname(dst)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = dst + '.tmp'
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst)
        return True
    except OSError:
        return False


def file_browser_command(path, platform=None):
    """The OS command that reveals a folder: explorer / open / xdg-open."""
    platform = platform or sys.platform
    native = os.path.normpath(path)
    if platform.startswith('win'):
        return ['explorer', native]
    if platform == 'darwin':
        return ['open', native]
    return ['xdg-open', native]


def open_in_file_browser(path):
    """Reveal a folder in the OS file browser. Creates it first so the window
    always opens somewhere. Raises on failure; the caller reports it."""
    import subprocess
    ensure_dir(path)
    subprocess.Popen(file_browser_command(path), close_fds=True)


def prune_dir(path):
    """Best-effort: unlink regular files directly under path (subdirectories
    untouched); returns the count. Missing dir or any OSError -> 0."""
    removed = 0
    try:
        with os.scandir(path) as it:
            for entry in it:
                try:
                    if entry.is_file(follow_symlinks=False):
                        os.unlink(entry.path)
                        removed += 1
                except OSError:
                    pass
    except OSError:
        pass
    return removed
