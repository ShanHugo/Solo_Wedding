"""Agent host registry — model and loader.

One `Host` record per agent CLI: where it discovers skills, and how it registers
the TDMCP server. Records are data (`data/hosts.json`, shipped in the .tox as the
`hosts` DAT), not code, so adding a client is a JSON object rather than a release.

Loading is deliberately forgiving. A malformed record is skipped and reported,
never fatal — the same posture OAuthProvider._load_clients() takes with foreign
on-disk data, because the override is user-authored and a typo in one entry must
not take the working ones down with it.

Every record carries a `verified` stamp naming the CLI version its claims were
last tested against. Client conventions drift fast; treat `unverified` as a
hypothesis, not a fact.
"""
import json
import os
import re
from pathlib import Path

UNVERIFIED = 'unverified'
SKILL_STRATEGIES = ('copy_dir', 'none')
CONFIG_FORMATS = ('json', 'toml')


_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def _expand(value, environ=None):
    """'~/.claude/skills' -> Path. None/'' -> None.

    `${VAR:-default}` reads VAR from the environment when it is set and not
    blank, else uses the default; `${VAR}` with no default and no value
    collapses to ''. This is how a host whose config folder moves with an
    environment variable (Claude Code's CLAUDE_CONFIG_DIR, Codex's CODEX_HOME)
    gets its skills where that host actually reads them (#66). Only what
    TouchDesigner's own process inherited counts: a variable set by a shell
    function or a per-folder rc never reaches here, and the resolved path is
    shown in the component's status so a mismatch is visible."""
    if not value:
        return None
    env = os.environ if environ is None else environ

    def sub(m):
        got = env.get(m.group(1), '')
        return got if got.strip() else (m.group(2) or '')
    return Path(_ENV_REF.sub(sub, value)).expanduser()


class Host:
    """One agent host: its skills location, and how it adds the MCP server."""

    def __init__(self, ident, display, *, skills='copy_dir',
                 global_path=None, project_subpath=None, scope_names=None,
                 mcp_add=None, mcp_remove=None, mcp_auth=None,
                 mcp_scope='global', mcp_scopes=None, mcp_config=None,
                 mcp_name='touchdesigner', skills_as=None, plugins_path=None,
                 reload_hint='', verified=UNVERIFIED, notes=None):
        self.ident = ident
        self.display = display
        self.skills = skills
        self.global_path = global_path          # Path or None
        self.project_subpath = project_subpath  # str or None (None = global only)
        # Canonical scope -> this host's own word for it, when it differs.
        self.scope_names = scope_names or {'user': 'user', 'project': 'project'}
        self.mcp_add = mcp_add                  # template containing {url}
        self.mcp_remove = mcp_remove
        self.mcp_auth = mcp_auth                # follow-up when Auth is on
        self.mcp_scope = mcp_scope              # 'project' or 'global'
        self.mcp_scopes = list(mcp_scopes or ())  # scopes its registration supports
        self.mcp_config = mcp_config or {}      # file shape; see data/hosts.json
        self.mcp_name = mcp_name                # the server key in that file
        # Another host whose skills directories this one reads (the Desktop
        # Code tab is Claude Code). Resolved by load(); an alias is never a
        # copy host of its own, so the two never prune each other's install.
        self.skills_as = skills_as
        # Where this host keeps account plugins it loads alongside skills
        # (Claude Code: ~/.claude/plugins). Scanned for td-* copies the
        # component did not install (TouchDesigner/TDMCP#6). Path or None.
        self.plugins_path = plugins_path
        self.reload_hint = reload_hint
        self.verified = verified
        self.notes = list(notes or ())

    # -- construction -------------------------------------------------------

    @classmethod
    def from_dict(cls, ident, d):
        """Build from a hosts.json record. Raises ValueError on a bad shape."""
        if not isinstance(d, dict):
            raise ValueError('record is not an object')

        skills_as = d.get('skillsAs')
        if skills_as is not None and (not isinstance(skills_as, str) or 'skills' in d):
            raise ValueError("'skillsAs' names one other host and replaces 'skills'")
        skills = d.get('skills') or {}
        if not isinstance(skills, dict):
            raise ValueError("'skills' is not an object")
        strategy = skills.get('strategy', 'none' if skills_as else 'copy_dir')
        if strategy not in SKILL_STRATEGIES:
            raise ValueError(
                f"unknown skills strategy {strategy!r} "
                f"(expected one of {', '.join(SKILL_STRATEGIES)})")
        if strategy == 'copy_dir' and not (skills.get('global') or skills.get('project')):
            raise ValueError("skills strategy 'copy_dir' needs a 'global' or 'project' path")

        mcp = d.get('mcp') or {}
        if not isinstance(mcp, dict):
            raise ValueError("'mcp' is not an object")
        add = mcp.get('add')
        if add and '{url}' not in add:
            raise ValueError("mcp.add must contain the {url} placeholder")

        config = mcp.get('config') or {}
        if config:
            fmt = config.get('format')
            if fmt not in CONFIG_FORMATS:
                raise ValueError(
                    f"unknown mcp.config.format {fmt!r} "
                    f"(expected one of {', '.join(CONFIG_FORMATS)})")
            if not config.get('container'):
                raise ValueError('mcp.config needs a container key')

        return cls(
            ident,
            d.get('display') or ident,
            skills=strategy,
            global_path=_expand(skills.get('global')),
            plugins_path=_expand(skills.get('plugins')),
            project_subpath=skills.get('project'),
            scope_names=d.get('scopeNames'),
            mcp_add=add,
            mcp_remove=mcp.get('remove'),
            mcp_auth=mcp.get('auth'),
            mcp_scope=mcp.get('scope', 'global'),
            mcp_scopes=mcp.get('scopes'),
            mcp_config=config,
            mcp_name=mcp.get('name', 'touchdesigner'),
            skills_as=skills_as,
            reload_hint=d.get('reloadHint', ''),
            verified=d.get('verified', UNVERIFIED),
            notes=d.get('notes'),
        )

    # -- skills -------------------------------------------------------------

    @property
    def copies_skills(self):
        """True when this host is served by copying skill folders into a dir."""
        return self.skills == 'copy_dir'

    def resolve(self, project_path=None):
        """Skills directory for this host, global unless project_path is given.

        Raises ValueError when asked for a scope the host does not support, so
        callers decide how to report it (CLI prints; TD sets status).
        """
        if not self.copies_skills:
            raise ValueError(
                f"host '{self.ident}' does not install skills by copying "
                f"(strategy: {self.skills})")
        if project_path:
            if not self.project_subpath:
                raise ValueError(
                    f"host '{self.ident}' does not support project installs")
            return Path(project_path).resolve() / self.project_subpath
        if self.global_path is None:
            raise ValueError(f"host '{self.ident}' has no global skills path")
        return self.global_path

    SCOPE_ORDER = ('user', 'project', 'local')

    @property
    def skills_scopes(self):
        """Scopes this host can receive skills at, derived from its paths.

        Nothing declares these: having a global path means user scope works,
        having a project subpath means project scope works. Deriving keeps the
        two from contradicting each other.
        """
        out = []
        if self.global_path is not None:
            out.append('user')
        if self.project_subpath:
            out.append('project')
        return out

    @property
    def supported_scopes(self):
        """Scopes worth offering for this host — the union of both halves.

        Codex registers its server globally but takes skills at either scope, so
        offering only the MCP scopes would hide a real choice; offering all three
        to every host implies distinctions most of them do not have.
        """
        both = set(self.mcp_scopes) | set(self.skills_scopes)
        return [s for s in self.SCOPE_ORDER if s in both] or ['user']

    def scope_affects(self, scope):
        """(affects_mcp, affects_skills) for one scope — what the menu changes."""
        return (scope in self.mcp_scopes, scope in self.skills_scopes)

    def scope_label(self, scope):
        """This host's own word for a canonical scope ('user' / 'project')."""
        return self.scope_names.get(scope, scope)

    # -- MCP connection -----------------------------------------------------

    def mcp_url(self, scheme='http', port=13316, address='127.0.0.1'):
        return f'{scheme}://{address}:{port}/mcp'

    def mcp_command(self, scheme='http', port=13316, auth=False,
                    address='127.0.0.1', scope='local', name=None, platform=None,
                    ca_path=None):
        """The one-liner that points this host at a running TDMCP server.

        Covers every connection state the component exposes: `scheme` follows
        Usehttps, `port` follows Port, `auth` follows Auth, `scope` follows
        Installscope. Returns None for hosts with no MCP command.

        Clients whose `mcp add` is global-only have no {scope} in their
        template, so the argument is simply unused rather than special-cased
        here. OpenCode's project scope is the absence of a flag, hence strip().

        Bridge templates (an `mcp-remote` stdio registration) take two more:
        {npx} is `cmd /c npx` on Windows, where npx is a .cmd shim a client
        cannot spawn directly, and {allowhttp} is `--allow-http` for a plain
        http URL, which mcp-remote otherwise refuses. `platform` is os.name.
        {caenv} is `-e "NODE_EXTRA_CA_CERTS=<ca_path>"` for an https URL when
        the root CA is known: the bridge runs on Node, which trusts only its
        own CA list, not the store `mkcert -install` writes to (Dev#61).
        """
        if not self.mcp_add:
            return None
        name = name or self.mcp_name
        windows = (platform or os.name) == 'nt'
        cmd = self.mcp_add.format(url=self.mcp_url(scheme, port, address),
                                  scope=self.scope_label(scope), name=name,
                                  npx='cmd /c npx' if windows else 'npx',
                                  allowhttp='--allow-http' if scheme == 'http' else '',
                                  caenv=(f'-e "NODE_EXTRA_CA_CERTS={ca_path}"'
                                         if scheme == 'https' and ca_path else ''))
        cmd = ' '.join(cmd.split())
        if auth and self.mcp_auth:
            cmd += f' && {self.mcp_auth.format(name=name)}'
        return cmd

    def mcp_remove_command(self, name=None):
        """The matching removal one-liner, or None when the client has no verb.

        Separate from mcp_remove because the name is a runtime choice: two TD
        instances register under different names, and a remove command carrying
        the wrong one silently unregisters the other instance's server.
        """
        if not self.mcp_remove:
            return None
        return self.mcp_remove.format(name=name or self.mcp_name)

    @property
    def takes_scope(self):
        """True when Installscope actually changes this host's add command."""
        return bool(self.mcp_add) and '{scope}' in self.mcp_add

    def _config_path(self, scope='local'):
        """The config file this host reads at a scope, or None."""
        cfg = self.mcp_config or {}
        return (cfg.get('project' if scope != 'user' else 'global') or
                cfg.get('project') or cfg.get('global'))

    def disconnect_hint(self, scope='local', name=None):
        """What to do for a host with no `mcp remove` — which file to edit.

        OpenCode has an `mcp add` but no `mcp remove` (probed against 2.0.16);
        leaving Remove MCP blank would read as "nothing to undo" rather than
        "undo it by hand". Returns None when there is nothing useful to say.
        """
        path = self._config_path(scope)
        container = (self.mcp_config or {}).get('container')
        if not (path and container):
            return None
        name = name or (self.mcp_config or {}).get('name') or self.mcp_name
        return f'{path} -> delete the "{name}" entry under "{container}"'

    def connect_hint(self, scheme='http', port=13316, address='127.0.0.1',
                     scope='local', name=None):
        """What to do for a host with no `mcp add` — the file and the entry.

        Cursor has no CLI for this. Rather than showing an empty parameter, hand
        over the one line of config to paste, built from the record's own
        mcp.config block. Returns None when there is nothing useful to say.
        """
        cfg = self.mcp_config or {}
        path = self._config_path(scope)
        container, entry = cfg.get('container'), cfg.get('entry')
        if not (path and container and entry):
            return None
        url = self.mcp_url(scheme, port, address)
        filled = {k: (v.format(url=url) if isinstance(v, str) else v)
                  for k, v in entry.items()}
        name = name or cfg.get('name') or self.mcp_name
        # A dotted container nests: OpenCode's is mcp.servers.<name>.
        body = {name: filled}
        for key in reversed(container.split('.')):
            body = {key: body}
        body = json.dumps(body, separators=(', ', ': '))
        return f'{path} -> {body}'


class Registry:
    """Loaded hosts plus the presets that group them."""

    def __init__(self, hosts, presets, shared_project_root, errors):
        self.hosts = hosts
        self.presets = presets
        self.shared_project_root = set(shared_project_root)
        self.errors = errors            # human-readable strings, may be empty

    # Mapping-ish helpers so callers can treat this like the old HOSTS dict.
    # __len__ matters: callers test `if not registry:` to mean "nothing loaded",
    # and without it every Registry — including a failed one — is truthy.
    def __len__(self):
        return len(self.hosts)

    def __contains__(self, ident):
        return ident in self.hosts

    def __getitem__(self, ident):
        return self.hosts[ident]

    def get(self, ident, default=None):
        return self.hosts.get(ident, default)

    def __iter__(self):
        return iter(self.hosts)

    def expand(self, name):
        """Host idents for a preset name, or [name] for a single host."""
        return list(self.presets.get(name, [name]))

    def copy_hosts(self):
        """Idents a directory-copying installer can serve. A skillsAs alias is
        left out: its directories belong to the host it names."""
        return [i for i, h in self.hosts.items() if h.copies_skills and not h.skills_as]


def _parse(text, label, errors):
    """json.loads with the source named in any error. Returns {} on failure."""
    if not text or not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError as e:
        errors.append(f'{label}: invalid JSON ({e})')
        return {}
    if not isinstance(data, dict):
        errors.append(f'{label}: top level is not an object')
        return {}
    return data


def load(text, override_text=''):
    """Build a Registry from hosts.json text, with an optional user override.

    The override replaces records by ident — a record for an existing ident wins
    wholesale, a new ident is added. Not a deep merge: nothing else in this
    codebase merges dicts, and a half-overridden record is the hardest kind to
    debug.
    """
    errors = []
    base = _parse(text, 'hosts.json', errors)
    over = _parse(override_text, 'Hostsoverride', errors)

    records = dict(base.get('hosts') or {})
    # An override may carry the full envelope or just the host records.
    over_hosts = over.get('hosts') if 'hosts' in over else {
        k: v for k, v in over.items() if not k.startswith('_')
        and k not in ('presets', 'sharedProjectRoot')}
    for ident, record in (over_hosts or {}).items():
        records[ident] = record

    hosts = {}
    for ident, record in records.items():
        try:
            hosts[ident] = Host.from_dict(ident, record)
        except ValueError as e:
            # Skip the bad record, keep the rest — a typo in one entry must not
            # take down the hosts that are fine.
            errors.append(f"host '{ident}': {e}")

    # skillsAs: borrow another host's skills directories. One level only, so
    # an alias of an alias (or of itself) is reported rather than chased.
    for ident, host in list(hosts.items()):
        if not host.skills_as:
            continue
        target = hosts.get(host.skills_as)
        if target is None or target.skills_as or target is host:
            errors.append(f"host '{ident}': skillsAs '{host.skills_as}' is not a host "
                          "with skills of its own")
            del hosts[ident]
            continue
        host.skills = target.skills
        host.global_path = target.global_path
        host.project_subpath = target.project_subpath
        host.plugins_path = target.plugins_path

    presets = dict(base.get('presets') or {})
    presets.update(over.get('presets') or {})
    # A preset naming a host that failed to load would hand callers a KeyError.
    for name, idents in list(presets.items()):
        missing = [i for i in idents if i not in hosts]
        if missing:
            errors.append(
                f"preset '{name}': unknown host(s) {', '.join(missing)} — dropped from preset")
            presets[name] = [i for i in idents if i in hosts]

    shared = over.get('sharedProjectRoot') or base.get('sharedProjectRoot') or []
    return Registry(hosts, presets, shared, errors)
