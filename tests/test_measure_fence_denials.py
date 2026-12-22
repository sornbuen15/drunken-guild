# mypy: ignore-errors
"""DG-588: the false-denial measurement counts what the floor would deny today."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "measure_fence_denials.py"
_spec = importlib.util.spec_from_file_location("measure_fence_denials", SCRIPT)
assert _spec and _spec.loader
measure = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(measure)


def _tool(command: str) -> dict:
    return {
        "type": "assistant",
        "cwd": "",
        "message": {
            "content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": command}}
            ]
        },
    }


def _prompt(text: str) -> dict:
    return {"type": "user", "message": {"content": text}}


def test_counts_denials_by_fence_and_prompts(tmp_path: Path) -> None:
    session = tmp_path / "alpha" / "one.jsonl"
    session.parent.mkdir()
    lines = [
        _tool("git status"),
        _tool("gh pr merge 3"),
        _tool("python - <<'EOF'\nprint(1)\nEOF"),
        _tool("op read op://alpha/beta"),
        _prompt("hello"),
        _prompt("<command-name>/compact</command-name>"),
        {"type": "user", "message": {"content": [{"type": "tool_result"}]}},
        "not json",
    ]
    session.write_text(
        "\n".join(x if isinstance(x, str) else json.dumps(x) for x in lines),
        encoding="utf-8",
    )
    sub = tmp_path / "alpha" / "subagents" / "two.jsonl"
    sub.parent.mkdir()
    sub.write_text(json.dumps(_prompt("not a typed prompt")), encoding="utf-8")

    report, samples = measure.measure(tmp_path, Path(__file__).resolve().parent.parent)

    assert report["tool_calls"] == 4
    assert report["prompts"] == 1
    assert report["denials"] == {
        "agent_merge": 1,
        "secret_floor": 1,
        "stdin_interpreter": 1,
    }
    assert samples["agent_merge"] == ["Bash: gh pr merge 3"]
