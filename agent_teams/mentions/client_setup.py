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
link points to. The folder is opened itself, no link followed, and the file
is read, staged and replaced from that descriptor, so a link put at the
path between a look and a write leads nowhere. `write` replaces a file in
one step, with its mode kept, under a lock on its folder, and only when it
still reads as it did when the merge was made. Where a file cannot be
opened from its folder's descriptor (Windows), nothing is read or written:
the setup is refused, and the invite prints what to add by hand.

Nothing here calls a service: the session's address is given.
"""

from __future__ import annotations

import errno
import json
import os
import re
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .invites import SERVER_NAME, attach_args, client_configs

try:  # POSIX
    import fcntl
except ModuleNotFoundError:  # pragma: no cover - Windows: nothing is written there
    fcntl = None  # type: ignore[assignment]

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


def codex_block(address: str, program: str = "agent") -> str:
    """
    The session's table for ``~/.codex/config.toml``, as an invite prints it.

    Parameters
    ----------
    address : str
        The session's address, ``<AGENT_ULID>:<SESSION_ULID>``.
    program : str
        The ``agent`` program, as it is run on this machine.

    Returns
    -------
    str
        The table, without the comment naming the file, no trailing newline.
    """
    said = client_configs(address, "codex", program)["Codex (config.toml)"]
    return "\n".join(line for line in said.split("\n") if not line.startswith("#"))


def vscode_entry(address: str, program: str = "agent") -> Dict[str, Any]:
    """
    The session's entry for ``.vscode/mcp.json``, as an invite prints it.

    Parameters
    ----------
    address : str
        The session's address, ``<AGENT_ULID>:<SESSION_ULID>``.
    program : str
        The ``agent`` program, as it is run on this machine.

    Returns
    -------
    dict
        ``{type, command, args}``.
    """
    said = client_configs(address, "copilot", program)["VS Code (.vscode/mcp.json)"]
    return dict(json.loads(said)["servers"][SERVER_NAME])


def claude_code_commands(address: str, program: str = "agent") -> List[List[str]]:
    """
    Claude Code's own commands that set the session's server, for the user.

    The first removes an entry left by an earlier session (it fails when there
    is none: that is not an error); the second adds this one. Claude Code
    writes its own files.

    Parameters
    ----------
    address : str
        The session's address, ``<AGENT_ULID>:<SESSION_ULID>``.
    program : str
        The ``agent`` program, as it is run on this machine.

    Returns
    -------
    list of list of str
        Two argument lists, run in order, without a shell.
    """
    entry = {**vscode_entry(address, program), "args": attach_args(address, "claude-code")}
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


def merged_codex(text: str, address: str, program: str = "agent") -> Tuple[str, str]:
    """
    Codex's config with the session's table set, every other line kept.

    Parameters
    ----------
    text : str
        The file as it is; ``""`` for none.
    address : str
        The session's address, ``<AGENT_ULID>:<SESSION_ULID>``.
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
    block = codex_block(address, program)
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


def merged_vscode(text: str, address: str, program: str = "agent") -> Tuple[str, str]:
    """
    A folder's ``.vscode/mcp.json`` with the session's entry set, every other key kept.

    Parameters
    ----------
    text : str
        The file as it is; ``""`` for none.
    address : str
        The session's address, ``<AGENT_ULID>:<SESSION_ULID>``.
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
    entry = vscode_entry(address, program)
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


#: Whether a file is opened from its folder's descriptor, links not followed:
#: what reading and writing a person's config stand on. Not on Windows.
_NO_FOLLOW = (
    hasattr(os, "O_NOFOLLOW")
    and hasattr(os, "O_DIRECTORY")
    and os.open in os.supports_dir_fd
    and os.rename in os.supports_dir_fd
    and os.unlink in os.supports_dir_fd
)

#: Said where it is not.
NO_SAFE_WRITE = (
    "{path} cannot be written safely on this system (a file is not opened "
    "from its folder there, so a link could lead the write elsewhere): add "
    "what the invite prints yourself."
)

#: What the system answers for a link met where none is followed.
_LINK_ERRORS = (errno.ELOOP, errno.ENOTDIR, errno.EMLINK)


def _a_link(path: Path) -> SetupRefused:
    return SetupRefused(
        f"{path} is a symbolic link, or not what it should be: only the file "
        "itself is written. Add what the invite prints yourself."
    )


def _folder(path: Path, *, create: bool = False) -> Optional[int]:
    """Open the file's folder, the folder itself and never a link to it:
    its descriptor, which everything else is opened from, so nothing put at
    the path afterwards is followed. ``None`` when there is no folder.
    """
    if not _NO_FOLLOW:
        raise SetupRefused(NO_SAFE_WRITE.format(path=path))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    for _ in range(2):
        try:
            return os.open(path.parent, flags)
        except FileNotFoundError:
            if not create:
                return None
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            if error.errno in _LINK_ERRORS:
                raise _a_link(path.parent) from None
            raise
    raise SetupRefused(f"{path.parent} could not be made.")


def _read_in(folder: int, path: Path) -> Tuple[str, Optional[int]]:
    """The file's text as it is written, line endings included, and its
    mode, read from its folder's descriptor with no link followed; ``""``
    and ``None`` for no file.
    """
    try:
        opened = os.open(
            path.name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0),
            dir_fd=folder,
        )
    except FileNotFoundError:
        return "", None
    except OSError as error:
        if error.errno in _LINK_ERRORS:
            raise _a_link(path) from None
        raise
    try:
        found = os.fstat(opened)
        if not stat.S_ISREG(found.st_mode):
            raise SetupRefused(f"{path} is not a file.")
        read = bytearray()
        while True:
            more = os.read(opened, 1 << 16)
            if not more:
                break
            read += more
    finally:
        os.close(opened)
    try:
        # Decoded as it is on disk: no line ending is translated.
        return read.decode("utf-8"), found.st_mode & 0o777
    except UnicodeDecodeError:
        raise SetupRefused(f"{path} is not UTF-8 text: nothing was written.") from None


def _held(path: Path) -> str:
    """The file's text as it is written, line endings included; ``""`` for none."""
    folder = _folder(path)
    if folder is None:
        return ""
    try:
        return _read_in(folder, path)[0]
    finally:
        os.close(folder)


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


def planned(client: str, address: str, program: str = "agent", *, cwd: Path, home: Path) -> Planned:
    """
    Read a client's config and say what its setup changes; nothing is written.

    Parameters
    ----------
    client : str
        One of `SETUP_CLIENTS`.
    address : str
        The session's address, ``<AGENT_ULID>:<SESSION_ULID>``.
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
        return Planned(client, None, "", ADDED, claude_code_commands(address, program))
    text = _held(path)
    merge = merged_codex if client == "codex" else merged_vscode
    merged, what = merge(text, address, program)
    return Planned(client, path, merged, what, [], text)


def write(path: Path, text: str, *, was: Optional[str] = None) -> None:
    """
    Replace a config file in one step: whole, or not at all; its mode kept.

    The folder is opened once, itself and never a link to it, and the file
    is read, staged and replaced from that descriptor, no link followed: a
    link put at the path after it was looked at leads nowhere. The new text
    is staged first, beside the file. Then, under a lock on the folder that
    every `write` takes, the file is read again, compared with ``was``, and
    replaced by the staged one.

    What this cannot close: a program that takes no lock (an editor) may
    save the file between that last read and the replacement, two system
    calls apart, and its save is then replaced. Nothing in a file system
    compares and replaces in one step; the time the staged text takes to be
    written is not part of that window.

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
        When the file or its folder is a symbolic link, is not a file, was
        changed since it was read, or the system opens no file from its
        folder (Windows): nothing is written then.
    """
    folder = _folder(path, create=True)
    assert folder is not None  # noqa: S101 - made when it was not there
    staged = f".{path.name}.{secrets.token_hex(8)}.tmp"
    try:
        handle = os.open(
            staged,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0),
            0o600,
            dir_fd=folder,
        )
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="") as file:
                file.write(text)
                file.flush()
                # The commit: every `write` of this folder waits its turn here.
                fcntl.flock(folder, fcntl.LOCK_EX)
                held, mode = _read_in(folder, path)
                if was is not None and held != was:
                    raise SetupRefused(
                        f"{path} was changed since it was read: nothing was written, run again."
                    )
                os.fchmod(file.fileno(), 0o600 if mode is None else mode)
                os.rename(staged, path.name, src_dir_fd=folder, dst_dir_fd=folder)
        except BaseException:
            try:
                os.unlink(staged, dir_fd=folder)
            except OSError:
                pass
            raise
    finally:
        # Closing it lets the lock go.
        os.close(folder)
