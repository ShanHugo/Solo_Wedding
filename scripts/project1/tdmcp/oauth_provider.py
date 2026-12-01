"""
OAuth 2.1 Provider for TouchDesigner MCP Server

Zero external dependencies. Implements:
- Authorization Code flow with PKCE (RFC 7636)
- Dynamic Client Registration (RFC 7591)
- Authorization Server Metadata (RFC 8414)
- Protected Resource Metadata (RFC 9728)

Client *registrations* optionally persist to disk (store_path, #46) so a
restart doesn't strand a client on its cached client_id; those records carry no
secrets (client_id is public under PKCE). Access *tokens* optionally persist
too (token_store_path, #60), so the advertised 24-hour lifetime is real rather
than "until TouchDesigner restarts", and the eviction guard has live sessions
to protect from the first second after a start. Authorization codes and PKCE
material stay in memory. Consent is remembered per client for the session only
(has_consent): a client the human already allowed gets its next code without a
dialog until TD restarts or the registrations are cleared.

Notable events are appended to an event log (log_path; by default an
`oauth_events.log` beside the store) (#52). A failed connection is otherwise invisible
from the server side — the only record lives in the client's own logs — and the
failure that motivated this (a client presenting a client_id the server had
forgotten) is diagnosable in seconds from `store_load`, `client_evict` and
`authorize_reject` lines. The log records no secret material: tokens,
authorization codes, PKCE verifiers and challenges never reach it.
"""

import secrets
import hashlib
import base64
import json
import os
import time
import unicodedata
import urllib.parse


class OAuthProvider:
    """OAuth 2.1 authorization server for MCP authentication."""

    # Registrations are unauthenticated to create (/register is open), so the
    # table has to be bounded. See register_client for how a victim is chosen.
    _MAX_CLIENTS = 100

    def __init__(self, code_ttl=300, token_ttl=86400, store_path=None, log_path=None,
                 token_store_path=None):
        self._clients = {}       # client_id -> {name, redirect_uris, last_used}
        self._auth_codes = {}    # code -> {client_id, code_challenge, redirect_uri, expires}
        self._tokens = {}        # token -> {client_id, expires}
        # Clients the human has allowed this session (#60). Never persisted: a
        # restart is the one event that must bring the dialog back.
        self._consented = set()
        self.code_ttl = code_ttl    # 5 min default
        self.token_ttl = token_ttl  # 24 hr default
        # Optional on-disk persistence for client registrations only (#46).
        # None -> pure in-memory (tests, and the historical default). May be a
        # plain path or a zero-argument callable returning one (#52).
        self._store_path = store_path
        # Event log location, same contract (#68). None keeps the legacy
        # derivation: an oauth_events.log beside the store.
        self._log_path_src = log_path
        # Live tokens, same contract (#60). None -> tokens die with the process.
        self._token_store = token_store_path
        self._load_clients()
        self._load_tokens()

    # ── Registration persistence (#46) ───────────────────────────

    def _resolve_store_path(self):
        """Resolve the store location now, rather than trusting one captured at
        construction (#52).

        The host passes a callable because the location depends on live state:
        the server Port today (#68), and before that the project folder, which
        moved on Save As. A path frozen at __init__ would keep writing
        registrations to the old location, and the next launch would come up
        with an empty table — stranding every client that still has a client_id
        cached. Never raises; an unusable store degrades to in-memory."""
        return self._resolve(self._store_path)

    @staticmethod
    def _resolve(value):
        """A plain path, or a zero-argument callable returning one. A callable
        that raises, or anything that is not a non-empty string, resolves to
        None: an unusable location degrades to in-memory, never to an error."""
        if callable(value):
            try:
                value = value()
            except Exception:
                return None
        return value if isinstance(value, str) and value else None

    def _load_clients(self):
        """Load persisted client registrations, if a store is configured.

        Best-effort and defensive: a missing/corrupt/foreign file must never
        break startup. Every record is shape-checked and each redirect_uri is
        re-filtered through the current _safe_redirect_uri, so a URI that was
        acceptable under an older policy but is now rejected (see #27) is
        dropped on load rather than trusted from disk.
        """
        store = self._resolve_store_path()
        if not store:
            return
        try:
            with open(store, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except OSError:
            # No store yet. Ordinary on first run — but it is also exactly the
            # state that dead-ends a client holding a cached client_id, so say
            # so rather than failing silently (#52).
            self.log_event("store_load", result="absent", clients=0, path=store)
            return
        except ValueError:
            self.log_event("store_load", result="corrupt", clients=0, path=store)
            return
        if not isinstance(data, dict):
            self.log_event("store_load", result="malformed", clients=0, path=store)
            return
        now = time.time()
        for cid, rec in data.items():
            if len(self._clients) >= self._MAX_CLIENTS:
                break
            if not isinstance(cid, str) or not isinstance(rec, dict):
                continue
            name = rec.get("name")
            uris = rec.get("redirect_uris")
            if not isinstance(uris, list):
                continue
            safe = [u for u in uris if isinstance(u, str) and self._safe_redirect_uri(u)]
            # last_used feeds eviction ordering. It is only written when the
            # store is rewritten, so a persisted value can lag by a session;
            # anything missing or malformed counts as "used now" so a fresh
            # store never makes an active client look idle.
            last_used = rec.get("last_used")
            if not isinstance(last_used, (int, float)) or isinstance(last_used, bool):
                last_used = now
            self._clients[cid] = {
                "name": name if isinstance(name, str) else "Unknown Client",
                "redirect_uris": safe,
                "last_used": float(last_used),
            }
        self.log_event("store_load", result="ok", clients=len(self._clients),
                       path=store)

    def _save_clients(self):
        """Persist client registrations atomically. Best-effort — a write
        failure must not break registration (persistence is a convenience,
        not part of the auth contract)."""
        store = self._resolve_store_path()
        if not store:
            return
        try:
            d = os.path.dirname(store)
            if d:
                os.makedirs(d, exist_ok=True)
            tmp = store + ".tmp"
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(self._clients, f)
            os.replace(tmp, store)
        except OSError:
            pass

    # ── Token persistence (#60) ──────────────────────────────────

    def _resolve_token_store(self):
        return self._resolve(self._token_store)

    def _load_tokens(self):
        """Load persisted tokens, dropping expired ones and any whose client is
        no longer registered. Best-effort: a missing or corrupt file is logged
        by count only; token values never reach the log."""
        store = self._resolve_token_store()
        if not store:
            return
        try:
            with open(store, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except OSError:
            self.log_event("token_load", result="absent", tokens=0)
            return
        except ValueError:
            self.log_event("token_load", result="corrupt", tokens=0)
            return
        if not isinstance(data, dict):
            self.log_event("token_load", result="malformed", tokens=0)
            return
        now = time.time()
        dropped = 0
        for token, info in data.items():
            if (isinstance(token, str) and isinstance(info, dict)
                    and isinstance(info.get("client_id"), str)
                    and isinstance(info.get("expires"), (int, float))
                    and not isinstance(info.get("expires"), bool)
                    and info["expires"] > now
                    and info["client_id"] in self._clients):
                self._tokens[token] = {"client_id": info["client_id"],
                                       "expires": float(info["expires"])}
            else:
                dropped += 1
        self.log_event("token_load", result="ok", tokens=len(self._tokens), dropped=dropped)
        if dropped:
            self._save_tokens()

    def _save_tokens(self):
        """Persist live tokens atomically, 0600 where the OS honours it.
        Best-effort: a write failure must not break a session that was just
        issued; it only shortens it to the process lifetime."""
        store = self._resolve_token_store()
        if not store:
            return
        try:
            d = os.path.dirname(store)
            if d:
                os.makedirs(d, exist_ok=True)
            tmp = store + ".tmp"
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(self._tokens, f)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, store)
        except OSError:
            pass

    def _remove_token_store(self):
        store = self._resolve_token_store()
        if store:
            for stale in (store, store + ".tmp"):
                try:
                    os.remove(stale)
                except OSError:
                    pass

    # ── Consent memory (#60) ─────────────────────────────────────

    def has_consent(self, client_id):
        """True when the human allowed this client earlier in the session and it
        is still registered. The caller may then issue a code without a dialog."""
        return client_id in self._consented and client_id in self._clients

    def revoke_access(self):
        """End every session but keep the registrations: tokens, unused
        authorization codes and remembered consent go, along with the token
        file. Each client stays registered under its client id, so its next
        request is refused, it signs in again, and the consent panel asks the
        human again. Unlike clear_registrations(), a client that caches its
        client id (the Desktop bridge does, in ~/.mcp-auth) recovers on its
        own instead of being refused as unknown_client_id. Returns
        (tokens revoked, distinct clients they belonged to)."""
        tokens = len(self._tokens)
        clients = len({info.get("client_id") for info in self._tokens.values()})
        self._tokens = {}
        self._auth_codes = {}
        self._consented = set()
        self._remove_token_store()
        self.log_event('access_revoke', tokens=tokens, clients=clients)
        return tokens, clients

    def clear_registrations(self):
        """Forget every client and session: registrations, tokens and
        authorization codes. The user asked for it from the component's Storage
        page (#68). Returns the number of registrations dropped. Every connected
        client must register and consent again.

        The store file is emptied, not deleted: the pre-#68 sidecar beside the
        project is imported only while no store exists, so deleting the store
        would bring every client the user just cleared back on the next init."""
        n = len(self._clients)
        self._clients = {}
        self._tokens = {}
        self._auth_codes = {}
        self._consented = set()
        self._save_clients()
        self._remove_token_store()
        self.log_event('store_clear', clients=n)
        return n

    def reload_state(self, reason):
        """End every session and re-read registrations and tokens from the
        store the path resolves to now. The store, token file and log are keyed
        by Port (#68): after a Port change the provider still held the old
        port's clients and, on its next save, wrote them over the new port's
        file, while every client registered on the new port was refused as
        unknown_client_id. Returns the number of registrations loaded."""
        self._clients = {}
        self._tokens = {}
        self._auth_codes = {}
        self._consented = set()
        self._load_clients()
        self._load_tokens()
        self.log_event('session_reset', reason=reason)
        return len(self._clients)

    def _touch(self, client_id):
        """Mark a registration as live, for eviction ordering (#52).

        Not persisted on every call — the store is only rewritten on
        register/evict, and the ordering only has to be approximately right."""
        rec = self._clients.get(client_id)
        if rec is not None:
            rec["last_used"] = time.time()

    # ── Event log (#52) ──────────────────────────────────────────

    _LOG_MAX_BYTES = 256 * 1024
    _LOG_VALUE_MAX = 200

    def _log_path(self):
        if self._log_path_src is not None:
            return self._resolve(self._log_path_src)
        store = self._resolve_store_path()
        if not store:
            return None
        return os.path.join(os.path.dirname(store) or ".", "oauth_events.log")

    # Bound on a client_name as rendered to a human. Long enough for the real
    # ones ("Claude Code (touchdesigner)" is 27), short enough that a crafted
    # value cannot push the surrounding dialog text out of view.
    _NAME_MAX = 64
    _REDIRECT_MAX = 512          # see _safe_redirect_uri

    @classmethod
    def _display_name(cls, value):
        """Collapse a registered client_name to one short, single-line label.

        /register is unauthenticated and this string is rendered in the TD
        consent dialog — the only human gate on execute_code. Left raw, embedded
        newlines let a caller forge extra dialog lines ("already authorized,
        click Allow") and sheer length pushes the genuine prompt below the fold,
        turning a consent prompt into a phishing surface. This is the same
        treatment _log_value already applies to stop the value forging log
        lines; the dialog needed it more than the log did.

        Applied on registration so the payload never reaches the store, and
        again on read so a store written before this existed is still rendered
        safely.
        """
        text = "" if value is None else str(value)
        # Cc (C0/C1 controls) AND Cf (format chars). Cf matters because bidi
        # overrides like U+202E are neither control chars by the ord() test nor
        # whitespace by isspace(), so they survived both filters and can make
        # the rendered name read as something other than what it is.
        text = "".join(
            c if (0x20 <= ord(c) != 0x7f and unicodedata.category(c) != "Cf")
            else " " for c in text)
        text = " ".join(text.split())          # collapse any run of whitespace
        if len(text) > cls._NAME_MAX:
            text = text[:cls._NAME_MAX - 1] + "\u2026"
        return text or "Unknown Client"

    @classmethod
    def _log_value(cls, value):
        """Render one field value as a single safe token.

        client_name and redirect_uri reach this from the unauthenticated
        /register and /authorize endpoints, so an unsanitised value could embed
        newlines and forge whole log lines. Strip control characters, bound the
        length, and quote anything that would otherwise split on whitespace."""
        text = "" if value is None else str(value)
        text = "".join(c for c in text if ord(c) >= 0x20 and ord(c) != 0x7f)
        if len(text) > cls._LOG_VALUE_MAX:
            text = text[:cls._LOG_VALUE_MAX] + "..."
        if text == "" or " " in text or '"' in text:
            text = '"' + text.replace('"', "'") + '"'
        return text

    def log_event(self, event, **fields):
        """Append one line to the event log. Best-effort, never raises —
        diagnostics must not be able to break the auth path.

        Records no secret material by construction: access tokens, authorization
        codes, PKCE verifiers and challenges are never passed in. client_id is
        public under PKCE and already sits in the store file, so it is logged in
        full — correlating it with the client's own logs is the whole point."""
        path = self._log_path()
        if not path:
            return
        try:
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            parts = [stamp, str(event)]
            parts.extend(f"{k}={self._log_value(v)}" for k, v in fields.items())
            directory = os.path.dirname(path)
            if directory:
                os.makedirs(directory, exist_ok=True)
            self._rotate_log(path)
            with open(path, 'a', encoding='utf-8') as f:
                f.write(" ".join(parts) + "\n")
        except (OSError, ValueError):
            pass

    def _rotate_log(self, path):
        """Single-generation rotation, so an unauthenticated endpoint can't grow
        the log without bound."""
        try:
            if os.path.getsize(path) < self._LOG_MAX_BYTES:
                return
            os.replace(path, path + ".1")
        except OSError:
            pass

    # ── RFC 8414: Authorization Server Metadata ──────────────────

    def get_client_name(self, client_id):
        """Display name for a registered client, safe to render to a human.

        Sanitized again here, not only at registration: a store written before
        _display_name existed can still hold a raw payload, and this is the call
        the consent dialog goes through.
        """
        client = self._clients.get(client_id, {})
        return self._display_name(client.get("name", ""))

    def server_metadata(self, base_url):
        return {
            "issuer": base_url,
            "authorization_endpoint": base_url + "/authorize",
            "token_endpoint": base_url + "/token",
            "registration_endpoint": base_url + "/register",
            "revocation_endpoint": base_url + "/revoke",
            "revocation_endpoint_auth_methods_supported": ["none"],
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
        }

    # ── RFC 9728: Protected Resource Metadata ────────────────────

    def resource_metadata(self, base_url):
        return {
            "resource": base_url + "/mcp",
            "authorization_servers": [base_url],
        }

    # ── RFC 7591: Dynamic Client Registration ────────────────────

    def register_client(self, body):
        """Register a new OAuth client. Returns client info dict.

        Tolerates malformed field types (#36): a non-dict body, a non-string
        client_name, or a non-list redirect_uris must not raise — the endpoint
        rejects a non-object body with 400, and everything here degrades to a
        safe default rather than an AttributeError/TypeError in the callback.
        """
        if not isinstance(body, dict):
            body = {}
        client_id = secrets.token_urlsafe(24)
        name = self._display_name(body.get("client_name", ""))
        raw_uris = body.get("redirect_uris", [])
        if not isinstance(raw_uris, list):
            raw_uris = []
        uris = [u for u in raw_uris
                if isinstance(u, str) and self._safe_redirect_uri(u)]
        # Bound growth — /register is unauthenticated, so the table must not be
        # allowed to grow without limit. Evict the least-recently-*used* client,
        # not the least-recently-registered one (#52): a stable client registers
        # once and never again, so insertion order put the longest-serving,
        # most reliable registration first in line to be dropped while sparing
        # churn. Dropping a registration a client still has cached dead-ends its
        # re-auth loop, so log the eviction — it is otherwise invisible.
        if len(self._clients) >= self._MAX_CLIENTS:
            # Never evict a registration that is backing a live token. /register
            # is unauthenticated, so without this a flood of junk registrations
            # evicts every real client — measured: 120 registrations in ~2s
            # dropped all 11 legitimate ones. _touch-on-validate only protects a
            # client that happens to be mid-request during the flood. An evicted
            # client dead-ends in the unknown_client_id re-auth loop and needs a
            # manual logout to recover, so this is a denial of service on
            # authentication, not just cache churn.
            in_use = {info["client_id"] for info in self._tokens.values()}
            candidates = [c for c in self._clients if c not in in_use]
            if not candidates:
                # Every slot is an authenticated session. Refuse the new
                # registration rather than break one of them — failing the
                # newcomer is recoverable, evicting a live session is not.
                self.log_event("register_refused", reason="all_clients_in_use",
                               limit=self._MAX_CLIENTS)
                return {"error": "temporarily_unavailable",
                        "error_description": "Registration table is full of active "
                                             "sessions. Try again later."}
            victim = min(candidates,
                         key=lambda c: self._clients[c].get("last_used", 0))
            evicted = self._clients.pop(victim)
            self._consented.discard(victim)
            self.log_event("client_evict", client_id=victim,
                           name=evicted.get("name"),
                           idle_s=int(time.time() - evicted.get("last_used", 0)),
                           limit=self._MAX_CLIENTS)
        self._clients[client_id] = {"name": name, "redirect_uris": uris,
                                    "last_used": time.time()}
        self._save_clients()  # persist registrations (#46) — no-op without a store
        self.log_event("client_register", client_id=client_id, name=name,
                       redirect_uris=" ".join(uris))
        return {
            "client_id": client_id,
            "client_name": name,
            "redirect_uris": uris,
            "grant_types": ["authorization_code"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        }

    # ── Authorization ────────────────────────────────────────────

    def validate_auth_params(self, params):
        """Validate authorization request parameters. Returns error string or None.

        Marks the client as recently used on success (#52) — an in-flight
        authorization is proof the registration is live, and must not be the one
        eviction chooses."""
        client_id = params.get("client_id", "")
        redirect_uri = params.get("redirect_uri", "")
        code_challenge = params.get("code_challenge", "")
        method = params.get("code_challenge_method", "S256")
        resp_type = params.get("response_type", "code")

        if resp_type != "code":
            return "Unsupported response_type (must be 'code')"
        if not client_id or client_id not in self._clients:
            return "Unknown or missing client_id"
        if method != "S256":
            return "Only S256 code_challenge_method is supported"
        if not code_challenge:
            return "Missing code_challenge (PKCE required)"

        # Single source of truth for redirect resolution — the same rule the
        # consent (allow AND deny) paths use, so authorization and consent can
        # never disagree about which URI a request binds to (#27).
        if self._registered_redirect(client_id, redirect_uri) is None:
            return "No matching registered redirect_uri"
        self._touch(client_id)
        return None

    # Short, greppable codes for the human-readable messages above. Kept here so
    # the log vocabulary can't drift from the messages it describes (#52).
    # Order matters: the S256 message contains "code_challenge_method", which
    # also contains "code_challenge".
    _REASON_SLUGS = (
        ("client_id", "unknown_client_id"),
        ("redirect_uri", "unregistered_redirect_uri"),
        ("code_challenge_method", "unsupported_challenge_method"),
        ("code_challenge", "missing_pkce_challenge"),
        ("response_type", "unsupported_response_type"),
    )

    @classmethod
    def reason_slug(cls, error):
        """Map a validate_auth_params message to a stable code for the log."""
        for needle, slug in cls._REASON_SLUGS:
            if needle in (error or ""):
                return slug
        return "invalid_request"

    # Appended to an unknown-client rejection on the authorize page. The
    # request arrives from the browser, so the server cannot tell which client
    # sent it; name the recovery for each client that caches its id.
    RECOVERY_HINT = (
        "This connection was set up against an earlier server session.\n"
        "Claude Code: run  claude mcp logout <server name>  "
        "(or /mcp \u2192 Clear authentication), then reconnect.\n"
        "Claude Desktop: delete the ~/.mcp-auth folder, then turn the "
        "TouchDesigner plugin off and on.")

    @classmethod
    def recovery_hint(cls, error):
        """The validate_auth_params message with a recovery path appended when
        the client id is unknown: the one rejection the user can fix alone."""
        if cls.reason_slug(error) != "unknown_client_id":
            return error
        return error + ". " + cls.RECOVERY_HINT

    def handle_consent(self, form):
        """Process POST /authorize form. Returns redirect URL."""
        action = form.get("action", "deny")
        client_id = form.get("client_id", "")
        redirect_uri = form.get("redirect_uri", "")
        code_challenge = form.get("code_challenge", "")
        state = form.get("state", "")

        # Resolve a redirect we can trust for the deny/error paths: it must be a
        # currently-registered URI of this client. A raw caller-supplied
        # redirect_uri (POST /authorize reaches here with unvetted form fields)
        # is never echoed back — an unknown client or forged URI falls back to
        # the local error page instead of an attacker-chosen URL (#27).
        safe_target = self._registered_redirect(client_id, redirect_uri)

        if action != "allow" or not client_id or client_id not in self._clients:
            # A denial is a judgement about the client: forget any earlier allow.
            self._consented.discard(client_id)
            self.log_event("consent_deny", client_id=client_id,
                           known=client_id in self._clients, action=action)
            return self._denied_redirect(safe_target, state)

        # Re-validate against registration — the POST /authorize path reaches
        # here with raw form fields, so don't trust redirect_uri/challenge blindly.
        invalid = self.validate_auth_params({
            "client_id": client_id, "redirect_uri": redirect_uri,
            "code_challenge": code_challenge, "response_type": "code",
            "code_challenge_method": "S256",
        })
        if invalid:
            self.log_event("consent_deny", client_id=client_id,
                           reason=self.reason_slug(invalid), detail=invalid)
            return self._denied_redirect(safe_target, state)

        # safe_target is guaranteed non-None here: validate_auth_params passed,
        # and it resolves via the same _registered_redirect. Build the
        # code-bearing redirect from it, never the raw form value — an omitted
        # redirect_uri (valid when exactly one is registered) would otherwise
        # produce a relative "?code=..." that strands the code on the local page.
        code = secrets.token_urlsafe(32)
        self._auth_codes[code] = {
            "client_id": client_id,
            "code_challenge": code_challenge,
            "redirect_uri": safe_target,
            "expires": time.time() + self.code_ttl,
        }
        self._cleanup()
        self._consented.add(client_id)
        self.log_event("consent_allow", client_id=client_id,
                       redirect_uri=safe_target)

        params = {"code": code}
        if state:
            params["state"] = state
        sep = "&" if "?" in safe_target else "?"
        return safe_target + sep + urllib.parse.urlencode(params)

    # ── Token Endpoint ───────────────────────────────────────────

    def exchange(self, form):
        """Exchange authorization code for access token.

        Returns dict — success has 'access_token', error has 'error'.
        """
        grant_type = form.get("grant_type", "")
        code = form.get("code", "")
        verifier = form.get("code_verifier", "")
        client_id = form.get("client_id", "")

        # The authorization code, PKCE verifier and issued token are secrets and
        # are never logged — only which check rejected the exchange (#52).
        if grant_type != "authorization_code":
            self.log_event("token_reject", client_id=client_id,
                           reason="unsupported_grant_type")
            return {"error": "unsupported_grant_type"}
        if code not in self._auth_codes:
            self.log_event("token_reject", client_id=client_id,
                           reason="unknown_or_expired_code")
            return {"error": "invalid_grant", "error_description": "Unknown or expired code"}

        auth = self._auth_codes[code]
        if time.time() > auth["expires"]:
            del self._auth_codes[code]
            self.log_event("token_reject", client_id=client_id,
                           reason="code_expired")
            return {"error": "invalid_grant", "error_description": "Code expired"}
        if auth["client_id"] != client_id:
            self.log_event("token_reject", client_id=client_id,
                           reason="client_mismatch")
            return {"error": "invalid_client"}
        if not self._verify_pkce(verifier, auth["code_challenge"]):
            self.log_event("token_reject", client_id=client_id,
                           reason="pkce_failed")
            return {"error": "invalid_grant", "error_description": "PKCE verification failed"}

        del self._auth_codes[code]  # single-use

        token = secrets.token_urlsafe(48)
        self._tokens[token] = {
            "client_id": client_id,
            "expires": time.time() + self.token_ttl,
        }
        self._touch(client_id)
        self._save_tokens()  # #60: the 24h lifetime survives a restart
        self.log_event("token_issue", client_id=client_id,
                       expires_in=int(self.token_ttl))
        return {
            "access_token": token,
            "token_type": "bearer",
            "expires_in": int(self.token_ttl),
        }

    # ── Token Validation ─────────────────────────────────────────

    def validate(self, token):
        """Check bearer token. Returns client_id string or None."""
        if not token or token not in self._tokens:
            return None
        info = self._tokens[token]
        if time.time() > info["expires"]:
            del self._tokens[token]
            self._save_tokens()
            return None
        # Every authenticated request lands here, making this the truest signal
        # of which registration is actually in use. Deliberately not logged —
        # it would flood — but it keeps the active client safe from eviction.
        self._touch(info["client_id"])
        return info["client_id"]

    # ── RFC 7009: Token Revocation ───────────────────────────────

    def revoke(self, token, client_id=None):
        """Revoke an access token. Only the owning client may revoke it; an
        unknown or foreign token is a silent no-op. The HTTP endpoint returns 200
        either way (RFC 7009 §2.2) so this return value is for callers/tests only."""
        info = self._tokens.get(token)
        revoked = bool(info) and (client_id is None or info["client_id"] == client_id)
        if revoked:
            self._tokens.pop(token, None)
        self._cleanup()  # parity with exchange/handle_consent: sweep expired entries
        if revoked:
            self._save_tokens()
        return revoked

    # ── Internal ─────────────────────────────────────────────────

    @staticmethod
    def _verify_pkce(verifier, challenge):
        if not verifier or not challenge:
            return False
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        return secrets.compare_digest(computed, challenge)

    # Schemes that can execute or read local content if a browser follows them.
    _UNSAFE_SCHEMES = frozenset(('javascript', 'data', 'vbscript', 'file', 'blob'))

    @classmethod
    def _safe_redirect_uri(cls, uri):
        """True only for a redirect the consent page can safely navigate to.

        The consent page sets window.location to this value, so it must be
        parsed the way a browser would. A bare scheme split (the old check) let
        " javascript:alert(1)" and "\\tdata:text/html,..." through — a browser
        strips leading whitespace and control characters during navigation,
        re-exposing the dangerous scheme. So reject any surrounding/embedded
        whitespace or control chars up front, then parse with a real URI parser
        and reject script/data/file schemes, fragments, and malformed values.
        http(s) must carry a host; native-app custom schemes (myapp:/cb) are
        allowed. (#27)
        """
        if not isinstance(uri, str) or not uri:
            return False
        # Length cap, for the same reason client_name has one: this string is
        # rendered in the consent dialog, and sheer length pushes the genuine
        # prompt out of view. B-1 capped the name and left this uncapped.
        if len(uri) > cls._REDIRECT_MAX:
            return False
        # Browsers ignore these during navigation, so any whitespace or control
        # char anywhere is a normalization-bypass vector — refuse outright.
        if any(ord(c) <= 0x20 or ord(c) == 0x7f or c.isspace() for c in uri):
            return False
        try:
            parsed = urllib.parse.urlparse(uri)
        except ValueError:
            return False
        scheme = parsed.scheme.lower()
        if not scheme or scheme in cls._UNSAFE_SCHEMES:
            return False
        if parsed.fragment:
            return False
        if scheme in ('http', 'https') and not parsed.netloc:
            return False
        # Userinfo turns the authority into a lie the dialog would repeat:
        # https://claude.ai@evil.example/cb has netloc 'claude.ai@evil.example'
        # and hostname 'evil.example'. Nothing legitimate registers credentials
        # in a redirect URI, so refuse them outright rather than relying on the
        # dialog to render the authority correctly.
        if parsed.username or parsed.password or '@' in parsed.netloc:
            return False
        return True

    def _registered_redirect(self, client_id, redirect_uri):
        """The single source of truth for which redirect URI a request binds to.

        Returns an exact, currently-registered, still-safe URI, or None when the
        request can't be bound to one. Called by validate_auth_params (auth),
        and by handle_consent for both the allow (code-bearing) and deny/error
        redirects — so those paths can never drift (#27). An unknown client,
        forged/unregistered redirect_uri, or an omitted redirect_uri when the
        choice is ambiguous all yield None, and the caller falls back to the
        local error page rather than an attacker-influenced URL."""
        client = self._clients.get(client_id)
        if not client:
            return None
        registered = client.get("redirect_uris") or []
        if redirect_uri:
            if redirect_uri in registered and self._safe_redirect_uri(redirect_uri):
                return redirect_uri
            return None
        # Omitted redirect_uri is unambiguous only when exactly one is
        # registered; with several, RFC 6749 §3.1.2.3 requires the client to
        # send one, so we refuse rather than guess.
        if len(registered) == 1 and self._safe_redirect_uri(registered[0]):
            return registered[0]
        return None

    @staticmethod
    def _denied_redirect(redirect_uri, state=""):
        """Build an access_denied redirect. redirect_uri must already be a
        trusted (registered+validated) URI or None — callers pass the result of
        _registered_redirect, never a raw form value. None -> local error page."""
        if not redirect_uri:
            return "/"
        params = {"error": "access_denied"}
        if state:
            params["state"] = state
        sep = "&" if "?" in redirect_uri else "?"
        return redirect_uri + sep + urllib.parse.urlencode(params)

    def _cleanup(self):
        now = time.time()
        for store in (self._auth_codes, self._tokens):
            expired = [k for k, v in store.items() if now > v.get("expires", 0)]
            for k in expired:
                del store[k]
