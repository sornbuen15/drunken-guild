"""Replay recorded Claude Code sessions through the hook floor and the route hook (DG-588).

Every fence's false denials are measured (REQ-038). This reads the session
transcripts Claude Code keeps on this machine, sends each recorded tool call
through ``drunken-hook``'s ``decide()`` and each typed prompt through the route
hook, and counts what they would answer today. Nothing is sent anywhere.

Whether a denial was false is a judgement made by reading the samples, which
``--samples`` writes to a local directory: they hold commands and prompts from
real sessions, so they never belong in the repository. The counts are safe to
publish; ``docs/fences.md`` records them with the judgement.

Usage: python scripts/measure_fence_denials.py [--root DIR] [--repo DIR] [--samples DIR]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterator

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from core import hook, hook_bypass, install  # noqa: E402
from core import permission_rules as pr  # noqa: E402

REASONS = {
    hook.DENIED_BY_FLOOR: "secret_floor",
    hook.DENIED_BY_RULE: "settings_deny",
    hook.UNREADABLE: "unreadable",
    hook_bypass.HOOK_FLOOR_BYPASS: "hook_bypass",
    hook.GUILD_FILE: "guild_file",
    hook.AGENT_MERGE: "agent_merge",
    hook.DESTRUCTIVE: "destroying_work",
    hook.STDIN_INTERPRETER: "stdin_interpreter",
}


def _open(path: Path) -> Any:
    """Open *path*, past the 260-character limit on Windows."""
    text = str(path)
    if os.name == "nt" and not text.startswith("\\\\?\\"):
        text = "\\\\?\\" + text
    return open(text, encoding="utf-8", errors="replace")


def records(root: Path) -> Iterator[tuple[bool, dict[str, Any]]]:
    """``(top_level, record)`` for every JSON line under *root*."""
    for path in sorted(root.rglob("*.jsonl")):
        top_level = "subagents" not in path.parts
        try:
            handle = _open(path)
        except OSError:
            continue
        with handle:
            for line in handle:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict):
                    yield top_level, record


def prompt_text(content: Any) -> str | None:
    """The text a person typed, or ``None`` for a tool result or harness text."""
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return None
        content = "\n".join(
            b.get("text", "")
            for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        )
    if not isinstance(content, str) or not content.strip():
        return None
    if content.startswith(("<", "Caveat")):
        return None
    return content


class Rules:
    """The deny rules of the project a call ran in, cached per directory."""

    def __init__(self, fallback: Path) -> None:
        self._fallback = pr.load_layered_rules(fallback)
        self._cache: dict[str, pr.Rules] = {}

    def __call__(self, cwd: str) -> pr.Rules:
        if cwd not in self._cache:
            try:
                found = (
                    pr.load_layered_rules(cwd) if cwd and os.path.isdir(cwd) else None
                )
            except Exception:  # a broken settings file is not this tool's to judge
                found = None
            self._cache[cwd] = found or self._fallback
        return self._cache[cwd]


def _call_text(tool_input: Any) -> str:
    if not isinstance(tool_input, dict):
        return json.dumps(tool_input)[:400]
    for key in ("command", "file_path", "path", "notebook_path"):
        if tool_input.get(key):
            return str(tool_input[key])
    return json.dumps(tool_input)[:400]


def measure(root: Path, repo: Path) -> tuple[dict[str, Any], dict[str, list[str]]]:
    rules = Rules(repo)
    skills = Path.home() / ".claude" / "skills"
    agents = Path.home() / ".claude" / "agents"
    counts: Counter[str] = Counter()
    denials: Counter[str] = Counter()
    samples: dict[str, list[str]] = defaultdict(list)
    for top_level, record in records(root):
        message = record.get("message") or {}
        cwd = str(record.get("cwd") or "")
        if record.get("type") == "assistant":
            for block in message.get("content") or []:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                counts["tool_calls"] += 1
                payload = {
                    "tool_name": block.get("name", ""),
                    "tool_input": block.get("input"),
                    "cwd": cwd,
                }
                decision = hook.decide(payload, rules(cwd))
                if decision.permission == "deny":
                    reason = REASONS.get(decision.reason, "other")
                    denials[reason] += 1
                    samples[reason].append(
                        f"{block.get('name')}: {_call_text(block.get('input'))}"
                    )
        elif record.get("type") == "user" and top_level and not record.get("isMeta"):
            text = prompt_text(message.get("content"))
            if text is None:
                continue
            counts["prompts"] += 1
            suggestion = install.route_text(text, skills, agents)
            if suggestion:
                counts["prompts_with_suggestion"] += 1
                samples["route"].append(f"{text[:400]!r} -> {suggestion}")
    report = {**counts, "denials": dict(sorted(denials.items()))}
    return report, samples


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--root", type=Path, default=Path.home() / ".claude" / "projects"
    )
    parser.add_argument("--repo", type=Path, default=REPO)
    parser.add_argument("--samples", type=Path, help="local directory for the samples")
    args = parser.parse_args(argv)
    report, samples = measure(args.root, args.repo)
    print(json.dumps(report, indent=2))
    if args.samples:
        args.samples.mkdir(parents=True, exist_ok=True)
        for name, lines in samples.items():
            with open(
                args.samples / f"{name}.txt", "w", encoding="utf-8", newline=""
            ) as fh:
                fh.writelines(line.replace("\n", "\\n") + "\n" for line in lines)
    return 0


if __name__ == "__main__":
    sys.exit(main())
