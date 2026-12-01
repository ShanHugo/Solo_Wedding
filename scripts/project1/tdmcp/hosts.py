{
  "_metadata": {
    "note": "Agent host registry. One record per agent CLI: where it discovers skills, and how it registers the TDMCP server. Ships inside tdmcp.tox so connecting a client never depends on a second checkout. Add a client by adding a record here, or by pasting one into the DAT named by the Hostsoverride parameter. Install For selects one agent at a time \u2014 the menus are a command generator, and no single command covers several clients. The preset mechanism remains in the loader so an override can still define one. mcp.scopes lists the scopes a client's MCP registration supports; skills scopes are derived from whether the record has a global and/or project skills path. The Install Scope menu is the union.",
    "schemaVersion": 1,
    "updated": "2026-09-24"
  },
  "sharedProjectRoot": [
    "codex",
    "agy",
    "opencode2"
  ],
  "hosts": {
    "claude": {
      "display": "Claude Code",
      "skills": {
        "strategy": "copy_dir",
        "global": "${CLAUDE_CONFIG_DIR:-~/.claude}/skills",
        "project": ".claude/skills",
        "plugins": "${CLAUDE_CONFIG_DIR:-~/.claude}/plugins"
      },
      "mcp": {
        "add": "claude mcp add --transport http --scope {scope} {name} {url}",
        "remove": "claude mcp remove {name}",
        "scope": "project",
        "config": {
          "format": "json",
          "project": ".mcp.json",
          "container": "mcpServers",
          "entry": {
            "type": "http",
            "url": "{url}"
          }
        },
        "name": "touchdesigner",
        "scopes": [
          "user",
          "project",
          "local"
        ]
      },
      "reloadHint": "Restart Claude Code or start a new session to pick up skill changes.",
      "verified": "claude-code, in daily use 2026-09-18",
      "notes": [
        "Does NOT read .agents/skills \u2014 proven by probe with a control marker in .claude/skills, which was found while identical markers in ~/.agents/skills and <project>/.agents/skills were not.",
        "The binary contains '~/.agents/skills' strings but does not load from there; known-but-unused.",
        "The only client whose `mcp add` takes a scope flag, and its scopes are exactly ours: user / project / local. No scopeNames mapping is needed \u2014 scope_label falls through to the scope itself, so the flag matches the Install Scope menu one for one."
      ]
    },
    "claude-desktop": {
      "display": "Claude Desktop (Code tab)",
      "skillsAs": "claude",
      "mcp": {
        "add": "claude mcp add --scope {scope} {name} {caenv} -- {npx} -y mcp-remote@0.16.6 {url} {allowhttp}",
        "remove": "claude mcp remove {name}",
        "scope": "project",
        "name": "touchdesigner",
        "scopes": [
          "user",
          "project",
          "local"
        ]
      },
      "reloadHint": "Start a new Code tab session to pick up skill changes. The Code tab reads Claude Code's skills folders, so installing for either covers both.",
      "verified": "Claude Desktop Code tab on Windows 11, reported in TouchDesigner/TDMCP#4 (2026-10-27); macOS form unverified",
      "notes": [
        "The Code tab runs Claude Code and reads the same registrations, but its HTTP client refuses any sign-in page that is not https: 'Refused to open sign-in URL for touchdesigner: must be https'. The plain --transport http registration therefore cannot sign in there.",
        "This record registers the mcp-remote stdio bridge instead, which opens the sign-in page itself. The version is pinned to what tdmcp.mcpb ships (mcpb/package.json), and TestMcpbBundle keeps the two in step.",
        "{npx} becomes `cmd /c npx` on Windows. {allowhttp} becomes --allow-http only for an http URL, which is always 127.0.0.1. With Use HTTPS on, {caenv} sets NODE_EXTRA_CA_CERTS to the mkcert root CA for the bridge process, since Node ignores the OS trust store that mkcert -install fills (TouchDesigner/TDMCP-Dev#61). It must follow the name: `claude mcp add -e` takes several values and would swallow the name as one (verified 2026-11-05).",
        "skillsAs: the Code tab is Claude Code, so skills go to Claude Code's directories and this record never installs a copy of its own."
      ]
    },
    "codex": {
      "display": "Codex",
      "skills": {
        "strategy": "copy_dir",
        "global": "${CODEX_HOME:-~/.codex}/skills",
        "project": ".agents/skills"
      },
      "mcp": {
        "add": "codex mcp add {name} --url {url}",
        "remove": "codex mcp remove {name}",
        "auth": "codex mcp login {name}",
        "scope": "global",
        "config": {
          "format": "toml",
          "global": "~/.codex/config.toml",
          "container": "mcp_servers",
          "entry": {
            "url": "{url}"
          }
        },
        "name": "touchdesigner",
        "scopes": [
          "user"
        ]
      },
      "reloadHint": "Restart Codex or start a new session to pick up skill changes.",
      "verified": "codex-cli 0.155.0, 2026-09-18 (skills + MCP both probed)",
      "notes": [
        "There is no `codex skills` subcommand, which is why this record once claimed Codex had no skills mechanism. A probe disproved it: an identical marker skill in ~/.codex/skills/ AND in <project>/.agents/skills/ was named back by `codex exec` from both.",
        "The project path is the cross-agent .agents/skills, NOT .codex/skills. Getting that backwards installs where Codex never looks.",
        "~/.codex/skills/ is Codex-owned \u2014 it keeps a .system entry there.",
        "MCP: `mcp add` has no scope flag and writes ~/.codex/config.toml. A project-local .codex/config.toml is NOT auto-discovered, tested with and without trust_level=\"trusted\". CODEX_HOME=./.codex does load one."
      ]
    },
    "agy": {
      "display": "Antigravity CLI",
      "skills": {
        "strategy": "copy_dir",
        "global": "~/.gemini/config/skills",
        "project": ".agents/skills"
      },
      "mcp": {
        "add": "agy mcp add {name} {url}",
        "remove": "agy mcp remove {name}",
        "scope": "global",
        "config": {
          "format": "json",
          "global": "~/.gemini/config/mcp_config.json",
          "plugin": ".agents/plugins/{plugin}/mcp_config.json",
          "container": "mcpServers",
          "entry": {
            "serverUrl": "{url}"
          }
        },
        "name": "touchdesigner",
        "scopes": [
          "user"
        ]
      },
      "reloadHint": "Skills become /<skill-name> in the interactive TUI; headless -p does not enumerate them. Confirm there, not with `agy -p`.",
      "verified": "agy 1.2.7, 2026-09-20 (MCP + both skills scopes probed headlessly)",
      "notes": [
        "GLOBAL skills path is ~/.gemini/config/skills \u2014 probed 2026-09-20 by placing a single skill in one directory at a time and asking a headless run to list what it had loaded. ~/.gemini/antigravity-cli/skills, which this record used to name, was NOT read, despite third-party docs listing it as CLI-recognised.",
        "~/.gemini/config/skills is also the one location all three variants (CLI, IDE, web) read, so it is the right global target regardless of how the user drives agy.",
        "WORKSPACE .agents/skills mounts in the interactive TUI but NOT in headless --print. Confirmed by elimination: trust (three ways), competing agent roots, and direct invocation all made no difference, while the same skill in the global path appeared immediately. Install agy skills at USER scope for anything scripted.",
        "MCP config confirmed 2026-09-20 by reading the file agy's own `mcp add` wrote: ~/.gemini/config/mcp_config.json, container mcpServers, entry key serverUrl (NOT url).",
        "`agy mcp add <name> <url>` and `agy mcp remove <name>` both work, including with a non-default server name.",
        "Headless needs permissions.allow in ~/.gemini/antigravity-cli/settings.json and denies one tool at a time: mcp(*), command(*), read_file(*). The narrow mcp(<server>) form was refused where mcp(*) was accepted.",
        "_agents/skills is a real alias in the binary but not the primary form. .agent/ and _agent/ roots do not appear in the binary; treat as unsupported.",
        "`agy mcp list` shows only the global file. Plugin-provided servers appear in the TUI's MCP Servers panel, tools namespaced <plugin>_<server>, and need `agy plugin install`."
      ]
    },
    "cursor": {
      "display": "Cursor",
      "skills": {
        "strategy": "none"
      },
      "mcp": {
        "add": null,
        "remove": null,
        "scope": "project",
        "config": {
          "format": "json",
          "project": ".cursor/mcp.json",
          "container": "mcpServers",
          "entry": {
            "type": "http",
            "url": "{url}"
          }
        },
        "name": "touchdesigner",
        "scopes": [
          "project"
        ]
      },
      "reloadHint": "Cursor reads .cursor/mcp.json from the workspace root.",
      "verified": "unverified",
      "notes": [
        "Added as the worked example of a data-only client: no code change, one record.",
        "Path and container shape come from third-party docs (Pantani/tdmcp), whose example is a stdio server \u2014 command/args. The http entry shape here is inferred from the shared mcpServers container and has NOT been probed.",
        "No skills mechanism located. Probe before trusting either half."
      ]
    },
    "opencode": {
      "display": "OpenCode",
      "skills": {
        "strategy": "none"
      },
      "mcp": {
        "add": "opencode mcp add {name} --url {url}",
        "remove": null,
        "scope": "global",
        "config": {
          "format": "json",
          "global": "~/.config/opencode/opencode.jsonc",
          "project": "opencode.json",
          "container": "mcp",
          "entry": {
            "type": "remote",
            "url": "{url}"
          }
        },
        "name": "touchdesigner",
        "scopes": [
          "user"
        ]
      },
      "reloadHint": "OpenCode merges a project ./opencode.json over the global config; both are read at startup.",
      "verified": "opencode 1.17.7 (2026-09-20) and 1.18.30 (2026-09-24)",
      "notes": [
        "Probed 2026-09-20. `opencode mcp add touchdesigner --url <url>` works and writes the GLOBAL ~/.config/opencode/opencode.jsonc regardless of the directory it is run in.",
        "There is no `opencode mcp remove` \u2014 the subcommands are add/list/auth/logout/debug. Removal means deleting the entry from the file.",
        "Container `mcp` and entry {type: remote, url} confirmed by diffing the file the CLI wrote.",
        "A project ./opencode.json is read and merges with the global config: a server defined only there showed in `opencode mcp list` alongside the global one.",
        "1.17.7 has no `skills` subcommand and no skills directory was located.",
        "The CLI writes only the global file, so only user scope is offered. Project scope once showed this same global command beside a hint naming ./opencode.json, which the command never wrote.",
        "1.18.30 behaves the same: `mcp add` writes the flat mcp.<name> shape to the global .jsonc, and there is still no `mcp remove`. It also READS v2's nested mcp.servers shape, so one global config serves v1 and v2 side by side."
      ]
    },
    "opencode2": {
      "display": "OpenCode v2 (beta)",
      "skills": {
        "strategy": "copy_dir",
        "global": "~/.config/opencode/skills",
        "project": ".agents/skills"
      },
      "scopeNames": {
        "user": "--global",
        "project": "",
        "local": ""
      },
      "mcp": {
        "add": "opencode2 mcp add {name} --url {url} {scope}",
        "remove": null,
        "scope": "project",
        "config": {
          "format": "json",
          "global": "~/.config/opencode/opencode.json(c)",
          "project": "opencode.json",
          "container": "mcp.servers",
          "entry": {
            "type": "remote",
            "url": "{url}",
            "codemode": false
          }
        },
        "name": "touchdesigner",
        "scopes": [
          "user",
          "project"
        ]
      },
      "reloadHint": "OpenCode v2 merges a project ./opencode.json over the global config. Run `opencode2 reload` or restart to pick up changes.",
      "verified": "opencode 2.0.16 beta, 2026-09-24 (skills + MCP both probed)",
      "notes": [
        "v2 beta, whose binary is `opencode2` so it can sit beside a v1 `opencode`. `opencode mcp add <name> --url <url>` writes the PROJECT ./opencode.json; `--global` writes ~/.config/opencode/opencode.jsonc if it exists, else opencode.json. Both probed in scratch directories.",
        "Container is nested: mcp.servers.<name>. v2 still reads the v1 flat mcp.<name> shape but migrates it on load and drops keys it does not carry over, codemode among them \u2014 confirmed with `opencode debug config`.",
        "There is still no `opencode mcp remove` \u2014 the subcommands are list/add/auth/logout. Removal means deleting the entry from the file.",
        "Code Mode is on by default: MCP tools reach the model only through a JavaScript `execute` tool. qwen3-coder:30b built nothing that way, calling tools with Python-style keyword arguments; with \"codemode\": false on the entry it called the tools directly. `mcp add` has no flag for it, so the entry must be edited by hand.",
        "Skills: marker probe on 2.0.16 via GET /api/skill found markers in all six candidates \u2014 project .opencode/skills, .agents/skills, .claude/skills and global ~/.config/opencode/skills, ~/.agents/skills, ~/.claude/skills. Project installs use the shared .agents/skills root so one install serves Codex, Antigravity and OpenCode."
      ]
    }
  }
}
