# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The setup of a person's own agent, written for them instead of pasted.

`mentions.invites.client_configs` says what a person pastes into Claude
Code, Codex or VS Code to join a session. This module writes the same thing
where each client reads it, so that joining is one command:

- Claude Code: its own `claude mcp` commands (`claude_code_commands`); its
  files are never touched.
- Codex: the ``[mcp_servers.datalayer_session]`` table of
  ``~/.codex/config.toml`` (`merged_codex`).
- Copilot in VS Code: the ``datalayer-session`` entry of the folder's
  ``.vscode/mcp.json`` (`merged_vscode`).

The merges are pure: text in, text out, with what happened (``added``,
``replaced``, ``unchanged``). Only the session's own entry changes; every
other line of a TOML file is kept as written, and every other key of a JSON
file is kept. A merge of TOML is checked by reading both texts: the session's
table is the one an invite prints, and everything else reads as it did.

A file that cannot be merged safely is refused in a sentence (`SetupRefused`)
and left as it is: comments or a key said twice in the JSON, the entry
written in a form this does not know, line endings of two kinds, text that
is not UTF-8, no TOML reader on this Python. So is a file, or its folder,
that is a symbolic link: what is written is the file itself, never what a
link points to. `write` replaces a file in one step, with its mode kept, and
only when it still reads as it did when the merge was made.

Nothing here calls a service: the invite's code is given.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .invites import SERVER_NAME, client_configs

try:  # Python 3.11 and later
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    try:
        import tomli as tomllib  # a dependency of this package there
    except ModuleNotFoundError:
        tomllib = None  # type: ignore[assignment]

__all__ = [
    "ADDED",
    "REPLACED",
    "SETUP_CLIENTS",
    "UNCHANGED",
    "Planned",
    "SetupRefused",
    "claude_code_commands",
    "codex_block",
    "merged_codex",
    "merged_vscode",
    "planned",
    "setup_path",
    "vscode_entry",
    "write",
]

#: What a merge did to the session's entry.
ADDED = "added"
REPLACED = "replaced"
UNCHANGED = "unchanged"

#: The clients a setup is written for.
SETUP_CLIENTS: Tuple[str, ...] = ("claude-code", "codex", "copilot")

#: The session's table in Codex's config.
CODEX_TABLE = f"mcp_servers.{SERVER_NAME.replace('-', '_')}"

_TABLE = re.compile(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(#.*)?$")


class SetupRefused(RuntimeError):
    """A client's config cannot be written safely: why, in a sentence."""


def codex_block(code: str, program: str = "agent") -> str:
    """
    The session's table for ``~/.codex/config.toml``, as an invite prints it.

    Parameters
    ----------
    code : str
        The invite's code.
    program : str
        The ``agent`` program, as it is run on this machine.

    Returns
    -------
    str
        The table, without the comment naming the file, no trailing newline.
    """
    said = client_configs(code, "codex", program)["Codex (config.toml)"]
    return "\n".join(line for line in said.split("\n") if not line.startswith("#"))


def vscode_entry(code: str, program: str = "agent") -> Dict[str, Any]:
    """
    The session's entry for ``.vscode/mcp.json``, as an invite prints it.

    Parameters
    ----------
    code : str
        The invite's code.
    program : str
        The ``agent`` program, as it is run on this machine.

    Returns
    -------
    dict
        ``{type, command, args}``.
    """
    said = client_configs(code, "copilot", program)["VS Code (.vscode/mcp.json)"]
    return dict(json.loads(said)["servers"][SERVER_NAME])


def claude_code_commands(code: str, program: str = "agent") -> List[List[str]]:
    """
    Claude Code's own commands that set the session's server, for the user.

    The first removes an entry left by an earlier session (it fails when there
    is none: that is not an error); the second adds this one. Claude Code
    writes its own files.

    Parameters
    ----------
    code : str
        The invite's code.
    program : str
        The ``agent`` program, as it is run on this machine.

    Returns
    -------
    list of list of str
        Two argument lists, run in order, without a shell.
    """
    entry = vscode_entry(code, program)
    return [
        ["claude", "mcp", "remove", "--scope", "user", SERVER_NAME],
        [
            "claude",
            "mcp",
            "add-json",
            "--scope",
            "user",
            SERVER_NAME,
            json.dumps(entry, separators=(",", ":")),
        ],
    ]


def _parsed_toml(text: str, what: str) -> Dict[str, Any]:
    """The TOML read; refused when it is not TOML, or when nothing here reads TOML:
    a merge that cannot be checked is not made."""
    if tomllib is None:
        raise SetupRefused(
            "This Python reads no TOML (`pip install tomli`): add the block "
            "the invite prints to the Codex config yourself."
        )
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise SetupRefused(f"{what} is not valid TOML ({error}).") from None


def _line_ending(text: str, what: str) -> str:
    """The one line ending `text` is written with; refused when it has two."""
    if "\r" not in text:
        return "\n"
    if "\r" in text.replace("\r\n", "") or "\n" in text.replace("\r\n", ""):
        raise SetupRefused(f"{what} has line endings of two kinds: nothing was written.")
    return "\r\n"


def merged_codex(text: str, code: str, program: str = "agent") -> Tuple[str, str]:
    """
    Codex's config with the session's table set, every other line kept.

    Parameters
    ----------
    text : str
        The file as it is; ``""`` for none.
    code : str
        The invite's code.
    program : str
        The ``agent`` program, as it is run on this machine.

    Returns
    -------
    tuple of str
        The new text, and `ADDED`, `REPLACED` or `UNCHANGED`.

    Raises
    ------
    SetupRefused
        When the file is not TOML, names the session's server in a form that
        is not its own table, or would read differently outside that table.
    """
    ending = _line_ending(text, "The Codex config")
    held = text.replace("\r\n", "\n")
    before = _parsed_toml(held, "The Codex config")
    block = codex_block(code, program)
    said = _parsed_toml(block, "The session's table")
    lines = held.split("\n")
    start = end = -1
    for index, line in enumerate(lines):
        found = _TABLE.match(line)
        if not found:
            continue
        name = found.group(1).strip()
        mine = name == CODEX_TABLE or name.startswith(f"{CODEX_TABLE}.")
        if mine and start < 0:
            start = index
        elif start >= 0 and not mine:
            end = index
            break
    if start < 0:
        servers = before.get("mcp_servers")
        if isinstance(servers, dict) and CODEX_TABLE.rpartition(".")[2] in servers:
            raise SetupRefused(
                f"The Codex config names {CODEX_TABLE} in a form that is not a "
                f"[{CODEX_TABLE}] table: replace it yourself with the block the invite prints."
            )
        kept = held.rstrip("\n")
        merged = f"{kept}\n\n{block}\n" if kept else f"{block}\n"
        what = ADDED
    else:
        if end < 0:
            end = len(lines)
        # The blank lines between the table and the next one stay with the file.
        while end > start and not lines[end - 1].strip():
            end -= 1
        tail = lines[end:]
        merged = "\n".join(lines[:start] + block.split("\n") + tail)
        if not tail:
            merged += "\n"
        what = UNCHANGED if merged == held else REPLACED
    # The merge is by line; what it made is checked by reading it: the
    # session's table is the invite's, and everything else reads as it did.
    after = _parsed_toml(merged, "The Codex config, once merged,")
    ours = CODEX_TABLE.rpartition(".")[2]

    def rest(parsed: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """`parsed` without the session's table; ``None`` when its servers are no table."""
        servers = parsed.get("mcp_servers", {})
        if not isinstance(servers, dict):
            return None
        others = {k: v for k, v in servers.items() if k != ours}
        return {**{k: v for k, v in parsed.items() if k != "mcp_servers"}, "mcp_servers": others}

    kept_before, kept_after = rest(before), rest(after)
    if (
        kept_before is None
        or kept_before != kept_after
        or after["mcp_servers"].get(ours) != said["mcp_servers"][ours]
    ):
        raise SetupRefused(
            "The Codex config would not read as it does outside the session's table, "
            "or the table would not be the invite's: nothing was written. "
            "Add the block the invite prints yourself."
        )
    if what == UNCHANGED:
        return text, UNCHANGED
    return merged.replace("\n", ending), what


def merged_vscode(text: str, code: str, program: str = "agent") -> Tuple[str, str]:
    """
    A folder's ``.vscode/mcp.json`` with the session's entry set, every other key kept.

    Parameters
    ----------
    text : str
        The file as it is; ``""`` for none.
    code : str
        The invite's code.
    program : str
        The ``agent`` program, as it is run on this machine.

    Returns
    -------
    tuple of str
        The new text, and `ADDED`, `REPLACED` or `UNCHANGED`.

    Raises
    ------
    SetupRefused
        When the file is not plain JSON (comments), says a key twice, or is
        not an object of servers.
    """
    entry = vscode_entry(code, program)
    ending = _line_ending(text, "The mcp.json")
    if text.strip():
        try:
            held = json.loads(text, object_pairs_hook=_once)
        except (ValueError, RecursionError):
            raise SetupRefused(
                "The mcp.json is not plain JSON (it may hold comments): add the "
                "entry the invite prints yourself."
            ) from None
    else:
        held = {}
    if not isinstance(held, dict) or not isinstance(held.get("servers", {}), dict):
        raise SetupRefused('The mcp.json is not an object with "servers".')
    servers = dict(held.get("servers", {}))
    if servers.get(SERVER_NAME) == entry:
        return text, UNCHANGED
    what = REPLACED if SERVER_NAME in servers else ADDED
    servers[SERVER_NAME] = entry
    merged = json.dumps({**held, "servers": servers}, indent=2, ensure_ascii=False) + "\n"
    return merged.replace("\n", ending), what


def _once(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    """A JSON object whose keys are each said once: a key said twice has no
    one value to keep, and is refused."""
    said = dict(pairs)
    if len(said) != len(pairs):
        raise SetupRefused(
            "The mcp.json says a key twice: add the entry the invite prints yourself."
        )
    return said


def _own_file(path: Path) -> None:
    """Refuse a file, or its folder, that is a symbolic link, and what is
    there and is not a file: only the file itself is read and written."""
    for one in (path.parent, path):
        if one.is_symlink():
            raise SetupRefused(
                f"{one} is a symbolic link: only the file itself is written. "
                f"Add what the invite prints yourself."
            )
    if path.exists() and not path.is_file():
        raise SetupRefused(f"{path} is not a file.")


def _held(path: Path) -> str:
    """The file's text as it is written, line endings included; ``""`` for none."""
    _own_file(path)
    try:
        with open(path, encoding="utf-8", newline="") as file:
            return file.read()
    except FileNotFoundError:
        return ""
    except UnicodeDecodeError:
        raise SetupRefused(f"{path} is not UTF-8 text: nothing was written.") from None


def setup_path(client: str, *, cwd: Path, home: Path) -> Optional[Path]:
    """
    The file a client's setup is written in.

    Parameters
    ----------
    client : str
        One of `SETUP_CLIENTS`.
    cwd : Path
        The folder the person works in.
    home : Path
        The person's home.

    Returns
    -------
    Path or None
        ``~/.codex/config.toml`` for Codex, the folder's ``.vscode/mcp.json``
        for Copilot, ``None`` for Claude Code, which writes its own.
    """
    if client not in SETUP_CLIENTS:
        raise SetupRefused(f"A setup is written for {', '.join(SETUP_CLIENTS)}.")
    if client == "codex":
        return home / ".codex" / "config.toml"
    if client == "copilot":
        return cwd / ".vscode" / "mcp.json"
    return None


@dataclass(frozen=True)
class Planned:
    """
    What setting a client up does, decided before anything is written.

    Attributes
    ----------
    client : str
        One of `SETUP_CLIENTS`.
    path : Path or None
        The file to write; ``None`` for Claude Code.
    text : str
        The file's new text; ``""`` for Claude Code.
    what : str
        `ADDED`, `REPLACED` or `UNCHANGED`; `ADDED` for Claude Code.
    commands : list of list of str
        Claude Code's commands to run; empty for the others.
    was : str
        The file's text when it was read, for `write` to check; ``""`` for none.
    """

    client: str
    path: Optional[Path]
    text: str
    what: str
    commands: List[List[str]]
    was: str = ""


def planned(client: str, code: str, program: str = "agent", *, cwd: Path, home: Path) -> Planned:
    """
    Read a client's config and say what its setup changes; nothing is written.

    Parameters
    ----------
    client : str
        One of `SETUP_CLIENTS`.
    code : str
        The invite's code.
    program : str
        The ``agent`` program, as it is run on this machine.
    cwd : Path
        The folder the person works in.
    home : Path
        The person's home.

    Returns
    -------
    Planned
        The file and its new text, or Claude Code's commands.
    """
    path = setup_path(client, cwd=cwd, home=home)
    if path is None:
        return Planned(client, None, "", ADDED, claude_code_commands(code, program))
    text = _held(path)
    merge = merged_codex if client == "codex" else merged_vscode
    merged, what = merge(text, code, program)
    return Planned(client, path, merged, what, [], text)


def write(path: Path, text: str, *, was: Optional[str] = None) -> None:
    """
    Replace a config file in one step: whole, or not at all; its mode kept.

    Parameters
    ----------
    path : Path
        The file.
    text : str
        Its new text.
    was : str, optional
        The file's text when the merge was made (`Planned.was`): a file that
        reads otherwise now was changed since, and is left as it is.

    Raises
    ------
    SetupRefused
        When the file or its folder is a symbolic link, is not a file, or
        was changed since it was read.
    """
    _own_file(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if was is not None and _held(path) != was:
        raise SetupRefused(f"{path} was changed since it was read: nothing was written, run again.")
    try:
        mode = path.lstat().st_mode & 0o777
    except FileNotFoundError:
        mode = 0o600
    handle, temporary = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as file:
            file.write(text)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
