"""The per-session context and per-prompt routing suggestion -- split out of ``core.install``.

``core.install`` still owns the CLI subcommands (``context``, ``route``) and the hooks that
run them; this module owns only the text and the matching, so neither needs to know about
installing skills to be read or tested.
"""

from __future__ import annotations

import json
import re
from importlib import resources as importlib_resources
from pathlib import Path
from typing import Any, Final, Optional

#: Where a source checkout keeps the skills when ``drunken_skills`` is not importable --
#: the same computation `core.install` makes from its own file location.
_SOURCE_TREE = Path(__file__).resolve().parent.parent.parent


#: DG-session-routing: a session calls no skill and no agent when nothing at
#: session start tells it to — a project's own ``AGENTS.md`` may be absent (a
#: fresh ``git worktree``), and there is no ``SessionStart`` hook anywhere.
#: ``drunken-install context`` is the fix that depends on neither: it is the
#: command a host's ``SessionStart`` hook runs, and it prints the routing
#: rule plus what this machine actually has installed, so an agent is told
#: once, every session, rather than relying on a file that may not exist or a
#: model that may not remember.
#:
#: It suggests and never orders: the project's AGENTS.md decides what is authorized, and an order
#: here turned a question into a build.
ROUTING_RULE: Final = (
    "Guild routing, a suggestion only: AGENTS.md and the Boss decide what is "
    "authorized. A question, review or plan is answered, not built. When the "
    "work fits, these help: a new project or a requirement that changed -> "
    "/prd, then /clarify, /ddd, /breakdown, in that order. An approved task "
    "ready to build -> /build, in the worker role. A change to review -> the "
    "reviewer role. Planning or breaking work into tickets -> the manager "
    "role. A Jira ticket, if the project uses Jira -> /jira-tickets. Git: "
    "branch, commit, PR, merge strategy -> /git-workflow. End of day or "
    "closing a session -> /audit. A bug or gap in the guild found in another "
    "project is reported to the Boss for a guild ticket, never fixed from that "
    "session. Open one with the Skill or Agent tool; skip "
    "them when the work is small or none fits. When the project already has "
    "an example of what is asked, follow it."
)

#: Hard cap on the text handed to a host every single session (REQ/DG-513
#: item 5): the first real measurement on a real machine came to 3,624
#: characters (~900 tokens) with per-item descriptions, and a second plugin's
#: worth of extras would roughly double that. The routing rule itself is
#: never cut; only the installed-names list is, with a marker saying so.
CONTEXT_CHAR_LIMIT: Final = 2500

_SENTENCE_END = re.compile(r"(?<=[.!?])\s")


def _frontmatter(text: str) -> dict[str, str]:
    """``{key: value}`` from a ``SKILL.md``/agent ``.md``'s YAML frontmatter.

    Deliberately not a YAML parser — PyYAML is not a declared runtime
    dependency of this package — just enough to read a flat ``key: value`` or
    a folded (``>``) block scalar, which is every form this repository's own
    files use.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    values: dict[str, str] = {}
    key: Optional[str] = None
    buf: list[str] = []

    def flush() -> None:
        if key is not None:
            values[key] = " ".join(part for part in buf if part).strip()

    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line[:1] not in ("", " ", "\t") and ":" in line:
            flush()
            name, _, rest = line.partition(":")
            key = name.strip()
            rest = rest.strip()
            buf = [rest] if rest not in ("", ">", "|", ">-", "|-") else []
        elif key is not None:
            buf.append(line.strip())
    flush()
    return values


def _truncate_sentence(description: str, limit: int = 160) -> str:
    """The first sentence of *description*, hard-capped at *limit* characters.

    The marker is the ASCII ``...``, not U+2026 — the single-character
    ellipsis is dropped by :func:`_scrub`'s ASCII encode, which made a
    truncated description read as merely cut off with no sign it had been
    (DG-513 item 4: the review that found it, by inspection, not a test).
    """
    description = description.strip()
    if not description:
        return ""
    match = _SENTENCE_END.search(description)
    first = description[: match.start() + 1] if match else description
    if len(first) > limit:
        first = first[: limit - 3].rstrip() + "..."
    return first


def _scrub(text: str) -> str:
    """Force ASCII.

    Round 2 of DG-513's review: this used to also strip anything that
    looked like a per-machine home path, but `render_context` has not
    passed a description through here since item 5 switched to
    names-only — nothing it is ever called on can contain one, so that
    half of the function (and its two tests) was asserting against dead
    code. Names alone could in principle be unusual, which is the only
    reason this still exists at all.
    """
    return text.encode("ascii", "ignore").decode("ascii")


def _skill_entries(skills_target: Path) -> list[tuple[str, str]]:
    """{name: first sentence of its description} for every skill actually installed."""
    out: list[tuple[str, str]] = []
    if not skills_target.is_dir():
        return out
    for entry in sorted(skills_target.iterdir()):
        skill_md = entry / "SKILL.md"
        if not entry.is_dir() or not skill_md.is_file():
            continue
        try:
            text = skill_md.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        description = _frontmatter(text).get("description", "")
        if description:
            out.append((entry.name, _truncate_sentence(description)))
    return out


def _agent_entries(agents_target: Path) -> list[tuple[str, str]]:
    """{name: first sentence of its description} for every agent actually installed."""
    out: list[tuple[str, str]] = []
    if not agents_target.is_dir():
        return out
    for md in sorted(agents_target.glob("*.md")):
        if md.name == "INDEX.md" or not md.is_file():
            continue
        try:
            text = md.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        description = _frontmatter(text).get("description", "")
        if description:
            out.append((md.stem, _truncate_sentence(description)))
    return out


def _routing_names(skills_target: Path, agents_target: Path) -> list[str]:
    """Every installed skill and agent name, deduplicated, sorted.

    Names only, deliberately (DG-513 item 5): a role such as ``worker``
    installs as both a skill folder (``roles/worker``) and an agent adapter,
    and the fixed routing rule above already names every flow skill and role
    with its own short clause — repeating each one's full description here
    is what made the real measurement 3,624 characters for a single
    machine's worth of skills, before a second plugin's extras even enter.
    """
    try:
        skills = [name for name, _ in _skill_entries(Path(skills_target))]
    except OSError:
        skills = []
    try:
        agents = [name for name, _ in _agent_entries(Path(agents_target))]
    except OSError:
        agents = []
    seen: list[str] = []
    for name in (*skills, *agents):
        if name not in seen:
            seen.append(name)
    return sorted(seen)


def render_context(skills_target: Path, agents_target: Path) -> str:
    """The routing rule, which is never cut, plus a capped list of what is installed.

    Never raises. The names list is truncated before :data:`CONTEXT_CHAR_LIMIT`
    is reached, with a marker saying how many more there are — the routing
    rule itself is built first and is always short enough on its own that
    truncating it is never in question.
    """
    try:
        names = _routing_names(Path(skills_target), Path(agents_target))
    except OSError:
        names = []
    text = ROUTING_RULE
    if names:
        prefix = " Installed: "
        # Reserved unconditionally, not only once a marker turns out to be
        # needed: computing "would this list plus a marker still fit?" after
        # already committing to a longer list is how a cap gets missed by a
        # few characters on the one run that is exactly on the edge.
        marker_reserve = len(" (+9999 more, see drunken-install status)")
        budget = (
            CONTEXT_CHAR_LIMIT - len(text) - len(prefix) - len(".") - marker_reserve
        )
        kept: list[str] = []
        used = 0
        for name in names:
            piece = name if not kept else f", {name}"
            if used + len(piece) > budget:
                break
            kept.append(name)
            used += len(piece)
        remaining = len(names) - len(kept)
        marker = (
            f" (+{remaining} more, see drunken-install status)" if remaining else ""
        )
        text = text + prefix + ", ".join(kept) + marker + "."
    return _scrub(text)


def context_json(skills_target: Path, agents_target: Path) -> str:
    """One JSON object on a line, for a ``SessionStart`` hook's stdout.

    Must never raise and must never be slow: on any error this prints the
    minimal routing rule rather than propagate, because a hook that fails
    noisily at every session start is worse than one that says less.
    """
    try:
        text = render_context(skills_target, agents_target)
    except Exception:  # noqa: BLE001 - a hook's stdout must never be a traceback
        text = ROUTING_RULE
    payload = {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": text,
        }
    }
    try:
        return json.dumps(payload, ensure_ascii=True)
    except (TypeError, ValueError):
        return json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "SessionStart",
                    "additionalContext": ROUTING_RULE,
                }
            },
            ensure_ascii=True,
        )


#: DG-515: a ``SessionStart`` hook speaks once, at the top of a session. A later prompt on an
#: existing project — "add a test", "fix this bug", a Thai "make the login page" — gets no routing
#: nudge at all: the FINDING measured 0 Skill calls in 24 runs under the guild block, the
#: ``SessionStart`` hook, installed extras and a wider routing table alone. ``drunken-install
#: route`` is the ``UserPromptSubmit`` hook that reads a prompt and says which skill or agent to
#: call before the model starts the work itself.
#:
#: Hard cap, matching ACCEPTANCE: a short nudge, not a second routing rule's worth of text.
ROUTE_PROMPT_CHAR_LIMIT: Final = 600

#: DG-521 SCOPE item 2: a role name (installed as both a skill and an agent) is called through
#: the Agent tool with its subagent_type; everything else is called through the Skill tool --
#: see :func:`_render_route_text`, which fills in the clause(s) between these two.
_ROUTE_PREFIX: Final = (
    "Guild routing suggestion for this prompt: if it asks for this work, use "
)
#: DG-566: the hook only suggests. It used to end ". Do this first, then follow what it says.",
#: an order that turned a question into a build -- measured right in 16 of 28 prompts.
_ROUTE_SUFFIX: Final = (
    ". Skip it when the prompt does not ask for this work; AGENTS.md and the Boss "
    "decide what is authorized."
)


def _route_table_path() -> Path:
    """Where the keyword table lives: the installed package's own copy, else the source tree's.

    One data file, Thai and English, per SCOPE — never duplicated into the router logic itself,
    so adding a keyword or a language never touches this module.
    """
    packaged = importlib_resources.files("core").joinpath("data/route_keywords.json")
    if Path(str(packaged)).is_file():
        return Path(str(packaged))
    return _SOURCE_TREE / "src" / "core" / "data" / "route_keywords.json"


def _load_route_table() -> list[dict[str, Any]]:
    """The keyword table as ``[{"category", "keywords", "names"}, ...]``.

    Never raises: a missing or malformed table is read as "no rows", the same "say less, not
    wrong" reasoning :func:`context_json` already applies to the SessionStart hook.
    """
    try:
        text = _route_table_path().read_text(encoding="utf-8-sig")
        data = json.loads(text)
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict)]


def _load_no_action() -> Optional[dict[str, Any]]:
    """``data/route_no_action.json`` (DG-566), or ``None`` when it cannot be read.

    Never raises. ``None`` makes :func:`_reads_as_no_action` answer yes for every prompt, so a
    broken install says less (no build/worker suggestion), never something wrong.
    """
    packaged = importlib_resources.files("core").joinpath("data/route_no_action.json")
    path = Path(str(packaged))
    if not path.is_file():
        path = _SOURCE_TREE / "src" / "core" / "data" / "route_no_action.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _strings(data: dict[str, Any], key: str) -> list[str]:
    raw = data.get(key)
    if not isinstance(raw, list):
        return []
    return [_normalize_for_match(s) for s in raw if isinstance(s, str) and s]


#: Thai vowel signs and tone marks (U+0E31, U+0E34-U+0E3A, U+0E47-U+0E4E). A marker word
#: followed by one is the start of a longer word, not the marker itself: the question particle
#: "mai" (U+0E44 U+0E2B U+0E21) plus a tone mark spells "burnt", as in "the server crashed".
_THAI_COMBINING: Final = "\u0e31\u0e34-\u0e3a\u0e47-\u0e4e"


def _thai_marker_hit(prompt: str, data: dict[str, Any]) -> bool:
    """A Thai question/analysis word in *prompt*, matched as spelled (tone marks kept, unlike
    :func:`_normalize_for_match`), after removing the ``thai_not`` phrases."""
    text = prompt.lower()
    for phrase in data.get("thai_not") or []:
        if isinstance(phrase, str) and phrase:
            text = text.replace(phrase, " ")
    for word in data.get("thai") or []:
        if isinstance(word, str) and word:
            if re.search(re.escape(word) + f"(?![{_THAI_COMBINING}])", text):
                return True
    return False


def _reads_as_no_action(prompt: str, data: Optional[dict[str, Any]]) -> bool:
    """Does *prompt* read as a question, an explanation, an analysis, a review or a plan?

    Such a prompt does not authorize a change (AGENTS.md "Intent and authority"), so it must not
    be routed to the build/worker path. Any ``?``, a Thai question or analysis word anywhere, an
    English phrase anywhere, or an English question/review word opening any sentence.
    """
    if data is None:
        return True
    text = _normalize_for_match(prompt)
    if "?" in text or "？" in text:
        return True
    if _thai_marker_hit(prompt, data):
        return True
    if any(_keyword_hits(phrase, text) for phrase in _strings(data, "phrases")):
        return True
    leading = _strings(data, "leading")
    for sentence in re.split(r"[.!;:\n]+", text):
        words = sentence.strip()
        if words.startswith("please "):
            words = words[len("please ") :].lstrip()
        for lead in leading:
            if words == lead or re.match(re.escape(lead) + r"(?![a-z0-9'])", words):
                return True
    return False


def _no_action_drops(data: Optional[dict[str, Any]]) -> set[str]:
    """The names a no-action prompt never gets -- the file's ``drop`` list, or build and worker
    when the file is unreadable."""
    if data is None:
        return {"build", "worker"}
    raw = data.get("drop")
    if not isinstance(raw, list):
        return {"build", "worker"}
    return {s for s in raw if isinstance(s, str)} | {"build", "worker"}


#: A Latin keyword this short is a real word on its own ("ui", "ux", "api", "pr") and a
#: substring of something unrelated often enough to misfire as a bare `in` check — "build"
#: contains "ui", "required" contains "ui", "rapid" contains "api", "print"/"approve" contain
#: "pr" (DG-515 follow-up, found by the lead running the built exe against real prompts). Above
#: this length a Latin keyword is treated as a phrase and a plain substring check is kept.
_WORD_BOUNDARY_MAX_LEN: Final = 3

#: Thai combining tone marks (U+0E48 to U+0E4B) — stripped from both the keyword table
#: and the prompt before comparing, so a word typed with a tone mark and the same word stored
#: without one compare equal (DG-515 follow-up item 3) instead of silently missing each other.
_THAI_TONE_MARKS: Final = str.maketrans("", "", "\u0e48\u0e49\u0e4a\u0e4b")

_WORD_BOUNDARY_CHARS = "a-z0-9"


def _normalize_for_match(text: str) -> str:
    """Lowercase (so ASCII matching is case-insensitive) with Thai tone marks stripped (so a
    tone-mark spelling variant compares equal) — applied to the prompt once, and to each
    keyword before comparing against it."""
    return text.lower().translate(_THAI_TONE_MARKS)


def _keyword_hits(keyword: str, normalized_prompt: str) -> bool:
    """Does *keyword* appear in *normalized_prompt* (already run through
    :func:`_normalize_for_match`)? A short, bare Latin keyword matches only on a word boundary;
    everything else — a longer Latin phrase, any Thai keyword — stays a plain substring check,
    since Thai has no word-boundary convention to anchor on."""
    normalized_keyword = _normalize_for_match(keyword)
    compact = normalized_keyword.replace(" ", "")
    if (
        compact.isascii()
        and compact.isalnum()
        and len(compact) <= _WORD_BOUNDARY_MAX_LEN
    ):
        pattern = (
            f"(?<![{_WORD_BOUNDARY_CHARS}])"
            + re.escape(normalized_keyword)
            + f"(?![{_WORD_BOUNDARY_CHARS}])"
        )
        return re.search(pattern, normalized_prompt) is not None
    return normalized_keyword in normalized_prompt


#: DG-521 SCOPE item 1: at most two categories and at most five names, so a prompt that happens
#: to brush past several SDLC-step keywords at once (a pasted log, a long chat paragraph) stops
#: nominating a double-digit list of skills -- the FINDING's own measurement was 10.
_MAX_CATEGORIES: Final = 2
_MAX_NAMES: Final = 5

#: DG-521 SCOPE item 1: only the first this many characters of the *cleaned* prompt (after
#: :func:`_strip_noise` has removed fenced code, quoted lines, pasted-content blocks and
#: log-looking lines) are ever considered for matching -- a pasted log or a long paste runs far
#: past this, and nothing beyond it can nominate anything. DG-521 review round 2 (HIGH): this
#: used to be applied to the *raw* prompt before stripping, so a pasted log followed by a real
#: request past character 400 never reached the real text at all -- strip first, then window.
_ROUTE_PROMPT_PREFIX_LEN: Final = 400

#: DG-515 review round 2: an unbounded ``sys.stdin.read()`` loads however much a hook's caller
#: cares to send before ``json.loads`` ever runs — a 50MB stream makes a plain ``.read()`` read
#: all of it. 64KiB comfortably covers a real ``UserPromptSubmit`` payload (Claude Code's own
#: prompts are nowhere near this) while bounding the worst case to a fixed, fast read. DG-521
#: review round 2: also the cap on how much of a *raw* prompt :func:`route_text` will ever run
#: :func:`_strip_noise` over, before windowing down to :data:`_ROUTE_PROMPT_PREFIX_LEN` -- the
#: reviewer measured stripping a full 64KiB at 0.8ms, comfortably fast enough to do on every call
#: rather than only on an already-truncated 400-character slice. Also the cap
#: :func:`core.install._prompt_from_stdin` reads stdin to, for the same reason.
_ROUTE_STDIN_CAP: Final = 65536

_FENCE_LINE_RE = re.compile(r"^\s*(```|~~~)")
_QUOTE_LINE_RE = re.compile(r"^\s*>")
#: DG-600: the harness writes ``<pasted_content id="68d5">``; an opening tag with attributes
#: is still an opening tag, or the pasted text inside it is read as the request.
_PASTED_TAG_OPEN_RE = re.compile(r"^\s*<([a-zA-Z][\w-]*)(?:\s+[^<>]*)?>\s*$")
_PASTED_TAG_CLOSE_RE = re.compile(r"^\s*</([a-zA-Z][\w-]*)>\s*$")

#: DG-521 SCOPE item 1/3: a line that looks like one row of a ``drunken-doctor`` style report --
#: ``core.doctor.render`` prints ``"OK  ", "WARN", "FAIL", "SKIP"`` at the start of a check line
#: and ``"    -> remediation"`` underneath it; the keyword table's own "test", "security",
#: "agent" words show up constantly in such a report's check names and details, which is exactly
#: how a pasted log made the FINDING's hook nominate 10 skills in one run.
_LOG_STATUS_LINE_RE = re.compile(
    r"^\s*\[?(OK|WARN|WARNING|FAIL|FAILED|SKIP|SKIPPED|PASS|ERROR)\]?\b", re.IGNORECASE
)
_LOG_REMEDIATION_LINE_RE = re.compile(r"^\s*->\s")
#: The doctor report's own trailing summary line, e.g. "26 ok, 6 warning, 2 failed, 0 skipped".
_LOG_SUMMARY_LINE_RE = re.compile(
    r"\d+\s*ok,\s*\d+\s*warn(?:ing)?s?,\s*\d+\s*fail(?:ed)?s?,\s*\d+\s*skip(?:ped)?s?",
    re.IGNORECASE,
)
#: Three or more columns separated by two or more spaces -- a pasted report's tabular shape. A
#: real sentence, Thai or English, is not written with runs of multiple spaces between words.
_LOG_TABULAR_LINE_RE = re.compile(r"\S+\s{2,}\S+\s{2,}\S+")


def _is_log_looking_line(line: str) -> bool:
    return bool(
        _LOG_STATUS_LINE_RE.match(line)
        or _LOG_REMEDIATION_LINE_RE.match(line)
        or _LOG_SUMMARY_LINE_RE.search(line)
        or _LOG_TABULAR_LINE_RE.search(line)
    )


#: DG-600: the opening the harness writes when it resumes a session after compaction. The
#: summary that follows restates the whole earlier session, so every step keyword appears in
#: it; 24 of 437 recorded suggestions were made on one (docs/fences.md).
_COMPACTION_SUMMARY_OPENING = "This session is being continued from a previous conversation that ran out of context."


def _is_compaction_summary(prompt: str) -> bool:
    return prompt.lstrip().startswith(_COMPACTION_SUMMARY_OPENING)


def _strip_noise(text: str) -> str:
    """*text* with fenced code, quoted lines (``>``), ``<pasted_content>``-style blocks and
    log-looking lines removed (DG-521 SCOPE item 1) -- what is left is what the keyword table is
    actually matched against. An unterminated fence or tag (the 400-character prefix cut one
    open) stays suppressed through to the end, the conservative direction: better to miss a
    nudge than to route on a stray fragment of a paste.
    """
    kept: list[str] = []
    in_fence = False
    open_tag: Optional[str] = None
    for line in text.splitlines():
        if _FENCE_LINE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if open_tag is not None:
            close = _PASTED_TAG_CLOSE_RE.match(line)
            if close and close.group(1).lower() == open_tag.lower():
                open_tag = None
            continue
        open_match = _PASTED_TAG_OPEN_RE.match(line)
        if open_match and "content" in open_match.group(1).lower():
            open_tag = open_match.group(1)
            continue
        if _QUOTE_LINE_RE.match(line):
            continue
        if _is_log_looking_line(line):
            continue
        kept.append(line)
    return "\n".join(kept)


#: DG-521 review round 2 (LOW but cheap): a candidate Jira-looking key -- at least two letters,
#: a hyphen, then digits, as a word. Checked against the ORIGINAL-case text, not the lowercased
#: one :func:`_normalize_for_match` produces, because case is exactly the signal that tells
#: "ALPHA-12"/"DG-519" apart from a lowercase technical token that merely has the same shape.
_TICKET_KEY_CANDIDATE_RE = re.compile(r"\b([A-Za-z]{2,})-([0-9]+)\b")

#: Lowercase prefix/digit tokens that look exactly like a ticket key but are not one -- found by
#: the reviewer running "fix utf-8 encoding" and "sha-256 hash" through the unmodified regex.
#: Checked case-insensitively; an uppercase prefix (a real project key) never reaches this list
#: at all (see :func:`_contains_ticket_key`).
_TICKET_KEY_STOPLIST: Final = frozenset(
    {
        "utf-8",
        "utf-16",
        "x-86",
        "sha-1",
        "sha-256",
        "iso-8859",
        "win-32",
        "py-3",
    }
)


def _contains_ticket_key(original_text: str) -> bool:
    """Does *original_text* contain something that looks like a real ticket key?

    An uppercase prefix (``ALPHA-12``, ``DG-519`` -- the shape every registered project in this
    guild actually uses) is accepted outright. A lowercase or mixed-case prefix is accepted only
    if it is at least two letters, the digit part is at least one digit (both already guaranteed
    by :data:`_TICKET_KEY_CANDIDATE_RE`), and the whole token is not on the small stoplist of
    lowercase technical tokens that merely have the same shape (``utf-8``, ``sha-256``, ...).
    """
    for match in _TICKET_KEY_CANDIDATE_RE.finditer(original_text):
        prefix, digits = match.group(1), match.group(2)
        if prefix.isupper():
            return True
        token = f"{prefix}-{digits}".lower()
        if token not in _TICKET_KEY_STOPLIST:
            return True
    return False


def _group_matches(group: Any, normalized_prompt: str, original_prompt: str) -> bool:
    """Does *group* match? ``{"type": "ticket_key"}`` runs :func:`_contains_ticket_key` against
    *original_prompt* (case matters there); ``{"type": "regex", ...}`` runs each value as a
    regex search against *normalized_prompt*; anything else (including a missing or
    unrecognised ``type``) falls back to the same substring/word-boundary semantics as a plain
    keyword (:func:`_keyword_hits`) -- DG-521's ``combos`` need a group that can be a ticket-key
    check or a regex alongside one that is a plain keyword list.
    """
    if not isinstance(group, dict):
        return False
    group_type = group.get("type")
    if group_type == "ticket_key":
        return _contains_ticket_key(original_prompt)
    values = group.get("values")
    if not isinstance(values, list):
        return False
    if group_type == "regex":
        for pattern in values:
            if not isinstance(pattern, str):
                continue
            try:
                if re.search(pattern, normalized_prompt):
                    return True
            except re.error:
                continue
        return False
    return any(
        isinstance(v, str) and _keyword_hits(v, normalized_prompt) for v in values
    )


def _combo_satisfied(combo: Any, normalized_prompt: str, original_prompt: str) -> bool:
    """A combo matches only when *every* one of its groups matches -- DG-521 lead follow-up
    SCOPE item 1: a ticket-key-shaped token alone, or a bare "ticket" word alone, must never be
    enough on its own (that is exactly the "what is a ticket" / "I bought a ... ticket" negative
    cases); only the key or the word *together with* an action word nominates anything."""
    if not isinstance(combo, dict):
        return False
    groups = combo.get("all")
    if not isinstance(groups, list) or not groups:
        return False
    return all(
        _group_matches(group, normalized_prompt, original_prompt) for group in groups
    )


def _category_matches(
    prompt: str, table: list[dict[str, Any]]
) -> list[tuple[int, int, str, list[str]]]:
    """``(hit_count, priority, category, names)`` for every category with at least one keyword
    hit or satisfied ``combos`` entry in *prompt*, sorted by the highest hit count first, ties
    broken by the table's own ``priority`` field (lower wins) -- DG-521 SCOPE item 1. A row with
    no ``priority`` of its own falls back to its position in the table, so an older, hand-edited
    copy of the data file still sorts deterministically rather than raising or being skipped.
    """
    normalized_prompt = _normalize_for_match(prompt)
    out: list[tuple[int, int, str, list[str]]] = []
    for index, row in enumerate(table):
        keywords = row.get("keywords")
        row_names = row.get("names")
        if not isinstance(keywords, list) or not isinstance(row_names, list):
            continue
        hit_count = sum(
            1
            for k in keywords
            if isinstance(k, str) and _keyword_hits(k, normalized_prompt)
        )
        combos = row.get("combos")
        if isinstance(combos, list):
            hit_count += sum(
                1
                for combo in combos
                if _combo_satisfied(combo, normalized_prompt, prompt)
            )
        if hit_count == 0:
            continue
        category_raw = row.get("category")
        category = category_raw if isinstance(category_raw, str) else f"row{index}"
        priority_raw = row.get("priority")
        priority = priority_raw if isinstance(priority_raw, int) else index
        names = [n for n in row_names if isinstance(n, str)]
        out.append((hit_count, priority, category, names))
    out.sort(key=lambda m: (-m[0], m[1]))
    return out


def _matched_names(prompt: str, table: list[dict[str, Any]]) -> list[str]:
    """Every candidate skill/agent name from at most the two highest-scoring categories
    (:func:`_category_matches`), deduplicated in that order, capped at :data:`_MAX_NAMES` names
    in total -- before the installed-only filter is applied (DG-521 SCOPE item 1)."""
    names: list[str] = []
    for _hit_count, _priority, _category, row_names in _category_matches(prompt, table)[
        :_MAX_CATEGORIES
    ]:
        for name in row_names:
            if name not in names:
                names.append(name)
            if len(names) >= _MAX_NAMES:
                return names
    return names


def _is_installed_as_skill(name: str, skills_target: Path) -> bool:
    try:
        return (Path(skills_target) / name / "SKILL.md").is_file()
    except OSError:
        return False


def _is_installed_as_agent(name: str, agents_target: Path) -> bool:
    try:
        return (Path(agents_target) / f"{name}.md").is_file()
    except OSError:
        return False


def _is_installed(name: str, skills_target: Path, agents_target: Path) -> bool:
    """Is *name* an installed skill or agent — checked directly, not by enumerating every
    other installed name (DG-515 review round 2: ``route_text`` used to call
    :func:`_routing_names` — a full directory walk and frontmatter parse of *everything*
    installed — on every single prompt, 400 decoy skills alone measured over 1.6s per call).
    A plain file-existence check on just the handful of candidates the keyword table matched
    keeps the same "never names an uninstalled skill" guarantee for a fraction of the cost.
    """
    return _is_installed_as_skill(name, skills_target) or _is_installed_as_agent(
        name, agents_target
    )


def _render_route_text(
    names: list[str], skills_target: Path, agents_target: Path
) -> str:
    """The nudge sentence for exactly *names*, in order, naming a role (installed as an agent —
    DG-521 SCOPE item 2: ``worker``, ``reviewer``, ``manager`` exist as both a skill and an
    agent) through the Agent tool with its ``subagent_type``, and everything else through the
    Skill tool. Kind is looked up from what is actually installed, never guessed from the name.
    """
    agent_names = [n for n in names if _is_installed_as_agent(n, agents_target)]
    skill_names = [n for n in names if n not in agent_names]
    clauses = []
    if skill_names:
        clauses.append("the Skill tool for: " + ", ".join(skill_names))
    if agent_names:
        clauses.append(
            "the Agent tool with subagent_type for: " + ", ".join(agent_names)
        )
    return _ROUTE_PREFIX + "; ".join(clauses) + _ROUTE_SUFFIX


def route_text(prompt: str, skills_target: Path, agents_target: Path) -> str:
    """The short routing nudge for *prompt*, or ``""`` for no match.

    Only ever names a skill or agent actually installed under *skills_target*/*agents_target*
    (ACCEPTANCE: "names of uninstalled skills are never emitted") and is hard-capped at
    :data:`ROUTE_PROMPT_CHAR_LIMIT` characters by trimming names, never by cutting mid-sentence.

    Fenced code, quoted lines, pasted-content blocks and log-looking lines are stripped out of
    *up to* :data:`_ROUTE_STDIN_CAP` characters of the raw prompt **first**; only the first
    :data:`_ROUTE_PROMPT_PREFIX_LEN` characters of what is left after that are ever considered
    for matching (DG-521 review round 2, HIGH: stripping used to run on an already-truncated
    400-character slice of the *raw* prompt, so a pasted log followed by a real request past
    character 400 never reached the real text — a 2.8KB log plus a trailing request nominated
    nothing). This means a real request buried past 400 characters of *real* (non-noise) text is
    still not detected — only noise ahead of it is ever skipped for free; that is intended, not a
    bug the cap is meant to catch.
    """
    if not isinstance(prompt, str) or not prompt:
        return ""
    if _is_compaction_summary(prompt):
        return ""
    cleaned = _strip_noise(prompt[:_ROUTE_STDIN_CAP])[:_ROUTE_PROMPT_PREFIX_LEN]
    if not cleaned.strip():
        return ""
    candidates = _matched_names(cleaned, _load_route_table())
    no_action = _load_no_action()
    if candidates and _reads_as_no_action(cleaned, no_action):
        dropped = _no_action_drops(no_action)
        candidates = [n for n in candidates if n not in dropped]
    if not candidates:
        return ""
    skills_target = Path(skills_target)
    agents_target = Path(agents_target)
    names = [n for n in candidates if _is_installed(n, skills_target, agents_target)]
    if not names:
        return ""
    while names:
        text = _render_route_text(names, skills_target, agents_target)
        if len(text) <= ROUTE_PROMPT_CHAR_LIMIT:
            return text
        names.pop()
    return ""


def route_json(prompt: str, skills_target: Path, agents_target: Path) -> str:
    """One JSON object (the ``UserPromptSubmit`` hook shape), or ``""`` to print nothing.

    Never raises: a hook's stdout must never be a traceback, the same rule :func:`context_json`
    follows for ``SessionStart``.
    """
    try:
        text = route_text(prompt, skills_target, agents_target)
    except Exception:  # noqa: BLE001 - a hook's stdout must never be a traceback
        return ""
    if not text:
        return ""
    try:
        return json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "UserPromptSubmit",
                    "additionalContext": text,
                }
            },
            ensure_ascii=True,
        )
    except (TypeError, ValueError):
        return ""
