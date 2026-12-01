"""TDMCP Skills installer.

Copies the TouchDesigner workflow skills from a published release or a local
TDMCPSkills checkout into the agent's skill-discovery directory. Stdlib only, no
external CLI; certifi is imported opportunistically for trust anchors.

Namespace ownership: this installer owns the `td-` prefix in the destination
directory. Each install removes any `td-*` skill the current source no longer
ships, so renames and deletions never leave orphans. Skills without the `td-`
prefix are the user's own and are never touched — users must namespace their
custom skills with their own prefix (e.g. `mystudio-foo`), or expect this
installer to manage (replace/remove) anything named `td-*`.

Source: `Skillssource`, blank by default, which means the latest published
release is downloaded. A non-blank value is a local TDMCPSkills checkout and is
used only when it actually resolves to one — a stale path falls back to the
release with a note rather than failing. Skills live in `<repo>/skills/td-*`.

Destination by `Installfor` (which agent) x `Installscope` (user/project/local),
both on the MCP page. They come from the host registry, which ships inside this
component: the `hosts` DAT (records) read through the `hosts_registry` DAT
(model + loader), with the user's own records layered on via the DAT named by
`Hostsoverride`. Adding an agent is a JSON record, never an edit to this file —
and because the registry is local, connecting a client does not depend on having
the skills checkout at all.

Exposed functions called from parameter_callbacks:
    install(comp)          - copy td-* skills in, prune ours the source dropped, write manifest
    uninstall(comp)        - remove the skills this installer copied (per manifest)
    refresh_status(comp)   - installed version/count for the current selection
    refresh_overview(comp) - every registry destination that holds skills
    refresh_commands(comp) - the Add/Remove MCP strings for the current selection
    refresh_hosts(comp)    - the Install For menu, from the registry

`comp` is the TDMCP base COMP (has the custom parameters).
"""
import re
import hashlib
import io
import json
import shutil
import ssl
import tempfile
import zipfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

SKILL_PREFIX = 'td-'
MANIFEST = '.tdmcp-skills.json'
DEFAULT_HOST = 'claude'
DEFAULT_REPO = 'TouchDesigner/TDMCPSkills'
# Releases, not main. main is the rolling save line; a tag is the sanctioned
# subset and a tag IS the version, so one request serves both the update check
# and the download.
RELEASE_API = 'https://api.github.com/repos/{repo}/releases/latest'
TAG_ZIP = 'https://github.com/{repo}/archive/refs/tags/{tag}.zip'
API_TIMEOUT = 10
ZIP_TIMEOUT = 30
# The real archive is a few hundred KB. These bound a hostile or corrupted one:
# the download itself, and what it claims to expand to (a zip bomb is small on
# the wire). Both are generous by two orders of magnitude.
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_UNPACKED_BYTES = 256 * 1024 * 1024
# Working dirs inside dest during install (#37). Dot-prefixed and not td-*, so
# skill discovery and the stale-prune sweep both ignore them.
STAGING_DIR = '.tdmcp-skills.staging'
BACKUP_DIR = '.tdmcp-skills.backup'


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


def _write_manifest(dest, version, source, skills, provenance=None):
    """Atomic manifest write — a crash never leaves a torn or missing file."""
    payload = json.dumps(
        {'version': version, 'source': str(source), 'skills': sorted(skills),
         # Exact URL and digest of the archive, when one was downloaded.
         # Not proof of authenticity — the download is TLS-verified, not
         # signed — but it records what was actually installed.
         **({'archive': provenance} if provenance else {})},
        indent=2)
    tmp = dest / (MANIFEST + '.tmp')
    tmp.write_text(payload, encoding='utf-8')
    tmp.replace(dest / MANIFEST)


def _read_manifest(dest):
    """Manifest dict, or {} when absent/unreadable."""
    mpath = dest / MANIFEST
    if not mpath.is_file():
        return {}
    try:
        m = json.loads(mpath.read_text(encoding='utf-8'))
        return m if isinstance(m, dict) else {}
    except Exception:
        return {}


def _log(comp, event, **fields):
    """One line in the component's event log, beside what the textport says.
    Best-effort: the installer also runs where there is no extension."""
    try:
        comp.ext.MCPServerExt._log(event, **fields)
    except Exception:
        pass


def _set_status(comp, text):
    comp.par.Agentskillsstatus.val = text


def _set_status_help(comp, targets):
    """Put the resolved directories in the status parameter's tooltip.

    The status line has no room for a path, and "Installed v1.3.0 (19 skills)"
    is not actionable without knowing which directory it describes — especially
    once Installhost/Installscope can point at eight different places.
    """
    par = getattr(comp.par, 'Agentskillsstatus', None)
    if par is None:
        return
    if not targets:
        par.help = 'Skill install status for the selected host and scope.'
        return
    lines = '\n'.join(f'{ident}: {dest}' for ident, dest in targets)
    par.help = ('Skill install status.\n\nInstalls to:\n' + lines)


def _resolve_source(comp):
    """Explicit local checkout, or None meaning "use the published release".

    Blank is the default and means the release — a user should not have to know
    about a sibling directory to get skills. A non-blank value is an override,
    honoured only when it actually resolves to a checkout; see _pick_source.
    """
    raw = comp.par.Skillssource.eval().strip()
    if not raw:
        return None
    p = Path(raw)
    if not p.is_absolute():
        p = Path(project.folder) / p
    return p.resolve()


def _pick_source(comp):
    """(source_or_None, note). None means fetch the release.

    A stale Skills Source falls back to the release with a note rather than
    failing the install — the path is a convenience, not a requirement, and a
    moved checkout should not block a user from getting skills.
    """
    source = _resolve_source(comp)
    if source is None:
        return None, ''
    if _source_skills(source) is None:
        return None, f' — Skills Source {source} has no skills/, used the release'
    return source, ''


def _source_skills(source):
    """`<repo>/skills` if it exists, else None."""
    d = source / 'skills'
    return d if d.is_dir() else None


def _source_version(source):
    try:
        return (source / 'VERSION').read_text(encoding='utf-8').strip()
    except Exception:
        return '?'


_SSL_CONTEXT = False  # sentinel: not yet resolved (None is a real answer)


def _ssl_context():
    """A context with real trust anchors, or None to keep stdlib behaviour.

    TouchDesigner's bundled OpenSSL reports certificate paths from the machine
    it was built on, which exist on no end user's disk. ssl's default context
    therefore loads no CA at all, and every https:// fetch from inside TD fails
    with CERTIFICATE_VERIFY_FAILED no matter what is being fetched — check with
    ssl.get_default_verify_paths() if you need to confirm it.

    certifi ships in TD's own site-packages, so fall back to it when — and only
    when — the default context came up empty. Anywhere the platform trust store
    works, this returns None and nothing changes.
    """
    global _SSL_CONTEXT
    if _SSL_CONTEXT is not False:
        return _SSL_CONTEXT
    _SSL_CONTEXT = None
    try:
        ctx = ssl.create_default_context()
        if ctx.cert_store_stats().get('x509_ca'):
            return _SSL_CONTEXT          # the platform's own store is fine
        import certifi
        ctx.load_verify_locations(cafile=certifi.where())
        _SSL_CONTEXT = ctx
    except Exception:
        # No certifi, or an unreadable bundle. Let urlopen fail on its own terms
        # — its error names the real problem better than anything raised here.
        _SSL_CONTEXT = None
    return _SSL_CONTEXT


def _open(url, timeout):
    """urlopen with trust anchors that work under TouchDesigner."""
    ctx = _ssl_context()
    if ctx is None:
        return urlopen(url, timeout=timeout)
    return urlopen(url, timeout=timeout, context=ctx)


def _reason(exc):
    """The useful half of a urlopen failure, for a one-line status parameter."""
    inner = getattr(exc, 'reason', exc)
    return str(inner).strip() or exc.__class__.__name__


def _latest_release_tag(repo=DEFAULT_REPO):
    """tag_name of the newest published release.

    Raises ValueError naming the cause. This used to return None and let the
    caller say 'could not reach the releases API', which reads as a missing or
    private repo — and sent us looking there while the actual failure was the
    SSL trust store one layer down, thrown away with the exception. A status
    line that names the wrong cause is worse than one that names none.
    """
    try:
        with _open(RELEASE_API.format(repo=repo), API_TIMEOUT) as r:
            data = json.loads(r.read().decode('utf-8')) or {}
    except HTTPError as e:
        # Answered, just not with a release. 404 here is almost always a private
        # repo or a typo in Skills Repo, which is a different fix from offline.
        extra = ' — no such repo, or it is private' if e.code == 404 else ''
        raise ValueError(f'the {repo} releases API returned '
                         f'{e.code} {_reason(e)}{extra}')
    except (URLError, OSError, ValueError) as e:
        raise ValueError(f'could not reach the {repo} releases API ({_reason(e)})')
    tag = data.get('tag_name')
    if not tag:
        raise ValueError(f'{repo} has no published release')
    return tag


def _fetch_release(repo=DEFAULT_REPO, tag=None):
    """Download a release into a temp dir. Returns (tmp_dir, source_root).

    Raises ValueError with a message meant for the status parameter. The caller
    owns tmp_dir and must remove it.
    """
    # An explicit archive URL bypasses release resolution entirely. urlopen
    # handles file:// too, so this covers an internal mirror, a pinned artifact,
    # and testing against a locally built zip before a repo is public.
    #
    # https or file only. The extracted files become SKILL.md instructions that
    # every later agent session reads and follows, so a plain-http archive is a
    # prompt-injection payload any network position can rewrite in flight —
    # worse than ordinary code, because it persists and is invisible once
    # installed. Nothing legitimate needs cleartext here.
    if '://' in repo:
        scheme = repo.split('://', 1)[0].lower()
        if scheme not in ('https', 'file'):
            raise ValueError(
                f'refusing a {scheme}:// skills archive — use https:// '
                f'(or file:// for a local build)')
        url, tag = repo, repo.rsplit('/', 1)[-1]
    else:
        tag = tag or _latest_release_tag(repo)
        url = TAG_ZIP.format(repo=repo, tag=tag)

    try:
        with _open(url, ZIP_TIMEOUT) as r:
            # Bounded read. The skills archive is a few hundred KB; an
            # unbounded read lets a compromised or redirected host stream until
            # TouchDesigner dies. One byte over the limit is enough to detect.
            payload = r.read(MAX_ARCHIVE_BYTES + 1)
    except (URLError, OSError) as e:
        raise ValueError(f'download of {tag} failed ({_reason(e)})')
    digest = hashlib.sha256(payload).hexdigest()
    if len(payload) > MAX_ARCHIVE_BYTES:
        raise ValueError(f'{tag} is larger than {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB '
                         f'— refusing to unpack it')

    tmp = Path(tempfile.mkdtemp(prefix='tdmcp-skills-'))
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as zf:
            # Check the declared expanded size before extracting: a zip bomb is
            # small on the wire and only shows its size on the way out.
            total = sum(i.file_size for i in zf.infolist())
            if total > MAX_UNPACKED_BYTES:
                raise ValueError(
                    f'{tag} expands to {total // (1024 * 1024)} MB, over the '
                    f'{MAX_UNPACKED_BYTES // (1024 * 1024)} MB limit — refusing to unpack it')
            zf.extractall(tmp)
    except zipfile.BadZipFile:
        shutil.rmtree(tmp, ignore_errors=True)
        raise ValueError(f'{tag} did not download as a valid zip')
    except ValueError:
        shutil.rmtree(tmp, ignore_errors=True)
        raise

    # GitHub archives wrap everything in a single directory.
    children = [d for d in tmp.iterdir() if d.is_dir()]
    root = children[0] if len(children) == 1 else tmp
    if not (root / 'skills').is_dir():
        shutil.rmtree(tmp, ignore_errors=True)
        raise ValueError(f'{tag} contains no skills/ folder')
    # Provenance for the manifest. The download is TLS-authenticated but NOT
    # signed, so this does not prove the archive is genuine — it records
    # exactly what was installed, so a changed source or a changed artifact
    # under an unchanged tag can be noticed afterwards.
    return tmp, root, {'url': url, 'sha256': digest}


def _load_registry(comp):
    """Registry from the shipped hosts DAT plus the user's Hostsoverride.

    Both live inside the component, so this never depends on a skills checkout —
    connecting a client has nothing to do with having the skills repo.
    """
    module_dat = comp.op('hosts_registry')
    records_dat = comp.op('hosts')
    if module_dat is None or records_dat is None:
        return None

    override = ''
    par = getattr(comp.par, 'Hostsoverride', None)
    if par is not None:
        dat = par.eval()
        if dat is not None and hasattr(dat, 'text'):
            override = dat.text

    try:
        return module_dat.module.load(records_dat.text, override)
    except Exception as e:
        # A broken registry must not take the component down; callers report it.
        print(f'[MCP] host registry failed to load: {e}')
        _log(comp, 'registry_error', error=repr(e))
        return None


SCOPE_TEXT = {
    'user': 'User — global',
    'project': 'Project — this folder',
    'local': 'Local — this folder, private to you',
}


def refresh_hosts(comp):
    """Rebuild Install For from the registry, so a host added to hosts.json or
    the override DAT appears without editing the parameter's menu by hand."""
    par = getattr(comp.par, 'Installfor', None)
    registry = _load_registry(comp)
    if par is None or not registry:
        return
    names = list(registry)
    current = par.eval()
    par.menuNames = names
    par.menuLabels = [registry[i].display for i in names]
    par.val = current if current in names else names[0]


def refresh_scopes(comp):
    """Rebuild Install Scope to the scopes the selected agent actually has.

    Offering all three to every client implies distinctions most of them do not
    have: only Claude's and OpenCode's CLIs take a scope flag, and Cursor has no skills at
    all. Each entry also says which half it affects, because a scope can be real
    for skills and meaningless for the connection (Codex) or the reverse.
    """
    par = getattr(comp.par, 'Installscope', None)
    if par is None:
        return

    registry = _load_registry(comp)
    host = registry.get(_host_ident(comp)) if registry else None
    if host is None:
        return

    names, labels = [], []
    for scope in host.supported_scopes:
        mcp, skills = host.scope_affects(scope)
        suffix = '' if (mcp and skills) else \
            (' (connection only)' if mcp else ' (skills only)')
        names.append(scope)
        labels.append(SCOPE_TEXT.get(scope, scope) + suffix)

    current = par.eval()
    par.menuNames, par.menuLabels = names, labels
    # Changing the menu can strand the old value; land on something valid rather
    # than leaving the parameter showing a scope this host does not support.
    par.val = current if current in names else fallback_scope(names)


# Narrowest first: a user-scope registration answers in every folder and
# shadows nothing but is shadowed by everything, so it is the last resort.
SCOPE_FALLBACK = ('local', 'project', 'user')


def fallback_scope(names):
    """The scope Install Scope lands on when its value is not in `names`."""
    for scope in SCOPE_FALLBACK:
        if scope in names:
            return scope
    return names[0]


def refresh_commands(comp):
    """Write the add/remove strings for the current Installfor x Installscope.

    Computed here rather than as a parameter expression because the value comes
    from the hosts DAT, which an expression cannot reach cleanly — the same
    reason _set_status() writes Agentskillsstatus instead of binding it.
    """
    add_par = getattr(comp.par, 'Addmcp', None)
    rem_par = getattr(comp.par, 'Removemcp', None)
    if add_par is None or rem_par is None:
        return

    registry = _load_registry(comp)
    if registry is None:
        add_par.val, rem_par.val = 'host registry not loaded', ''
        return

    scope = comp.par.Installscope.eval()
    # Two TD instances on one machine must register under different names, or
    # the client resolves one entry and an agent silently talks to the wrong
    # server. getattr-guarded so a .tox without the parameter still works.
    name_par = getattr(comp.par, 'Servername', None)
    name = (name_par.eval().strip() if name_par is not None else '') or None
    https = bool(comp.par.Usehttps.eval())
    ca_path = _root_ca_path(comp) if https else None
    kw = dict(scheme='https' if https else 'http',
              port=int(comp.par.Port.eval()),
              auth=bool(comp.par.Auth.eval()),
              scope=scope, name=name, ca_path=ca_path)

    adds, removes, scoped = [], [], []
    for ident in registry.expand(_host_ident(comp)):
        host = registry.get(ident)
        if host is None:
            continue
        cmd = host.mcp_command(**kw)
        if cmd:
            adds.append(cmd)
            # An `mcp add` does not imply an `mcp remove`: OpenCode has the
            # first and not the second, so fall back to naming the file to edit
            # rather than leaving Remove MCP blank.
            removes.append(host.mcp_remove_command(name)
                           or host.disconnect_hint(scope, name)
                           or f'{host.display}: remove the server from its config by hand')
            if host.takes_scope:
                scoped.append(ident)
        else:
            # No CLI for this client — hand over the config line instead, and
            # the matching undo, or Remove MCP sits blank for exactly the
            # clients where removal is least obvious.
            hint = host.connect_hint(scheme=kw['scheme'], port=kw['port'],
                                     scope=scope, name=name)
            adds.append(hint or f'{host.display}: no known way to register the server')
            removes.append(host.disconnect_hint(scope, name)
                           or f'{host.display}: remove the server from its config by hand')

    add_par.val = '\n'.join(adds)
    rem_par.val = '\n'.join(removes)

    # Only Claude's and OpenCode's CLIs take a scope flag. Without saying so,
    # changing scope with any other client selected looks like the parameter
    # is broken.
    if scoped:
        add_par.help = ('Command for the selected agent and scope.\n\n'
                        f'Scope changes this command for: {", ".join(scoped)}. '
                        'Other clients register globally, so their command is the '
                        'same at either scope — Install Scope still decides where '
                        'their skills go.')
    else:
        add_par.help = ('Command for the selected agent.\n\nThis client registers '
                        'the server globally, so Install Scope does not change the '
                        'command — it still decides where the skills go.')
    if https:
        add_par.help += '\n\n' + https_note(ca_path)


# ── Duplicate copies (TouchDesigner/TDMCP#6) ──
# A session loads skills from several places at once: the user folder, the
# project root, and for Claude Code any account plugin synced under
# ~/.claude/plugins. The component only knows what it installed, so a second
# copy elsewhere (an old project install, a claude.ai plugin) went unseen and
# the agent loaded every td-* skill twice, often at two versions. These
# functions find the copies one client loads together for this project and
# report them. Report only: nothing here deletes what the component did not
# install.

PLUGIN_SCAN_DEPTH = 6


def _td_names(folder):
    try:
        return sorted(d.name for d in Path(folder).iterdir()
                      if d.is_dir() and d.name.startswith(SKILL_PREFIX))
    except OSError:
        return []


def _plugin_meta(skills_dir):
    """<plugin>/.claude-plugin/plugin.json as a dict, or {}."""
    try:
        meta = json.loads((Path(skills_dir).parent / '.claude-plugin' / 'plugin.json')
                          .read_text(encoding='utf-8'))
        return meta if isinstance(meta, dict) else {}
    except (OSError, ValueError):
        return {}


def _plugin_version(skills_dir):
    """A plugin's version from <plugin>/.claude-plugin/plugin.json, or None."""
    v = _plugin_meta(skills_dir).get('version')
    return str(v) if v else None


# The plugin that wraps the Desktop bridge. Its plugin.json version is the
# TDMCP version; any other plugin holding td-* skills is a skills plugin,
# whose version is the skills version.
BRIDGE_PLUGIN_NAME = 'touchdesigner'


def plugin_label(skills_dir, plugin_version=None):
    """How to name the version of a plugin's td-* skills.

    'v1.4.2' when the plugin says which skills release it holds: a TDMCP
    plugin built from 1.1.58 on carries the manifest Install Skills writes,
    and a skills-only plugin's own version is the skills version. An older
    TDMCP plugin has only plugin.json's version, which is the TDMCP version;
    shown bare it read as 'v1.4.0 (user), v1.1.57 (account plugin)', a
    mismatch between two unrelated numbers, so it is 'TDMCP 1.1.57 plugin'."""
    skills_version = _read_manifest(Path(skills_dir)).get('version')
    if skills_version:
        return f'v{skills_version}'
    if not plugin_version:
        return 'version unknown'
    if _plugin_meta(skills_dir).get('name') == BRIDGE_PLUGIN_NAME:
        return f'TDMCP {plugin_version} plugin'
    return f'v{plugin_version}'


def plugin_copies(plugins_root):
    """[(skills_dir, plugin_version)] for every plugin under `plugins_root` that ships
    td-* skills. Hidden folders are skipped, which covers `.trash` (removed
    plugins) and git internals; the walk is depth-limited so a large
    marketplace checkout stays cheap. The exact layout under plugins/
    (synced, cache, marketplaces) is not assumed."""
    import os
    root = Path(plugins_root) if plugins_root else None
    if root is None or not root.is_dir():
        return []
    out = []
    base = len(root.parts)
    for folder, dirs, _files in os.walk(root):
        here = Path(folder)
        dirs[:] = [d for d in dirs if not d.startswith('.')
                   and not d.startswith(SKILL_PREFIX)]
        if len(here.parts) - base >= PLUGIN_SCAN_DEPTH:
            dirs[:] = []
        if here.name == 'skills' and _td_names(here):
            out.append((here, _plugin_version(here)))
            dirs[:] = []
    return sorted(_current_generations(out))


_GENERATION = re.compile(r'^(?P<name>.+)~g(?P<n>\d+)$')


def _current_generations(found):
    """Drop superseded copies of a replaced account plugin.

    When a plugin is uploaded again, Claude Code syncs it into a new folder,
    `touchdesigner~g2` beside `touchdesigner`, loads the newer one, and leaves
    the old folder on disk (seen still there four days later). Counting both
    reported 'td-* skills in 2 places' to every user who had updated the
    plugin once. Of sibling folders that differ only by a ~gN suffix, the
    highest N is the one in use."""
    newest = {}
    for skills_dir, version in found:
        plugin = skills_dir.parent
        m = _GENERATION.match(plugin.name)
        key = (plugin.parent, m.group('name') if m else plugin.name)
        gen = int(m.group('n')) if m else 0
        if key not in newest or gen > newest[key][0]:
            newest[key] = (gen, skills_dir, version)
    return [(skills_dir, version) for _gen, skills_dir, version in newest.values()]


def loaded_copies(host, project_root):
    """Every folder holding td-* skills that `host` loads in a session started
    at `project_root`: [{where, path, version, label, names, managed}].
    `managed` is True for folders the component installed (they carry its
    manifest); a plugin's copy is never managed, though a current plugin
    carries the same manifest. `label` is the version as shown to the user."""
    candidates = []
    if host.global_path is not None:
        candidates.append(('user', host.global_path, None))
    if host.project_subpath and project_root is not None:
        candidates.append(('project', Path(project_root) / host.project_subpath, None))
    for skills_dir, version in plugin_copies(getattr(host, 'plugins_path', None)):
        candidates.append(('account plugin', skills_dir, version))

    out, seen = [], set()
    for where, folder, plugin_version in candidates:
        try:
            key = Path(folder).resolve()
        except OSError:
            continue
        if key in seen:
            continue
        seen.add(key)
        names = _td_names(folder)
        if not names:
            continue
        manifest = _read_manifest(Path(folder))
        is_plugin = where == 'account plugin'
        version = manifest.get('version') or '?'
        label = plugin_label(folder, plugin_version) if is_plugin else f'v{version}'
        out.append({'where': where, 'path': Path(folder), 'version': version,
                    'label': label, 'names': names,
                    'managed': bool(manifest) and not is_plugin})
    return out


def plugin_copy(comp):
    """The account plugin's td-* skills for the selected host, as a
    loaded_copies() entry, or None. One host only: with several selected the
    question has no single answer, and Install Skills behaves as before."""
    try:
        registry = _load_registry(comp)
        host = registry.get(_host_ident(comp)) if registry else None
        if host is None or not host.copies_skills:
            return None
        for copy in loaded_copies(host, None):
            if copy['where'] == 'account plugin':
                return copy
    except Exception as e:
        _log(comp, 'refresh_error', what='plugin_copy', error=repr(e))
    return None


def wants_own_copy(comp):
    """True when the user has asked for particular skills: a Skills Source
    checkout or a pinned Skills Version. That is a deliberate choice, so
    Install Skills installs even though the account plugin has skills too."""
    return bool(comp.par.Skillssource.eval().strip() or _pinned_version(comp))


def duplicate_note(copies, display):
    """(status suffix, tooltip text) when two or more copies a client loads
    share a td-* skill, else ('', ''). The suffix fits the status line; the
    tooltip names every folder."""
    if len(copies) < 2:
        return '', ''
    every = set().union(*(c['names'] for c in copies))
    overlap = [n for n in sorted(every)
               if sum(n in c['names'] for c in copies) > 1]
    if not overlap:
        return '', ''
    parts = ', '.join(f"{c['label']} ({c['where']})" for c in copies)
    suffix = (f' — WARNING: td-* skills in {len(copies)} places {display} loads: '
              f'{parts}. Remove all but one')
    if any(c['where'] == 'account plugin' for c in copies) and any(c['managed'] for c in copies):
        suffix += ': Uninstall Skills removes the copy on disk and keeps the plugin'

    lines = [f'{display} loads {len(overlap)} td-* skill(s) from more than one place, '
             'so the agent sees each of them twice, possibly at different versions:', '']
    for c in copies:
        tag = '' if c['managed'] else '  (not installed by TDMCP; remove it yourself)'
        lines.append(f"{c['label']}  {c['where']}: {c['path']}{tag}")
    lines += ['', 'Uninstall removes only copies this component installed. An account '
              'plugin is removed in claude.ai under Customize > Plugins, or with '
              '/plugin in Claude Code.']
    return suffix, '\n'.join(lines)


def _duplicates_for(comp):
    """duplicate_note() for the selected host, or ('', '') on any failure:
    the warning must never break the status line it rides on."""
    try:
        registry = _load_registry(comp)
        host = registry.get(_host_ident(comp)) if registry else None
        if host is None or not host.copies_skills:
            return '', ''
        return duplicate_note(loaded_copies(host, _project_root(comp)), host.display)
    except Exception as e:
        print(f'[MCP] duplicate skills check failed: {e}')
        _log(comp, 'refresh_error', what='duplicate_skills', error=repr(e))
        return '', ''


def https_note(ca_path):
    """What Add MCP's tooltip says while Use HTTPS is on (Dev#61). Claude Code,
    the Code tab bridge and most agent CLIs run on Node, which checks
    certificates against its own CA list and ignores the OS store that
    `mkcert -install` writes to: curl and the browser pass, the client fails
    with UNKNOWN_CERTIFICATE_VERIFICATION_ERROR. NODE_OPTIONS=--use-system-ca
    is deliberately not offered: on macOS with Node 26 it still refused the
    mkcert root that curl trusted (measured 2026-11-05)."""
    ca = ca_path or '$(mkcert -CAROOT)/rootCA.pem'
    return ('Use HTTPS is on. You do not need it on this machine: loopback cannot '
            'be intercepted, and HTTPS is required only for All interfaces.\n\n'
            'Node-based clients (Claude Code, the Code tab bridge) ignore the '
            'certificate store mkcert -install fills. Start the client with '
            f'NODE_EXTRA_CA_CERTS="{ca}" set in its environment. The Code tab '
            'command above already sets it for its bridge. The Claude Desktop plugin\'s bridge speaks plain HTTP '
            'only and goes silent while this is on.\n\n'
            'Changing Use HTTPS changes the URL: remove each client and add it '
            'again with this command, then restart its session.')


def _root_ca_path(comp):
    """The mkcert root CA a Node client must trust, or None when unknown.
    The cert folder comes from the server extension's own lookup (Certs
    Folder, else `mkcert -CAROOT`, else the platform default), so the path
    shown is the one the server's certificate was made from."""
    try:
        cert_dir = comp.ext.MCPServerExt._resolve_cert_dir()
    except Exception:
        return None
    if not cert_dir:
        return None
    path = Path(cert_dir) / 'rootCA.pem'
    return str(path) if path.is_file() else None


def _registry_note(registry):
    """Short suffix naming a registry problem, or '' when clean.

    A bad override does not stop the shipped hosts from working, so this rides
    along with the normal status rather than replacing it — but it must be
    visible, or the user edits JSON and sees no effect and no reason why.
    """
    if registry is None:
        return ' — host registry failed to load'
    if not registry.errors:
        return ''
    first = registry.errors[0]
    more = f' (+{len(registry.errors) - 1} more)' if len(registry.errors) > 1 else ''
    return f' — {first}{more}'


def load_hosts(comp):
    """Host registry for this component, or None if it could not be loaded.

    Public seam so other DATs (the client-command table) read the same registry
    the installer does, instead of keeping their own copy of the commands.
    """
    return _load_registry(comp)


def project_root(project_folder, override=''):
    """Where project-scope skills go: the folder the agent is started from.

    The .toe usually sits below the repository root (`<repo>/TD/app.toe`) while
    the agent starts at the root, so installing beside the .toe put skills
    where the agent never looks (TouchDesigner/TDMCP#7). Walk up from the .toe
    folder to the nearest `.git` (a directory, or a file in a worktree or
    submodule) and use that folder; with no repository, the .toe folder.
    A non-blank `override` wins, relative paths resolving against the .toe
    folder. Pure, so the tests drive it with temp directories.
    """
    base = Path(project_folder)
    override = (override or '').strip()
    if override:
        p = Path(override).expanduser()
        return (p if p.is_absolute() else base / p).resolve()
    base = base.resolve()
    for folder in (base, *base.parents):
        if (folder / '.git').exists():
            return folder
    return base


def _project_root(comp):
    """project_root() for this component. Projectroot is getattr-guarded so a
    .tox without the parameter keeps the automatic behaviour."""
    par = getattr(comp.par, 'Projectroot', None)
    override = par.eval() if par is not None else ''
    return project_root(project.folder, str(override or ''))


def _project_folders(comp):
    """The project root, then the .toe folder when it differs. Installs go only
    to the root; uninstall and the overview also look beside the .toe, where
    releases before #7 put project-scope skills, so those are found and can be
    removed rather than going stale unseen."""
    root = _project_root(comp)
    toe = Path(project.folder).resolve()
    return [root] if toe == root else [root, toe]


def dest_for(host, scope, project_folder):
    """Skills dir for a host record and scope. Pure: no TD globals, so this is
    the seam the unit tests drive."""
    return host.resolve(None if scope == 'user' else project_folder)


def _host_ident(comp):
    """Selected agent. Installfor lives on the MCP page; Installhost is its old
    name on the Skills page, still read so an older .tox keeps working."""
    for name in ('Installfor', 'Installhost'):
        par = getattr(comp.par, name, None)
        if par is not None:
            return par.eval() or DEFAULT_HOST
    return DEFAULT_HOST


def _project_is_saved():
    """True when this project has a real .toe file on disk.

    A never-saved project still reports a `project.folder`, so a project-scoped
    install writes skills to an arbitrary directory — TD's last-used folder, or
    wherever the app was launched from — and the agent, which looks beside the
    .toe, never finds them. Testing for the file rather than for a sentinel
    project name also catches a .toe that has since been moved or deleted.
    """
    try:
        return (Path(project.folder) / project.name).is_file()
    except Exception:
        return True      # can't tell — never block an install on a bad guess


def _dest_dir(comp, ident=None, scope=None):
    """Skill-discovery dir for a host and scope, defaulting to the menus."""
    scope = scope or comp.par.Installscope.eval()
    ident = ident or _host_ident(comp)
    registry = _load_registry(comp)
    if registry is None:
        raise ValueError('host registry not found — the hosts DAT is missing')
    if ident not in registry:
        raise ValueError(f"unknown agent '{ident}'")
    return dest_for(registry[ident], scope, _project_root(comp))


def _dest_dirs(comp, ident=None, scope=None):
    """[(ident, dest)] for a selection — a preset fans out.

    `ident`/`scope` default to the menus, but the release install passes the
    values captured when the button was pulsed: the download lands a frame or
    more later, and by then the menus may say something else.

    Deduplicated by directory: codex and agy share <project>/.agents/skills, and
    installing there twice would write the manifest over itself for no gain.
    """
    registry = _load_registry(comp)
    if registry is None:
        raise ValueError('host registry not found — the hosts DAT is missing')

    ident = ident or _host_ident(comp)
    scope = scope or comp.par.Installscope.eval()
    if ident not in registry.presets:
        return [(ident, _dest_dir(comp, ident, scope))]

    out, seen = [], {}
    for name in registry.expand(ident):
        host = registry.get(name)
        if host is None:
            continue
        try:
            dest = dest_for(host, scope, _project_root(comp))
        except ValueError:
            continue          # host can't be served at this scope; skip quietly
        if dest in seen:
            continue          # shared directory, already covered by seen[dest]
        seen[dest] = name
        out.append((name, dest))
    if not out:
        raise ValueError(f'no host can be installed at scope {scope!r}')
    return out


def install(comp):
    """Install skills, from the local checkout if there is one, else a release.

    Whatever ends up touching disk refreshes the overview itself: on the
    release path this function returns a frame before the install happens, so a
    caller that refreshed afterwards would always read the pre-install state.

    When no checkout is configured the download happens a frame later so the
    "Downloading..." status renders first — the payload is small enough that the
    fetch itself is brief, but a frozen UI with a stale status is the worst of
    both worlds.
    """
    # Every scope but 'user' resolves against the project folder (dest_for),
    # so an unsaved project has nowhere real to put them. Silence here reads as
    # a broken button: the pulse appears to do nothing at all.
    scope = comp.par.Installscope.eval()
    if scope != 'user' and not _project_is_saved():
        _set_status(comp, f'Error: save the project first — {scope} scope '
                          f'installs beside the .toe file')
        return

    # One skills source per client (TouchDesigner/TDMCP#5). The account plugin
    # already gives this client the td-* skills; a second copy on disk lists
    # every skill twice, usually at two versions.
    provided = plugin_copy(comp)
    if provided is not None and not wants_own_copy(comp):
        _log(comp, 'skills_install_skipped', reason='account_plugin', plugin=provided['label'])
        refresh_status(comp)
        refresh_overview(comp)
        return

    source, note = _pick_source(comp)
    if source is None:
        _set_status(comp, 'Downloading skills...')
        # Both operators are addressed from comp.path, never a literal: the
        # component is not always at /tdmcp. It can be renamed, dropped inside
        # a container, or loaded twice in one project — and a hardcoded path
        # sends the deferred install to whichever copy happens to answer, using
        # that copy's Install For / Install Scope and writing its status.
        target = repr(comp.path)
        # Carry the selection, not just the component. The download lands a
        # frame or more later, and reading the menus then installs wherever
        # they point by the time it finishes — not where they pointed when the
        # button was pressed.
        sel = f"{_host_ident(comp)!r}, {scope!r}"
        run(f"op({target}).op('skills_installer').module."
            f"_install_from_release(op({target}), {sel})", delayRef=_delay_ref(), delayFrames=1)
        return
    _install_from(comp, source, label=None, note=note)
    refresh_overview(comp)


def _install_from_release(comp, ident=None, scope=None):
    """Fetch the published release into a temp dir, install, then clean up.

    `ident`/`scope` are the selection as it stood when Install was pulsed.
    """
    tmp = None
    repo = _repo(comp)
    try:
        tmp, root, provenance = _fetch_release(repo, _pinned_version(comp))
    except ValueError as e:
        # Nothing was touched, so the existing install is still whatever it was.
        _set_status(comp, f'Error: {e} — existing install untouched')
        refresh_overview(comp)
        return
    try:
        note = _pick_source(comp)[1]
        # A repointed Skills Repo is the realistic way hostile skills arrive,
        # and it is a parameter an agent can set. Say so in the status rather
        # than installing silently from somewhere the user did not choose.
        if repo != DEFAULT_REPO:
            note += f' — from {repo}, not the default {DEFAULT_REPO}'
        _install_from(comp, root, label=f'release {root.name.split("-")[-1]}',
                      note=note, ident=ident, scope=scope,
                      provenance=provenance)
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)
        refresh_overview(comp)


def _repo(comp):
    par = getattr(comp.par, 'Skillsrepo', None)
    return (par.eval().strip() if par is not None else '') or DEFAULT_REPO


def _pinned_version(comp):
    """A specific release tag to install, or None for the latest."""
    par = getattr(comp.par, 'Skillsversion', None)
    return (par.eval().strip() if par is not None else '') or None


def _install_from(comp, source, label=None, note='', ident=None, scope=None,
                  provenance=None):
    skills = _source_skills(source)
    if skills is None:
        _set_status(comp, f'Error: no skills/ folder at {source}')
        return

    names = sorted(
        d.name for d in skills.iterdir()
        if d.is_dir() and d.name.startswith(SKILL_PREFIX) and (d / 'SKILL.md').is_file()
    )
    if not names:
        _set_status(comp, f'Error: no {SKILL_PREFIX}* skills in {skills}')
        return

    try:
        targets = _dest_dirs(comp, ident, scope)
    except ValueError as e:
        _set_status(comp, f'Error: {e}')
        return

    _set_status_help(comp, targets)
    _set_status(comp, 'Installing...')
    results = [(ident, _install_to(comp, dest, source, skills, names, label,
                                   provenance))
               for ident, dest in targets]
    if len(results) == 1:
        _set_status(comp, results[0][1] + note)
        return
    bad = [f'{i}: {r}' for i, r in results if r.startswith('Error')]
    if bad:
        _set_status(comp, f'{len(results) - len(bad)} of {len(results)} hosts ok — '
                          + '; '.join(bad))
    else:
        origin = label or f'v{_source_version(source)}'
        _set_status(comp, f'Installed {origin} ({len(names)} skills) '
                          f'to {len(results)} hosts: '
                          + ', '.join(i for i, _ in results) + note)


def _install_to(comp, dest, source, skills, names, origin=None, provenance=None):
    """Install into one directory. Returns the status line, never sets it.

    `origin` is what goes in the manifest: a release label when the skills were
    downloaded, since the temp directory they were unpacked into is gone by the
    time anyone reads it.
    """
    origin = origin or str(source)
    dest.mkdir(parents=True, exist_ok=True)

    staging = dest / STAGING_DIR
    backup = dest / BACKUP_DIR
    for leftover in (staging, backup):  # from a crashed earlier run
        if leftover.exists():
            shutil.rmtree(leftover, ignore_errors=True)

    # Stage the complete new installation first (#37): a failure here leaves
    # the live install and manifest completely untouched.
    try:
        staging.mkdir()
        for name in names:
            shutil.copytree(skills / name, staging / name)
    except Exception as e:
        shutil.rmtree(staging, ignore_errors=True)
        return f'Error: staging failed, existing install untouched ({e})'

    version = _source_version(source)
    old_manifest = _read_manifest(dest)
    existing_td = [c.name for c in dest.iterdir()
                   if c.is_dir() and c.name.startswith(SKILL_PREFIX)]

    # About to mutate the live install: first persist a manifest covering
    # everything that may exist mid-swap (old ∪ new), so uninstall/status can
    # still describe and clean up the real state if the swap dies halfway.
    try:
        _write_manifest(dest, version, origin,
                        set(names) | set(old_manifest.get('skills', [])) | set(existing_td))
    except Exception as e:
        shutil.rmtree(staging, ignore_errors=True)
        return f'Error: manifest write failed, existing install untouched ({e})'

    # Swap: move each old skill aside, then move the staged copy in — renames
    # inside one directory, so each skill flips near-atomically. On failure,
    # restore the previous installation from the backups.
    swapped = []
    try:
        backup.mkdir()
        for name in names:
            target = dest / name
            if target.exists():
                target.rename(backup / name)
            (staging / name).rename(target)
            swapped.append(name)
    except Exception as e:
        for name in swapped:
            shutil.rmtree(dest / name, ignore_errors=True)
        for name in names:
            b = backup / name
            if b.exists() and not (dest / name).exists():
                b.rename(dest / name)
        shutil.rmtree(staging, ignore_errors=True)
        shutil.rmtree(backup, ignore_errors=True)
        restored = [c.name for c in dest.iterdir()
                    if c.is_dir() and c.name.startswith(SKILL_PREFIX)]
        try:
            _write_manifest(dest, old_manifest.get('version', '?'),
                            old_manifest.get('source', origin), restored)
        except Exception:
            pass
        return f'Error: swap failed, previous install restored ({e})'

    shutil.rmtree(backup, ignore_errors=True)
    shutil.rmtree(staging, ignore_errors=True)

    # We own the `td-` namespace here: remove any td-* skill dir the current
    # source no longer ships (renames, deletions) so none linger as orphans.
    # Non-td- dirs are the user's and are left alone. Pruned only after the
    # swap has fully succeeded.
    # Prune only what a previous run of OURS installed and this source no longer
    # ships — renames and deletions, which is what the sweep is for. A td-*
    # directory absent from the old manifest was put there by something else
    # (another tool, or by hand) and is not ours to delete. The standalone CLI
    # guarded this by refusing the install outright and demanding --replace;
    # narrowing the sweep gets the same safety without a flag or a dead end.
    incoming = set(names)
    ours = set(old_manifest.get('skills', []))
    removed = []
    for child in dest.iterdir():
        if (child.is_dir() and child.name.startswith(SKILL_PREFIX)
                and child.name not in incoming and child.name in ours):
            try:
                shutil.rmtree(child)
                removed.append(child.name)
            except Exception:
                pass  # covered by the union manifest until the next install

    try:
        _write_manifest(dest, version, origin, names, provenance)
    except Exception:
        pass  # union manifest from above still covers everything installed

    status = f'Installed v{version} ({len(names)} skills)'
    if removed:
        status += f'; removed {len(removed)} stale: {", ".join(removed)}'
    return status


def _uninstall_targets(comp):
    """[(ident, dest)] for Uninstall, honouring Skillsscope.

    'everywhere' sweeps every host at both scopes — the "clear out all skills"
    case, which the normal Installscope-driven path cannot express.
    """
    par = getattr(comp.par, 'Skillsscope', None)
    mode = (par.eval() if par is not None else 'current') or 'current'

    if mode == 'current':
        return _dest_dirs(comp)

    registry = _load_registry(comp)
    if registry is None:
        raise ValueError('host registry not found — the hosts DAT is missing')

    # Every mode other than 'current' sweeps ALL hosts at the named scope. An
    # explicit scope that still honoured the MCP page's host selection would be
    # indistinguishable from 'current' whenever the two scopes matched, and the
    # label ("all in this project") would be a lie — it cleared one agent.
    scopes = ('user', 'project') if mode == 'everywhere' else (mode,)
    idents = sorted(registry.copy_hosts())

    out, seen = [], set()
    for scope in scopes:
        for ident in idents:
            host = registry.get(ident)
            if host is None:
                continue
            for folder in _project_folders(comp):
                try:
                    dest = dest_for(host, scope, folder)
                except ValueError:
                    continue
                if dest in seen:
                    continue
                seen.add(dest)
                out.append((ident, dest))
    if not out:
        raise ValueError(f'no destination to uninstall for scope {mode!r}')
    return out


def uninstall(comp):
    try:
        targets = _uninstall_targets(comp)
    except ValueError as e:
        _set_status(comp, f'Error: {e}')
        refresh_overview(comp)
        return

    _set_status_help(comp, targets)
    total, hit = 0, []
    for ident, dest in targets:
        removed = _uninstall_from(dest)
        total += removed
        if removed:
            hit.append(ident)

    if not total:
        _set_status(comp, 'Not installed')
    elif len(targets) == 1:
        _set_status(comp, f'Uninstalled ({total} skills)')
    else:
        _set_status(comp, f'Uninstalled {total} skills from {len(hit)} hosts: '
                          + ', '.join(hit))
    refresh_overview(comp)


def _uninstall_from(dest):
    """Remove one directory's install. Returns how many skills went."""
    mpath = dest / MANIFEST
    names = []
    if mpath.is_file():
        try:
            names = json.loads(mpath.read_text(encoding='utf-8')).get('skills', [])
        except Exception:
            names = []

    removed = 0
    for name in names:
        target = dest / name
        if target.is_dir():
            shutil.rmtree(target)
            removed += 1
    if mpath.is_file():
        mpath.unlink()
    for leftover in (dest / STAGING_DIR, dest / BACKUP_DIR):
        if leftover.exists():
            shutil.rmtree(leftover, ignore_errors=True)
    return removed


def refresh_status(comp):
    """Report what is really installed for the selected host(s) AND scope.

    A bare "Installed vX (N skills)" hides two failure modes that matter: skills
    the manifest lists but that are gone from disk, and an install that is a
    version behind what the source now ships. Both look healthy if you only
    count directories.
    """
    try:
        targets = _dest_dirs(comp)
    except ValueError as e:
        _set_status(comp, f'Error: {e}')
        return

    _set_status_help(comp, targets)
    note = _registry_note(_load_registry(comp))
    # Project scope: name the folder it resolves to, since that is now the
    # repository root rather than the .toe folder (#7) and may surprise.
    if comp.par.Installscope.eval() != 'user':
        note = f' — in {_project_root(comp)}' + note
    # None source means release mode: there is no local VERSION to compare to,
    # so the status reports what is installed without an update hint.
    local = _resolve_source(comp)
    source_version = _source_version(local) if local is not None else '?'
    lines = [(ident, _status_for(dest, source_version)) for ident, dest in targets]
    dup_suffix, dup_help = _duplicates_for(comp)
    if dup_help:
        par = getattr(comp.par, 'Agentskillsstatus', None)
        if par is not None:
            par.help = dup_help + '\n\n' + (par.help or '')
    note = dup_suffix + note

    if len(lines) == 1:
        status = lines[0][1]
        provided = plugin_copy(comp) if status == 'Not installed' else None
        if provided is not None:
            status = (f"Provided by the account plugin, {provided['label']} "
                      f"({len(provided['names'])} skills). Install Skills is not needed")
            if not wants_own_copy(comp):
                status += '; set Skills Source or Skills Version to install a separate copy'
        _set_status(comp, status + note)
        return

    installed = [i for i, s in lines if s != 'Not installed']
    if not installed:
        _set_status(comp, f'Not installed (0 of {len(lines)} hosts)' + note)
        return
    problems = [f'{i}: {s}' for i, s in lines
                if s != 'Not installed' and '—' in s]
    summary = f'Installed on {len(installed)} of {len(lines)} hosts: ' + ', '.join(installed)
    if problems:
        summary += ' | ' + '; '.join(problems)
    _set_status(comp, summary + note)


def refresh_overview(comp):
    """Summarise every destination in the registry, not just the selection.

    The Skills page owns bulk cleanup, and `Uninstall Scope: everywhere` can
    clear directories the MCP page's current selection never mentions. Showing
    only the selected host's status there would mean hitting Uninstall without
    seeing what it is about to remove.
    """
    par = getattr(comp.par, 'Skillsoverview', None)
    if par is None:
        return

    registry = _load_registry(comp)
    if registry is None:
        par.val = 'host registry not loaded'
        return

    # Group by directory, not by host: codex and agy share <project>/.agents/skills,
    # and crediting it to whichever host sorts first would misreport one install as
    # serving one client when it serves two.
    # Destinations reached only through the .toe folder are where releases
    # before #7 installed; the agent, started at the project root, does not
    # load them, so the overview says so instead of reporting them as current.
    by_dest, stale = {}, set()
    folders = _project_folders(comp)
    for scope in ('user', 'local'):
        for ident in sorted(registry.copy_hosts()):
            for i, folder in enumerate(folders):
                try:
                    dest = dest_for(registry[ident], scope, folder)
                except ValueError:
                    continue
                idents = by_dest.setdefault((dest, scope), [])
                if ident not in idents:
                    idents.append(ident)
                if i > 0 and scope != 'user':
                    stale.add(dest)

    found = []
    for (dest, scope), idents in by_dest.items():
        m = _read_manifest(dest)
        present = [n for n in m.get('skills', []) if (dest / n).is_dir()]
        if present:
            where = 'beside .toe, not loaded' if dest in stale else scope
            found.append(('+'.join(idents), where, 'v' + str(m.get('version', '?')),
                          len(present), dest))
    # Account plugins (#6): loaded beside the component's installs, but not
    # the component's to remove, so listed and labelled rather than counted
    # as an Uninstall destination.
    plugin_roots = {}
    for ident in sorted(registry.copy_hosts()):
        root = getattr(registry[ident], 'plugins_path', None)
        if root is not None:
            plugin_roots.setdefault(root, ident)
    for root, ident in plugin_roots.items():
        for skills_dir, version in plugin_copies(root):
            found.append((ident, 'account plugin, not managed',
                          plugin_label(skills_dir, version),
                          len(_td_names(skills_dir)), skills_dir))

    if not found:
        par.val = f'No skills installed in any of {len(by_dest)} known destinations'
        par.help = ('Read-only. No destination in the registry currently holds '
                    'skills, so there is nothing for Uninstall to remove.')
        return

    par.val = '; '.join(f'{i} ({s}) {v} x{n}' for i, s, v, n, _ in found)
    par.help = ('Read-only. Every destination in the registry that currently holds\n'
                'skills — not somewhere skills will be installed.\n\n'
                + '\n'.join(f'{i} ({s}): {d}' for i, s, _, _, d in found)
                + f'\n\nChecked {len(by_dest)} destinations in total. A single '
                  'directory serving several clients is listed once, with all of '
                  'them named.')


def _status_for(dest, source_version):
    """Status line for one destination."""
    m = _read_manifest(dest)
    recorded = m.get('skills', [])
    present = [n for n in recorded if (dest / n).is_dir()]
    if not present:
        return 'Not installed'

    version = m.get('version', '?')
    missing = [n for n in recorded if n not in present]
    if missing:
        shown = ', '.join(sorted(missing)[:3])
        if len(missing) > 3:
            shown += f', +{len(missing) - 3} more'
        status = (f'Installed v{version} ({len(present)} of {len(recorded)}) '
                  f'— {len(missing)} missing: {shown}')
    else:
        status = f'Installed v{version} ({len(present)} skills)'

    # Compare against what the source ships now. '?' means the source is gone or
    # unreadable — report the install as-is rather than inventing a mismatch.
    if source_version != '?' and source_version != version:
        status += f' — source has v{source_version}'
    return status
