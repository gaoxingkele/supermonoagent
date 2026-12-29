"""Tests for persisting terminal working directories and tool commands."""
from __future__ import annotations

import json

from supermonoagent.session_memory import (
    InputCommandTracker,
    TerminalMemoryStore,
    classify_submitted_command,
    extract_cwd_from_output,
    sanitize_command,
)


def test_extract_cwd_from_powershell_and_osc7():
    assert extract_cwd_from_output(b"\x1b[32mPS D:\\aicoding\\supermonoagent> \x1b[0m") == r"D:\aicoding\supermonoagent"
    assert extract_cwd_from_output(b"\x1b]7;file://HOST/D:/aicoding/Shenbao\x07") == r"D:\aicoding\Shenbao"


def test_input_tracker_and_secret_redaction():
    tracker = InputCommandTracker()
    lines = tracker.feed(b"cd D:\\aicoding\\supermonoagent\rclaude --dangerously-skip-permm\x08issions\r")
    assert lines == [r"cd D:\aicoding\supermonoagent", "claude --dangerously-skip-permissions"]

    # Bracketed paste markers, SGR mouse events, and focus sequences must not leak into command text.
    pasted = tracker.feed(
        b"\x1b[<35;29;27M\x1bOI\x1b[200~\xe6\x89\xab\xe6\x8f\x8f\xe4\xb8\x93\xe5\x88\xa9\xe8\xaf\x84\xe4\xbc\xb0\x1b[201~\r"
    )
    assert pasted == ["扫描专利评估"]
    assert tracker.feed(b"\x1b[<35;29;27M\x1b[<35;26;25M\x1bOO\r") == []

    cwd, cmd = classify_submitted_command(r"C:\Users\apple", lines[0])
    assert cwd.lower().endswith(r"aicoding\supermonoagent") and cmd is None

    cwd2, cmd2 = classify_submitted_command(cwd, lines[1])
    assert cwd2 is None and cmd2 == "claude --dangerously-skip-permissions"

    assert "<REDACTED>" in sanitize_command("python app.py --token secret123 API_KEY=sk-abcdefghijklmnop")
    assert "secret123" not in sanitize_command("python app.py --token secret123")
    assert "sk-abcdefghijklmnop" not in sanitize_command("API_KEY=sk-abcdefghijklmnop")


def test_memory_store_writes_json_and_md_and_never_wipes_on_empty(tmp_path):
    store = TerminalMemoryStore(machine="Ewan", memory_dir=tmp_path)
    entries = [
        {
            "window_id": "df85f6",
            "window_title": "专利鲍鱼",
            "session_id": "1830f6ac",
            "shell": "powershell",
            "cwd": r"D:\aicoding\abalone",
            "tool": "agy",
            "command": "agy --dangerously-skip-permissions",
        }
    ]
    saved = store.save(entries)
    assert saved is not None and saved.name == "Ewan-terminals.json"
    data = json.loads(saved.read_text(encoding="utf-8"))
    assert data["machine"] == "Ewan"
    assert data["count"] == 1
    assert data["terminals"][0]["cwd"] == r"D:\aicoding\abalone"
    assert data["terminals"][0]["command"] == "agy --dangerously-skip-permissions"

    md = (tmp_path / "Ewan-terminals.md").read_text(encoding="utf-8")
    assert "专利鲍鱼" in md
    assert r'Set-Location -LiteralPath "D:\aicoding\abalone"' in md
    assert "agy --dangerously-skip-permissions" in md

    # OS shutdown closing all terminals must NOT wipe the remembered list.
    assert store.save([]) is None
    assert json.loads(saved.read_text(encoding="utf-8"))["count"] == 1
