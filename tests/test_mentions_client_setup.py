# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A person's own agent set up for them: only the session's entry changes."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

try:  # Python 3.11 and later
    import tomllib
except ModuleNotFoundError:  # Python 3.10: pytest's own reader
    import tomli as tomllib

from agent_teams.mentions import client_setup as setup
from agent_teams.mentions.invites import SERVER_NAME, client_configs

CODE = "dlai_x7Q2"
OTHER = "dlai_p9Zk"


def test_the_blocks_are_the_ones_an_invite_prints() -> None:
    printed = client_configs(CODE, "codex")["Codex (config.toml)"]
    assert setup.codex_block(CODE) == printed.split("\n", 1)[1]
    assert setup.vscode_entry(CODE, "/opt/agent") == {
        "type": "stdio",
        "command": "/opt/agent",
        "args": ["sessions", "attach", CODE],
    }


def test_claude_code_is_set_with_its_own_commands_and_no_shell() -> None:
    remove, add = setup.claude_code_commands(CODE, "/opt/my agent")
    assert remove == ["claude", "mcp", "remove", "--scope", "user", SERVER_NAME]
    assert add[:6] == ["claude", "mcp", "add-json", "--scope", "user", SERVER_NAME]
    assert json.loads(add[6]) == setup.vscode_entry(CODE, "/opt/my agent")


def test_codex_gets_the_table_added_to_no_file_and_to_a_file() -> None:
    merged, what = setup.merged_codex("", CODE)
    assert what == setup.ADDED
    assert merged == setup.codex_block(CODE) + "\n"
    held = 'model = "gpt-5"  # mine\n\n[mcp_servers.other]\ncommand = "x"\n'
    merged, what = setup.merged_codex(held, CODE)
    assert what == setup.ADDED
    assert merged.startswith(held.rstrip("\n") + "\n\n[mcp_servers.datalayer_session]")
    parsed = tomllib.loads(merged)
    assert parsed["model"] == "gpt-5"
    assert parsed["mcp_servers"]["other"] == {"command": "x"}
    assert parsed["mcp_servers"]["datalayer_session"]["args"] == [
        "sessions",
        "attach",
        CODE,
    ]


def test_codex_replaces_an_earlier_sessions_table_and_keeps_every_other_line() -> None:
    held = (
        "# my config\n"
        'model = "gpt-5"\n'
        "\n"
        f"{setup.codex_block(OTHER)}\n"
        "\n"
        "[mcp_servers.datalayer_session.env]\n"
        'A = "1"\n'
        "\n"
        "[mcp_servers.other]  # kept\n"
        'command = "x"\n'
    )
    merged, what = setup.merged_codex(held, CODE)
    assert what == setup.REPLACED
    assert merged == (
        "# my config\n"
        'model = "gpt-5"\n'
        "\n"
        f"{setup.codex_block(CODE)}\n"
        "\n"
        "[mcp_servers.other]  # kept\n"
        'command = "x"\n'
    )
    again, what = setup.merged_codex(merged, CODE)
    assert (again, what) == (merged, setup.UNCHANGED)


def test_codex_replaces_a_table_that_ends_the_file() -> None:
    held = f'model = "gpt-5"\n\n{setup.codex_block(OTHER)}\n'
    merged, what = setup.merged_codex(held, CODE)
    assert what == setup.REPLACED
    assert merged == f'model = "gpt-5"\n\n{setup.codex_block(CODE)}\n'


def test_codex_refuses_what_it_cannot_merge_safely() -> None:
    with pytest.raises(setup.SetupRefused, match="not valid TOML"):
        setup.merged_codex("model = \n", CODE)
    inline = 'mcp_servers = { datalayer_session = { command = "agent" } }\n'
    with pytest.raises(setup.SetupRefused, match="replace it yourself"):
        setup.merged_codex(inline, CODE)


def test_vscode_gets_the_entry_added_replaced_or_left() -> None:
    merged, what = setup.merged_vscode("", CODE)
    assert what == setup.ADDED
    assert json.loads(merged) == {"servers": {SERVER_NAME: setup.vscode_entry(CODE)}}
    held = json.dumps(
        {
            "inputs": [{"id": "key"}],
            "servers": {
                "github": {"type": "http", "url": "https://example.test/mcp"},
                SERVER_NAME: setup.vscode_entry(OTHER),
            },
        }
    )
    merged, what = setup.merged_vscode(held, CODE)
    assert what == setup.REPLACED
    parsed = json.loads(merged)
    assert parsed["inputs"] == [{"id": "key"}]
    assert parsed["servers"]["github"] == {
        "type": "http",
        "url": "https://example.test/mcp",
    }
    assert parsed["servers"][SERVER_NAME] == setup.vscode_entry(CODE)
    assert list(parsed["servers"]) == ["github", SERVER_NAME]
    assert setup.merged_vscode(merged, CODE) == (merged, setup.UNCHANGED)


def test_vscode_refuses_comments_and_other_shapes() -> None:
    with pytest.raises(setup.SetupRefused, match="comments"):
        setup.merged_vscode('{\n  // mine\n  "servers": {}\n}', CODE)
    with pytest.raises(setup.SetupRefused, match="servers"):
        setup.merged_vscode('{"servers": []}', CODE)
    with pytest.raises(setup.SetupRefused, match="servers"):
        setup.merged_vscode("[]", CODE)


def test_planned_reads_the_file_and_writes_nothing(tmp_path: Path) -> None:
    home, cwd = tmp_path / "home", tmp_path / "work"
    plan = setup.planned("codex", CODE, cwd=cwd, home=home)
    assert plan.path == home / ".codex" / "config.toml"
    assert plan.what == setup.ADDED and not plan.commands
    assert not plan.path.exists()
    plan = setup.planned("copilot", CODE, cwd=cwd, home=home)
    assert plan.path == cwd / ".vscode" / "mcp.json"
    plan = setup.planned("claude-code", CODE, "/opt/agent", cwd=cwd, home=home)
    assert plan.path is None and plan.text == ""
    assert plan.commands == setup.claude_code_commands(CODE, "/opt/agent")
    with pytest.raises(setup.SetupRefused, match="claude-code, codex, copilot"):
        setup.planned("other", CODE, cwd=cwd, home=home)


def test_write_replaces_the_file_whole_and_keeps_its_mode(tmp_path: Path) -> None:
    path = tmp_path / ".codex" / "config.toml"
    setup.write(path, "a = 1\n")
    assert path.read_text(encoding="utf-8") == "a = 1\n"
    assert path.stat().st_mode & 0o777 == 0o600
    os.chmod(path, 0o644)
    plan = setup.planned("codex", CODE, cwd=tmp_path, home=tmp_path)
    assert plan.path == path and plan.what == setup.ADDED
    setup.write(path, plan.text)
    assert path.stat().st_mode & 0o777 == 0o644
    assert tomllib.loads(path.read_text(encoding="utf-8"))["a"] == 1
    assert [one.name for one in path.parent.iterdir()] == ["config.toml"]


def test_a_merge_is_checked_by_reading_it() -> None:
    # A line that looks like the session's table inside a string of another key.
    held = 'notes = """\n[mcp_servers.datalayer_session]\nmine\n"""\n\n[other]\na = 1\n'
    with pytest.raises(setup.SetupRefused):
        setup.merged_codex(held, CODE)
    # The session's table said in two places: what is left would not be the invite's.
    held = (
        f"{setup.codex_block(OTHER)}\n\n[other]\na = 1\n\n"
        '[mcp_servers.datalayer_session.env]\nA = "1"\n'
    )
    with pytest.raises(setup.SetupRefused, match="nothing was written"):
        setup.merged_codex(held, CODE)
    # The table as it is, with a part of it elsewhere, is not "unchanged".
    held = held.replace(OTHER, CODE)
    with pytest.raises(setup.SetupRefused):
        setup.merged_codex(held, CODE)
    # Written another way: a quoted name, a dotted key.
    for other in (
        '["mcp_servers"."datalayer_session"]\ncommand = "x"\n',
        'mcp_servers.datalayer_session.command = "x"\n',
        'mcp_servers = "none"\n',
    ):
        with pytest.raises(setup.SetupRefused):
            setup.merged_codex(other, CODE)


def test_a_program_is_written_as_toml_whatever_its_path() -> None:
    for program in (r"C:\Users\Ada\agent.exe", '/opt/my "agent"', "/opt/agént", "a\nb = 1"):
        merged, _ = setup.merged_codex('model = "gpt-5"\n', CODE, program)
        parsed = tomllib.loads(merged)
        assert parsed["model"] == "gpt-5" and set(parsed) == {"model", "mcp_servers"}
        assert parsed["mcp_servers"] == {
            "datalayer_session": {
                "command": program,
                "args": ["sessions", "attach", CODE],
                "tool_timeout_sec": 120,
            }
        }
        assert setup.merged_codex(merged, CODE, program) == (merged, setup.UNCHANGED)
        entry = json.loads(setup.merged_vscode("", CODE, program)[0])["servers"][SERVER_NAME]
        assert entry["command"] == program


def test_the_line_endings_of_a_file_are_kept(tmp_path: Path) -> None:
    held = '# mine\r\nmodel = "gpt-5"\r\n'
    merged, what = setup.merged_codex(held, CODE)
    assert what == setup.ADDED and merged.startswith(held)
    assert "\n" not in merged.replace("\r\n", "") and merged.endswith("\r\n")
    assert setup.merged_codex(merged, CODE) == (merged, setup.UNCHANGED)
    with pytest.raises(setup.SetupRefused, match="two kinds"):
        setup.merged_codex("a = 1\r\nb = 2\n", CODE)
    merged, _ = setup.merged_vscode('{\r\n  "servers": {}\r\n}\r\n', CODE)
    assert "\n" not in merged.replace("\r\n", "")
    # Read and written as they are on disk.
    path = tmp_path / ".codex" / "config.toml"
    path.parent.mkdir()
    path.write_bytes(held.encode())
    plan = setup.planned("codex", CODE, cwd=tmp_path, home=tmp_path)
    setup.write(path, plan.text, was=plan.was)
    assert path.read_bytes().startswith(held.encode()) and b"\r\n[mcp_servers" in path.read_bytes()


def test_vscode_refuses_a_key_said_twice_and_keeps_what_is_not_ascii() -> None:
    with pytest.raises(setup.SetupRefused, match="twice"):
        setup.merged_vscode('{"servers": {"a": {}, "a": {"x": 1}}}', CODE)
    with pytest.raises(setup.SetupRefused, match="twice"):
        setup.merged_vscode('{"servers": {}, "servers": {"a": {}}}', CODE)
    merged, _ = setup.merged_vscode('{"servers": {"café": {"command": "é"}}}', CODE)
    assert '"café"' in merged and json.loads(merged)["servers"]["café"] == {"command": "é"}


@pytest.mark.skipif(os.name != "posix", reason="symbolic links")
def test_a_link_is_never_read_through_or_written_over(tmp_path: Path) -> None:
    home, elsewhere = tmp_path / "home", tmp_path / "elsewhere"
    (home / ".codex").mkdir(parents=True)
    elsewhere.mkdir()
    target = elsewhere / "config.toml"
    target.write_text('model = "gpt-5"\n', encoding="utf-8")
    link = home / ".codex" / "config.toml"
    link.symlink_to(target)
    with pytest.raises(setup.SetupRefused, match="symbolic link"):
        setup.planned("codex", CODE, cwd=tmp_path, home=home)
    with pytest.raises(setup.SetupRefused, match="symbolic link"):
        setup.write(link, "a = 1\n")
    assert link.is_symlink() and target.read_text(encoding="utf-8") == 'model = "gpt-5"\n'
    # The folder itself a link: what is written would land outside the folder worked in.
    work = tmp_path / "work"
    work.mkdir()
    (work / ".vscode").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(setup.SetupRefused, match="symbolic link"):
        setup.planned("copilot", CODE, cwd=work, home=home)
    with pytest.raises(setup.SetupRefused, match="symbolic link"):
        setup.write(work / ".vscode" / "mcp.json", "{}\n")
    assert sorted(one.name for one in elsewhere.iterdir()) == ["config.toml"]
    # What is there and is not a file.
    (work / "folder" / ".vscode" / "mcp.json").mkdir(parents=True)
    with pytest.raises(setup.SetupRefused, match="not a file"):
        setup.planned("copilot", CODE, cwd=work / "folder", home=home)


def test_a_file_changed_since_it_was_read_is_left_as_it_is(tmp_path: Path) -> None:
    path = tmp_path / ".codex" / "config.toml"
    setup.write(path, 'model = "gpt-5"\n')
    plan = setup.planned("codex", CODE, cwd=tmp_path, home=tmp_path)
    assert plan.was == 'model = "gpt-5"\n'
    path.write_text('model = "gpt-6"\n', encoding="utf-8")
    with pytest.raises(setup.SetupRefused, match="changed since"):
        setup.write(path, plan.text, was=plan.was)
    assert path.read_text(encoding="utf-8") == 'model = "gpt-6"\n'
    assert [one.name for one in path.parent.iterdir()] == ["config.toml"]
    # Not UTF-8: refused, not guessed.
    path.write_bytes(b'model = "\xff"\n')
    with pytest.raises(setup.SetupRefused, match="UTF-8"):
        setup.planned("codex", CODE, cwd=tmp_path, home=tmp_path)
