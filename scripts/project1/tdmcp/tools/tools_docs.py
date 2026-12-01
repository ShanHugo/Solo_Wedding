"""Documentation tools — read TouchDesigner docs (offline help / live wiki).

This module's first concern is the *extractor +
section splitter*: turn a MediaWiki help page (HTML) into clean, sectioned
markdown. Everything here is pure — no TD dependency, stdlib ``re``/``html``
only — so it can be developed and tested live through ``execute_code`` against
the real offline-help files before any tool wiring exists.

TD help pages flatten the *full inheritance chain* into a single page
(NoiseTOP inlines all of TOP Class + OP Class), so a whole class page extracts
to ~10K tokens. The splitter exposes the page as an ordered list of sections so
callers can return a small default (operator-specific content + inheritance
summary) and let the agent drill into one section on demand.
"""

import html as _html
import re

from constants import READ_ONLY, error_result
from registry import TOOL_REGISTRY

# ---------------------------------------------------------------------------
# Content extraction — slice the MediaWiki content div, drop chrome
# ---------------------------------------------------------------------------

# The real article body lives in <div id="mw-content-text"> ... and ends at the
# printfooter / catlinks chrome. We slice on the opening marker and cut at the
# first trailing-chrome marker.
_CONTENT_OPEN = 'id="mw-content-text"'
_CONTENT_CUTS = ('<div class="printfooter"', '<div id="catlinks"')

# Table-of-contents navigation block — pure noise for an LLM. It contains
# nested <div>s, so a non-greedy regex stops at the wrong close tag; remove it
# with a balanced-div scan instead (see _strip_balanced_div).
_TOC_OPEN_RE = re.compile(r'<div id="toc\b')
_DIV_TAG_RE = re.compile(r'<(/?)div\b', re.IGNORECASE)
# MediaWiki [edit] section links.
_EDITSECTION_RE = re.compile(
    r'<span class="mw-editsection">.*?</span>\s*(?=</h[1-6]>)', re.DOTALL
)
_SCRIPT_STYLE_RE = re.compile(r'<(script|style)\b.*?</\1>', re.DOTALL | re.IGNORECASE)
# Headings: <h2><span class="mw-headline" id="Members">Members</span></h2>.
# Inner is captured whole so we can pull the id and strip nested lingo spans.
_HEADING_RE = re.compile(r'<h([1-6])\b[^>]*>(.*?)</h\1>', re.DOTALL)
_ID_RE = re.compile(r'id="([^"]+)"')
_TAG_RE = re.compile(r'<[^>]+>')


def _strip_balanced_div(html, open_re):
    """Remove a ``<div>...</div>`` (with nested divs) matched by ``open_re``.

    Regex alone can't match a balanced close across nesting, so we find the
    opening div via ``open_re`` then walk div open/close tags, tracking depth,
    to find its true close. Removes the first match; returns html unchanged if
    none is found.
    """
    m = open_re.search(html)
    if not m:
        return html
    depth = 0
    pos = m.start()
    for tag in _DIV_TAG_RE.finditer(html, m.start()):
        depth += -1 if tag.group(1) else 1
        if depth == 0:
            end = html.find('>', tag.end())
            end = end + 1 if end != -1 else tag.end()
            return html[:pos] + html[end:]
    return html  # unbalanced — leave it rather than truncate the page


def _slice_content(html):
    """Return the inner HTML of the article body, chrome removed.

    Slices from ``id="mw-content-text"`` to the first printfooter/catlinks
    marker. Returns the whole input if the markers aren't found (defensive —
    a malformed page degrades to "strip everything" rather than crashing).
    """
    start = html.find(_CONTENT_OPEN)
    if start != -1:
        # advance past the opening tag's closing '>'
        gt = html.find('>', start)
        if gt != -1:
            html = html[gt + 1:]
    cut = len(html)
    for marker in _CONTENT_CUTS:
        i = html.find(marker)
        if i != -1:
            cut = min(cut, i)
    body = html[:cut]
    body = _SCRIPT_STYLE_RE.sub('', body)
    body = _strip_balanced_div(body, _TOC_OPEN_RE)
    body = _EDITSECTION_RE.sub('', body)
    return body


# ---------------------------------------------------------------------------
# Inline HTML -> markdown-ish text
# ---------------------------------------------------------------------------

# Order matters: structural replacements before the blanket tag strip.
_BLOCK_BREAKS = (
    (re.compile(r'</p>', re.IGNORECASE), '\n'),
    (re.compile(r'<br\s*/?>', re.IGNORECASE), '\n'),
    (re.compile(r'</?blockquote>', re.IGNORECASE), '\n'),
    (re.compile(r'</li>', re.IGNORECASE), '\n'),
    (re.compile(r'<li>', re.IGNORECASE), '\n- '),
    (re.compile(r'</tr>', re.IGNORECASE), '\n'),
    (re.compile(r'</t[dh]>', re.IGNORECASE), ' | '),
    (re.compile(r'</?dt>', re.IGNORECASE), '\n'),
    (re.compile(r'</?dd>', re.IGNORECASE), '\n'),
)
# <code>...</code> -> `...` (preserve the inline-code semantics LLMs rely on).
_CODE_RE = re.compile(r'<code\b[^>]*>(.*?)</code>', re.DOTALL | re.IGNORECASE)
_WS_COLLAPSE_RE = re.compile(r'[ \t]+')
_BLANK_LINES_RE = re.compile(r'\n\s*\n\s*\n+')


def html_to_text(fragment):
    """Convert an HTML fragment to clean markdown-ish text.

    Wraps ``<code>`` in backticks, turns paragraphs/lists/blockquotes/table
    rows into line breaks, strips every remaining tag, unescapes entities, and
    collapses runaway whitespace. stdlib only.
    """
    if not fragment:
        return ''
    text = _CODE_RE.sub(lambda m: '`' + _TAG_RE.sub('', m.group(1)).strip() + '`', fragment)
    for pattern, repl in _BLOCK_BREAKS:
        text = pattern.sub(repl, text)
    text = _TAG_RE.sub('', text)
    text = _html.unescape(text)
    # tidy whitespace: collapse runs of spaces, trim each line, squeeze blanks
    text = _WS_COLLAPSE_RE.sub(' ', text)
    text = '\n'.join(line.strip() for line in text.split('\n'))
    text = _BLANK_LINES_RE.sub('\n\n', text)
    return text.strip()


def _heading_title(inner):
    """Extract the display title from a heading's inner HTML."""
    return _TAG_RE.sub('', inner).strip()


# ---------------------------------------------------------------------------
# Section splitter
# ---------------------------------------------------------------------------


def split_sections(content_html):
    """Split article-body HTML into ordered sections.

    Returns ``(intro_text, sections)`` where ``intro_text`` is the content
    before the first heading and each section is::

        {"level": int, "id": str, "title": str, "text": str}

    Sections are flat and in document order (TD pages don't nest headings).
    Level-1 headings are the inheritance blocks ("TOP Class", "OP Class");
    level-2/3 are Members/Methods and their subsections.
    """
    headings = list(_HEADING_RE.finditer(content_html))
    if not headings:
        return html_to_text(content_html), []

    intro = html_to_text(content_html[:headings[0].start()])

    sections = []
    for i, m in enumerate(headings):
        inner = m.group(2)
        id_match = _ID_RE.search(inner)
        body_start = m.end()
        body_end = headings[i + 1].start() if i + 1 < len(headings) else len(content_html)
        sections.append({
            "level": int(m.group(1)),
            "id": id_match.group(1) if id_match else '',
            "title": _heading_title(inner),
            "text": html_to_text(content_html[body_start:body_end]),
        })
    return intro, sections


# ---------------------------------------------------------------------------
# Page model
# ---------------------------------------------------------------------------

_FIRST_HEADING_RE = re.compile(
    r'<h1[^>]*id="firstHeading"[^>]*>(.*?)</h1>', re.DOTALL | re.IGNORECASE
)


def parse_page(html, title=None):
    """Parse a full help-page HTML document into a structured model.

    ``title`` overrides the page title — needed for the web ``action=parse``
    path, whose HTML is the bare content body (no ``<h1 id="firstHeading">``);
    the API returns the title as a separate field. Offline pages carry the
    firstHeading and need no override.

    Returns::

        {
          "title": str,          # the page's <h1 id="firstHeading"> (or override)
          "intro": str,          # text before the first body heading
          "sections": [ {level, id, title, text}, ... ],
          "inherits": [str, ...] # level-1 heading titles, e.g. ["TOP Class", ...]
        }
    """
    if title is None:
        title_match = _FIRST_HEADING_RE.search(html)
        title = _heading_title(title_match.group(1)) if title_match else ''
    intro, sections = split_sections(_slice_content(html))
    inherits = [s["title"] for s in sections if s["level"] == 1]
    return {
        "title": title,
        "intro": intro,
        "sections": sections,
        "inherits": inherits,
    }


# ---------------------------------------------------------------------------
# Rendering / selection helpers (used by the resolver + tool layers, steps 2-4)
# ---------------------------------------------------------------------------


def sections_available(page):
    """List section labels for the ``sections_available`` response field.

    Disambiguates the repeated Members/Methods headings by suffixing the
    owning inheritance class, e.g. "Members (TOP Class)".
    """
    labels = []
    current_class = page["title"]
    for s in page["sections"]:
        if s["level"] == 1:
            current_class = s["title"]
            labels.append(s["title"])
        else:
            indent = '  ' * (s["level"] - 2)
            labels.append(f"{indent}{s['title']} ({current_class})")
    return labels


def render_default(page):
    """Smart default for ``kind=python``: intro + operator-specific content.

    Returns the page intro, every section *before* the first inheritance
    (level-1) heading — i.e. the operator-specific Members/Methods — and a
    one-line inheritance summary so the agent knows what it can drill into.
    """
    parts = []
    if page["intro"]:
        parts.append(page["intro"])
    for s in page["sections"]:
        if s["level"] == 1:
            break
        parts.append(f"{'#' * s['level']} {s['title']}\n\n{s['text']}".rstrip())
    if page["inherits"]:
        chain = ' → '.join(t.replace(' Class', '') for t in page["inherits"])
        parts.append(f"_Inherits: {chain}. Drill with section=… or fetch the class page._")
    return '\n\n'.join(p for p in parts if p).strip()


def _section_key(s):
    """Normalize a section name/label for case/space-insensitive matching."""
    return re.sub(r'\s+', ' ', s.strip()).lower().replace(' ', '_')


def render_section(page, name):
    """Render a single requested section (and its subsections) as markdown.

    Matches ``name`` against (a) the disambiguated labels emitted by
    ``sections_available`` — so a label copied verbatim from a prior response
    (e.g. ``"Parameters - Common Page (Noise TOP)"`` or ``"Members (TOP
    Class)"``) resolves to exactly that section — then (b) the bare section
    title/id, for callers who pass a plain name. A matched heading carries
    along any deeper (higher-level) headings beneath it until the next
    same-or-shallower heading. Returns ``None`` if nothing matches.
    """
    want = _section_key(name)
    sections = page["sections"]
    start = None

    # (a) exact match against the labels we actually hand back. These are
    #     1:1 and in order with page["sections"], and carry the ` (Class)`
    #     suffix that disambiguates repeated headings — so this resolves the
    #     right section even when several share a title (Members/Methods).
    for i, label in enumerate(sections_available(page)):
        if _section_key(label) == want:
            start = i
            break

    # (b) fall back to the bare title / id (caller typed a plain section name).
    if start is None:
        for i, s in enumerate(sections):
            if _section_key(s["title"]) == want or s["id"].lower() == want:
                start = i
                break
            # also accept the de-suffixed id ("members" matches "Members_2")
            if re.sub(r'_\d+$', '', s["id"].lower()) == want and start is None:
                start = i
    if start is None:
        return None

    base_level = sections[start]["level"]
    parts = []
    for s in sections[start:]:
        if s is not sections[start] and s["level"] <= base_level:
            break
        parts.append(f"{'#' * s['level']} {s['title']}\n\n{s['text']}".rstrip())
    return '\n\n'.join(parts).strip()


_CONCEPT_STOP_RE = re.compile(r'^(parameters\b|info chop|.*info channels$)')


def render_concept_default(page):
    """Smart default for ``kind=concept``: the article prose, not the tables.

    Concept pages interleave overview prose (Summary, Notes, Operator Inputs)
    with large per-page Parameters tables and Info-CHOP channel lists. Return
    the prose but *skip* each bulky Parameters/Info section and everything
    nested beneath it (its level-3 parameter subsections), so the overview
    stays cheap and the tables remain opt-in via ``section=``. Note Parameters
    sections are interleaved with prose (Notes/Operator Inputs typically follow
    them), so we skip-and-resume rather than truncate at the first table. Falls
    back to the full page when nothing remains (short articles).
    """
    parts = []
    if page["intro"]:
        parts.append(page["intro"])
    skip_deeper_than = None  # while set, drop sections nested under a skipped one
    for s in page["sections"]:
        if skip_deeper_than is not None:
            if s["level"] > skip_deeper_than:
                continue  # subsection of the skipped table — drop it too
            skip_deeper_than = None  # next same-or-shallower heading resumes output
        if _CONCEPT_STOP_RE.match(s["title"].lower()):
            skip_deeper_than = s["level"]
            continue
        parts.append(f"{'#' * s['level']} {s['title']}\n\n{s['text']}".rstrip())
    body = '\n\n'.join(p for p in parts if p).strip()
    return body or render_full(page)


def render_full(page):
    """Render the entire page as sectioned markdown (intro + every section)."""
    parts = []
    if page["intro"]:
        parts.append(page["intro"])
    for s in page["sections"]:
        parts.append(f"{'#' * s['level']} {s['title']}\n\n{s['text']}".rstrip())
    return '\n\n'.join(parts).strip()


# ---------------------------------------------------------------------------
# Resolver — query -> help page
# ---------------------------------------------------------------------------
#
# TD help pages come in two flavours, both keyed off the operator type:
#   * Python class page  — "NoiseTOP_Class.htm"  (the Python API surface)
#   * concept page       — "Noise_TOP.htm"       (the article / parameters)
#
# A class page derives directly from opType (``opType[0].upper()+opType[1:]+
# "_Class"``), but a concept page needs inter-word underscores the lowercase
# opType lacks ("moviefileinTOP" -> "Movie_File_In_TOP"). Both are recovered by
# a single *normalized index* built from the dir listing: collapse each filename
# to ``[a-z0-9]`` only, and the same collapse applied to the query (plus a
# "class" suffix for the Python flavour) lands the right file. Proven against
# the real corpus: NoiseTOP_Class, MoviefileinTOP_Class, GlslmultiTOP_Class all
# exist, as do Noise_TOP, Movie_File_In_TOP, GLSL_Multi_TOP.

_NORM_RE = re.compile(r'[^a-z0-9]+')
_TOKEN_RE = re.compile(r'[^a-z0-9]+')


def _norm(s):
    """Collapse a name/query to its bare ``[a-z0-9]`` identity for indexing."""
    return _NORM_RE.sub('', s.lower())


def _stem(filename):
    """Strip a trailing ``.htm``/``.html`` from a help filename."""
    low = filename.lower()
    for ext in ('.htm', '.html'):
        if low.endswith(ext):
            return filename[: -len(ext)]
    return filename


def _kind_of(filename):
    """A file is the Python flavour iff its stem ends in ``_Class``."""
    return 'python' if _stem(filename).lower().endswith('_class') else 'concept'


def build_index(filenames):
    """Build the normalized filename index ``{collapsed_stem: filename}``.

    Sorted + first-wins so resolution is deterministic across runs even if two
    filenames happen to collapse to the same key.
    """
    index = {}
    for fn in sorted(filenames):
        index.setdefault(_norm(_stem(fn)), fn)
    return index


def _hit(filename, matched):
    """Build a resolver result for a single resolved page."""
    stem = _stem(filename)
    return {
        "filename": filename,
        "page": stem,
        "title": stem.replace('_', ' '),
        "kind": _kind_of(filename),
        "matched": matched,
    }


def search_pages(query, filenames, limit=8):
    """Fuzzy-rank help filenames against a free-text query (offline search).

    Offline search is name-only (no page parsing, per the plan): score each
    filename by how well its tokens cover the query tokens — exact token hit >
    prefix hit > substring — with a bonus when the name starts with the query
    and a mild preference for shorter names.
    """
    qtokens = [t for t in _TOKEN_RE.split(query.lower()) if t]
    if not qtokens:
        return []
    scored = []
    for fn in filenames:
        stem_l = _stem(fn).lower()
        ntokens = [t for t in _TOKEN_RE.split(stem_l) if t]
        nset = set(ntokens)
        score = 0
        for qt in qtokens:
            if qt in nset:
                score += 3
            elif any(t.startswith(qt) for t in ntokens):
                score += 2
            elif qt in stem_l:
                score += 1
        if not score:
            continue
        if stem_l.startswith(qtokens[0]):
            score += 2
        scored.append((score, -len(stem_l), fn))
    scored.sort(reverse=True)
    return [fn for _, _, fn in scored[:limit]]


def resolve_query(query, kind, filenames):
    """Resolve ``query`` (+ ``kind``) to a help page given the dir listing.

    ``kind`` is ``auto`` | ``python`` | ``concept``. Returns either a single
    resolved page::

        {"filename","page","title","kind","matched"}

    or, when nothing resolves exactly, search candidates::

        {"candidates": [filename, ...], "kind": kind}

    or ``None`` if even search comes up empty. Resolution order:
      1. exact filename match (caller typed a real page name) — wins outright;
      2. by ``kind``: Python tries ``<opType>Class``; concept tries the bare
         collapsed query; auto tries Python then concept;
      3. fuzzy search fallback.
    """
    query = (query or '').strip()
    if not query:
        return None

    # 1. exact filename match — honour an *explicitly-typed page name*. Only
    #    fire when the query looks like a page name (TD page names carry
    #    underscores, e.g. "Movie_File_In_TOP") or carries an extension. A bare
    #    token like "TOP" or "noiseTOP" is an opType and must flow through the
    #    kind logic below — otherwise a stray "TOP.htm" concept file would
    #    shadow the "TOP_Class" page a kind=python caller asked for.
    ql = query.lower()
    if '_' in query or ql.endswith(('.htm', '.html')):
        ql_htm = ql if ql.endswith(('.htm', '.html')) else ql + '.htm'
        by_name = {fn.lower(): fn for fn in filenames}
        if ql_htm in by_name:
            return _hit(by_name[ql_htm], 'exact')

    index = build_index(filenames)
    nq = _norm(query)

    def lookup(key, matched):
        fn = index.get(key)
        return _hit(fn, matched) if fn else None

    if kind in ('auto', 'python'):
        # Python class page: append "class" unless the query already names one.
        if nq.endswith('class'):
            hit = lookup(nq, 'exact')
        else:
            hit = lookup(nq + 'class', 'class-derive')
        if hit:
            return hit
        if kind == 'python':
            # No class page — fall back to a same-named page (e.g. a base page).
            hit = lookup(nq, 'exact')
            if hit:
                return hit

    if kind in ('auto', 'concept'):
        hit = lookup(nq, 'exact')
        if hit:
            return hit

    # 3. fuzzy search fallback.
    candidates = search_pages(query, filenames)
    if candidates:
        return {"candidates": candidates, "kind": kind}
    return None


# ---------------------------------------------------------------------------
# Source tier — offline file read / live wiki API / auto-detect (step 3)
# ---------------------------------------------------------------------------
#
# Two first-party sources, never a third:
#   * offline — a static MediaWiki mirror the TD installer optionally drops at
#     <samples>/Learn/offlineHelp/https.docs.derivative.ca. Version-exact to the
#     running build, fast, no network. Resolved with the step-2 dir-listing
#     resolver; pages are read straight off disk.
#   * web     — docs.derivative.ca's live MediaWiki API. Always-current, no
#     install. Resolved by deriving/​searching titles through action=parse /
#     list=search.
#
# Vocabulary: user-facing we call the installed mirror "local" (the word
# "offline" reads like a fault state in the UI); internally the helpers keep the
# "offline" name because they resolve Derivative's literal ``offlineHelp`` folder.
# Docssource policy: 'auto' uses local when installed else web; 'local' and
# 'web' force a source. (The plan's param spec — "auto (local-if-present else
# web)" — drives this; local docs are version-exact to the install the MCP runs in.)

import json as _json
import urllib.parse as _urlparse
import urllib.request as _urlrequest

_WIKI_API = "https://docs.derivative.ca/api.php"
_OFFLINE_SUBPATH = ('Learn', 'offlineHelp', 'https.docs.derivative.ca')
# The macOS app bundle spells it OfflineHelp. Default APFS is case-insensitive,
# so the lowercase path usually resolves anyway — but not on a case-sensitive
# volume, where local docs would silently fall back to the web.
_OFFLINE_FOLDERS = ('offlineHelp', 'OfflineHelp')

# Per-request HTTP timeout (seconds) for live-wiki fetches. web_resolve_fetch
# makes up to ~4 sequential calls, all on TD's main thread, so a long timeout ×
# several calls stalls the whole process when the network is slow/unreachable.
# Fail fast — _fetch_web's except turns a timeout/URLError into a clean error.
_HTTP_TIMEOUT = 5


def _default_opener(url, timeout=_HTTP_TIMEOUT):
    """Fetch a URL and return decoded text. Injectable for tests."""
    req = _urlrequest.Request(url, headers={"User-Agent": "TDMCP-docs/1.0"})
    with _urlrequest.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


# --- offline source --------------------------------------------------------


def offline_root(samples_folder=None, path_override=None):
    """Resolve the offline-help anchor directory, or ``None`` if unavailable.

    ``path_override`` (the ``Docspath`` param) wins for nonstandard installs.
    Otherwise the anchor is ``<samples_folder>/Learn/offlineHelp/
    https.docs.derivative.ca``. Import is deferred so the module stays pure.
    """
    import pathlib
    if path_override:
        root = pathlib.Path(path_override)
        return root if root.is_dir() else None
    if not samples_folder:
        return None
    learn, _, site = _OFFLINE_SUBPATH
    for folder in _OFFLINE_FOLDERS:
        root = pathlib.Path(samples_folder, learn, folder, site)
        if root.is_dir():
            return root
    return None


def list_offline(root):
    """List help-page filenames in the offline mirror."""
    return [p.name for p in root.glob('*.htm')]


def read_offline(root, filename):
    """Read an offline help page's raw HTML."""
    import pathlib
    return pathlib.Path(root, filename).read_text(encoding="utf-8", errors="replace")


# --- web source ------------------------------------------------------------


def _web_api(params, opener):
    """Call the wiki API and return parsed JSON."""
    url = _WIKI_API + "?" + _urlparse.urlencode(params)
    return _json.loads(opener(url))


def web_parse(title, opener):
    """Fetch a page via ``action=parse``. Returns ``(title, html)`` or ``None``.

    ``None`` means the page doesn't exist (``missingtitle``). HTML is the bare
    content body (no firstHeading); the resolved title is returned separately.
    """
    data = _web_api({
        "action": "parse", "page": title, "prop": "text",
        "redirects": 1, "disableeditsection": 1, "disabletoc": 1,
        "format": "json", "formatversion": 2,
    }, opener)
    if "error" in data:
        return None
    parse = data.get("parse", {})
    text = parse.get("text")
    if isinstance(text, dict):  # formatversion=1 shape: {"*": "..."}
        text = text.get("*", "")
    return (parse.get("title", title), text or "")


def web_search(query, opener, limit=8):
    """Search page titles via ``action=query&list=search``."""
    data = _web_api({
        "action": "query", "list": "search", "srsearch": query,
        "srlimit": limit, "format": "json", "formatversion": 2,
    }, opener)
    hits = data.get("query", {}).get("search", [])
    return [h["title"] for h in hits]


def _class_title(query):
    """Derive the Python class-page title from an opType (``noiseTOP`` ->
    ``NoiseTOP_Class``). Returns the query unchanged if it already names one."""
    if _norm(query).endswith('class'):
        return query
    return query[0].upper() + query[1:] + '_Class'


def web_resolve_fetch(query, kind, opener):
    """Resolve + fetch a page from the live wiki (no dir listing available).

    Tries direct title derivation first (exact for class pages), then falls
    back to the search API. Returns either a fetched page::

        {"title","html","kind","matched"}

    or search candidates ``{"candidates": [...], "kind": kind}``, or ``None``.
    """
    query = (query or '').strip()
    if not query:
        return None

    attempts = []  # ordered (title, matched) candidates to fetch directly
    explicit = '_' in query or query.lower().endswith(('.htm', '.html'))
    if explicit:
        attempts.append((_stem(query).replace('_', ' '), 'exact'))
    if kind in ('auto', 'python'):
        derived = _class_title(query)
        attempts.append((derived, 'exact' if _norm(query).endswith('class') else 'class-derive'))

    for title, matched in attempts:
        res = web_parse(title, opener)
        if res:
            resolved_title, html = res
            return {
                "title": resolved_title,
                "html": html,
                "kind": 'python' if _stem(resolved_title).lower().endswith(('_class', ' class')) else 'concept',
                "matched": matched,
            }

    # search fallback — prefer a concept title for kind=concept, else top hit.
    titles = web_search(query, opener)
    if not titles:
        return None
    if kind == 'concept':
        chosen = next((t for t in titles if not t.lower().endswith('class')), titles[0])
    else:
        chosen = titles[0]
    res = web_parse(chosen, opener)
    if res:
        resolved_title, html = res
        return {
            "title": resolved_title,
            "html": html,
            "kind": 'python' if _stem(resolved_title).lower().endswith(('_class', ' class')) else 'concept',
            "matched": 'search',
            "candidates": titles,
        }
    return {"candidates": titles, "kind": kind}


# --- unified orchestrator --------------------------------------------------


def fetch_doc(query, kind='auto', *, docssource='auto', samples_folder=None,
              path_override=None, build=None, opener=None):
    """Resolve ``query`` to a page and fetch its raw HTML, choosing the source.

    This is the bridge the tool handler (step 4) calls: it picks offline vs web
    per ``docssource`` (auto = offline-if-present else web), resolves + fetches,
    and returns a uniform result the handler can parse/render::

        {
          "html": str,                 # raw page HTML (parse with parse_page)
          "title": str,                # resolved page title (parse_page override)
          "page": str,                 # page id (local filename stem / web title)
          "kind": "python"|"concept",
          "source": "local"|"web",
          "matched": "exact"|"class-derive"|"search",
          "status": str,               # Docsstatus string
          "candidates": [...],         # present when nothing resolved exactly
          "note": str,                 # optional advisory (web drift / fallback)
        }

    or ``{"error": ...}``. ``opener`` injects HTTP for tests.
    """
    opener = opener or _default_opener
    root = offline_root(samples_folder, path_override)
    use_offline = (docssource == 'local') or (docssource == 'auto' and root is not None)

    if docssource == 'local' and root is None:
        return error_result("Local docs not installed (Docssource=local). "
                            "Install them via the TD installer's offline-help option, "
                            "set Docspath, or use Docssource=web.",
                            code="docs_not_installed")

    if use_offline:
        result = _fetch_offline(query, kind, root, build)
        if result is not None:
            return result
        # Nothing in the local mirror — fall through to web when allowed.
        if docssource == 'local':
            return {**error_result(f"No local page found for {query!r}.", code="not_found"),
                    "status": _offline_status(root, build)}

    # web path (forced, auto-without-local, or auto local-miss fallthrough)
    return _fetch_web(query, kind, opener, offline_missing=use_offline)


def _offline_status(root, build):
    if root is None:
        return "❌ local docs not installed → web"
    return f"✅ local {build}" if build else "✅ local"


def expected_status(docssource='auto', samples_folder=None, path_override=None, build=None):
    """The Docsstatus get_docs would report, worked out without fetching.

    Docsstatus used to change only when get_docs ran, so a component showed
    whatever the exporting machine last saw — '🌐 web' on a Mac whose install
    has the local mirror. This is the same source choice as fetch_doc.
    """
    if docssource == 'web':
        return "\U0001f310 web"
    root = offline_root(samples_folder, path_override)
    if docssource == 'local' and root is None:
        return "❌ local docs not installed"
    return _offline_status(root, build)


def _fetch_offline(query, kind, root, build):
    """Offline branch of fetch_doc. ``None`` if the query resolves to nothing."""
    res = resolve_query(query, kind, list_offline(root))
    if res is None:
        return None
    status = _offline_status(root, build)
    if "candidates" in res:
        return {"candidates": [_stem(c) for c in res["candidates"]],
                "kind": res["kind"], "source": "local", "status": status}
    return {
        "html": read_offline(root, res["filename"]),
        "title": None,  # local pages carry their own firstHeading
        "page": res["page"],
        "kind": res["kind"],
        "source": "local",
        "matched": res["matched"],
        "status": status,
    }


def _fetch_web(query, kind, opener, offline_missing=False):
    """Web branch of fetch_doc."""
    status = "\U0001f310 web"
    note = ("Web docs are 'latest' — on an older TD build they may show "
            "newer operators/parameters than your install.")
    if offline_missing:
        note = "Not in the local docs; fetched from web. " + note
    try:
        res = web_resolve_fetch(query, kind, opener)
    except Exception as e:
        return {**error_result(f"Web docs fetch failed: {e}", code="docs_fetch_failed"), "status": status}
    if res is None:
        return {**error_result(f"No documentation page found for {query!r}.", code="not_found"),
                "status": status}
    if "html" not in res:  # candidates only
        return {"candidates": res["candidates"], "kind": res.get("kind", kind),
                "source": "web", "status": status, "note": note}
    out = {
        "html": res["html"],
        "title": res["title"],
        "page": res["title"],
        "kind": res["kind"],
        "source": "web",
        "matched": res["matched"],
        "status": status,
        "note": note,
    }
    if "candidates" in res:
        out["candidates"] = res["candidates"]
    return out


# ---------------------------------------------------------------------------
# Tool layer — schema, handler, registration (step 4)
# ---------------------------------------------------------------------------

GET_DOCS = {
    "name": "get_docs",
    "description": (
        "Look up TouchDesigner documentation: the Python API (class "
        "members/methods) and conceptual operator articles. Use BEFORE writing "
        "execute_code against an unfamiliar TD Python method (the most "
        "hallucination-prone surface), or for concepts beyond what get_help's "
        "parameter listings cover. Don't guess Python members.\n"
        "query: an opType ('noiseTOP'), a class/base page ('TOP_Class', "
        "'OP_Class'), an explicit page name ('Movie_File_In_TOP'), or free text. "
        "kind: 'python' = class API (default for opTypes), 'concept' = the "
        "article, 'auto'. A class page inlines its FULL inheritance (~10K "
        "tokens); the default returns only operator-specific members/methods + "
        "the inheritance chain. Drill deeper by re-calling with `section` (e.g. "
        "fetch query='TOP_Class', section='Members'). The response lists "
        "`sections_available`. Reads local docs when installed (the bundled "
        "offline-help mirror), else the live docs.derivative.ca wiki."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "opType, class/base page name, explicit page name, or free text",
            },
            "kind": {
                "type": "string",
                "enum": ["auto", "python", "concept"],
                "default": "auto",
                "description": "'python' = class API members/methods; 'concept' = operator article; 'auto' prefers python for opTypes",
            },
            "section": {
                "type": "string",
                "description": "Drill into one section from a prior call's `sections_available` (e.g. 'Members', 'Methods', 'Parameters - Common Page')",
            },
        },
        "required": ["query"],
    },
    "annotations": READ_ONLY,
}

# Per-session cache of parsed pages, keyed by (source, page-id). Pages are
# immutable for a session; parsing is the expensive part, so this makes a
# default lookup followed by section drill-downs essentially free.
_docs_page_cache = {}

# Hard ceiling on the rendered `content` field. The section design returns small
# chunks, but a single huge section (or a full-page render) can exceed 20K+
# tokens; cap it and tell the caller to narrow. ~4 chars/token.
_MAX_CONTENT_CHARS = 30000


def _cap_content(content):
    """Truncate `content` to _MAX_CONTENT_CHARS on a line boundary with a marker.
    Returns it unchanged when under the cap (the common case)."""
    if not content or len(content) <= _MAX_CONTENT_CHARS:
        return content
    cut = content.rfind('\n', 0, _MAX_CONTENT_CHARS)
    if cut < _MAX_CONTENT_CHARS // 2:
        cut = _MAX_CONTENT_CHARS
    return (content[:cut].rstrip()
            + f"\n\n…[truncated: {len(content)} chars total. "
              f"Narrow with a more specific `section=` from sections_available.]")


def _read_docs_config(server):
    """Read Docssource / Docspath from the server COMP. Defaults if absent.

    The params are added to the COMP in the .toe; degrade gracefully (auto /
    no override) when running against a COMP that predates them.
    """
    docssource, path_override = 'auto', None
    try:
        comp = server.ownerComp
        src = getattr(comp.par, 'Docssource', None)
        if src is not None:
            docssource = src.eval() or 'auto'
        path = getattr(comp.par, 'Docspath', None)
        if path is not None:
            path_override = path.eval() or None
    except Exception:
        pass
    return docssource, path_override


def refresh_docs_status(server):
    """Set Docsstatus from the current config. Called at init and when
    Docssource or Docspath changes."""
    docssource, path_override = _read_docs_config(server)
    _set_docs_status(server, expected_status(
        docssource, getattr(app, 'samplesFolder', None), path_override,
        getattr(app, 'build', '') or ''))


def _set_docs_status(server, status):
    """Reflect the source actually used into the Docsstatus display par."""
    if not status:
        return
    try:
        par = getattr(server.ownerComp.par, 'Docsstatus', None)
        if par is not None:
            par.val = status
    except Exception:
        pass


def handle_get_docs(args: dict, server) -> dict:
    return _get_docs(
        query=args.get("query", ""),
        kind=args.get("kind", "auto"),
        section=args.get("section"),
        server=server,
    )


def _get_docs(query, kind, section, server):
    try:
        if not query:
            return error_result("Provide 'query' (an opType, page name, or free text).", code="invalid_argument")

        docssource, path_override = _read_docs_config(server)
        samples_folder = getattr(app, 'samplesFolder', None)
        # app.build is the build number ("2025.32820"); app.version is the
        # unrelated .toe file-format version ("099").
        build = getattr(app, 'build', '') or ''

        fetched = fetch_doc(
            query, kind,
            docssource=docssource,
            samples_folder=samples_folder,
            path_override=path_override,
            build=build,
        )
        _set_docs_status(server, fetched.get("status"))

        if "error" in fetched:
            return fetched

        # No exact resolution — hand back candidates for a follow-up call.
        if "html" not in fetched:
            return {
                "query": query,
                "source": fetched.get("source"),
                "status": fetched.get("status"),
                "candidates": fetched.get("candidates", []),
                "hint": "No exact match. Re-call get_docs with one of `candidates` as `query`.",
            }

        # Parse (cached per session) and render.
        cache_key = (fetched["source"], fetched["page"])
        page = _docs_page_cache.get(cache_key)
        if page is None:
            page = parse_page(fetched["html"], title=fetched.get("title"))
            _docs_page_cache[cache_key] = page

        avail = sections_available(page)
        if section:
            content = render_section(page, section)
            if content is None:
                return {
                    **error_result(f"Section {section!r} not found. Pick one from sections_available.",
                                   code="not_found", section=section),
                    "page": page["title"],
                    "source": fetched["source"],
                    "status": fetched["status"],
                    "sections_available": avail,
                }
        elif fetched["kind"] == "python":
            content = render_default(page)
        else:
            content = render_concept_default(page)

        content = _cap_content(content)

        resp = {
            "page": page["title"],
            "source": fetched["source"],
            "kind": fetched["kind"],
            "matched": fetched.get("matched"),
            "sections_available": avail,
            "content": content,
            "status": fetched["status"],
        }
        if fetched.get("note"):
            resp["note"] = fetched["note"]
        # Web search may have surfaced sibling pages worth knowing about.
        if fetched.get("candidates"):
            others = [c for c in fetched["candidates"] if c != fetched["page"]]
            if others:
                resp["other_matches"] = others
        return resp
    except Exception as e:
        return error_result(str(e), code="internal_error")


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

TOOL_REGISTRY.register(GET_DOCS, handle_get_docs)
