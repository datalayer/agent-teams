# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Invites into a session, the machine key that joins it, and attached agents.

A person's own agent (a native agent: Claude Code, Codex, VS Code Copilot)
joins a session with three things, and no code carried by hand:

1. **a key pair made on its machine** (`machine_key`, `key_path`): one per
   client, kept in a ``0600`` file of a ``0700`` folder, its private half
   never sent, printed or logged;
2. **its sponsor's approval**: the bridge asks to join with the key
   (`ask_to_join`, signed by it, nobody's sign-in), which grants nothing;
   the sponsor, signed in, reads what is asked (`asked`) and approves it
   (`approve`) by the short approval code the request answered;
3. **a five-minute token bound to that key** (`token`, `Grant`), asked and
   renewed with the key alone: the sponsor's sign-in is never held by the
   bridge.

Every call here is one request to ai-agents
(``/api/ai-agents/v1/agents/…``): `invite`, `invites`, `revoke`, `asked`,
`approve` and the attached agents (`attached_agents`, `set_attached`,
`remove_attached`) with the person's own token; `ask_to_join` and `token`
with an assertion by the machine key. No token is kept on disk.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from .contract import CLIENTS, INVITE_MAX_HOURS

__all__ = [
    "NOT_APPROVED",
    "PENDING",
    "Grant",
    "InvitesRefused",
    "approve",
    "ask_to_join",
    "asked",
    "attach_args",
    "attached_agents",
    "client_configs",
    "invite",
    "invites",
    "key_path",
    "machine_key",
    "machine_label",
    "remove_attached",
    "revoke",
    "set_attached",
    "token",
    "toml_string",
    "use_transport",
]

#: What ai-agents answers a key asking for its token: nothing approved for
#: it in that session (`NOT_APPROVED`), or a request of its own still waiting
#: for its sponsor (`PENDING`).
NOT_APPROVED = 404
PENDING = 409

#: A transport standing in for ai-agents in a test; ``None`` for the network.
_TRANSPORT: Optional[Any] = None

#: The name a person's own agent's config gives the session's MCP server.
SERVER_NAME = "datalayer-session"


class InvitesRefused(RuntimeError):
    """The ai-agents service refused, or did not answer: its sentence, its status.

    Parameters
    ----------
    said : str
        The sentence.
    status : int
        The status it answered, ``0`` when nothing answered.
    """

    def __init__(self, said: str, status: int = 0) -> None:
        super().__init__(said)
        self.status = status


def use_transport(transport: Optional[Any]) -> None:
    """
    Send the calls through ``transport`` (a test's); ``None`` puts the network back.

    Parameters
    ----------
    transport : httpx transport or None
        What stands in for ai-agents.
    """
    global _TRANSPORT
    _TRANSPORT = transport


async def _call(
    token: Optional[str], method: str, path: str, body: Optional[Mapping[str, Any]] = None
) -> Dict[str, Any]:
    """One call to ai-agents: its answer, or the refusal. Signed with the
    person's token; ``None`` for a call the machine key signs in its body,
    which carries nobody's sign-in."""
    import httpx

    from .service import AGENTS_API, ai_agents_url

    if token is not None and not token:
        raise InvitesRefused(
            "Invites are made and approved with your own sign-in: `datalayer sign in`."
        )
    address = ai_agents_url()
    if not address:
        raise InvitesRefused(
            "Invites cannot be read: no ai-agents service is configured (DATALAYER_AI_AGENTS_URL)."
        )
    url = f"{address}{AGENTS_API}{path}"
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        async with httpx.AsyncClient(timeout=20.0, transport=_TRANSPORT) as client:
            response = await client.request(
                method,
                url,
                headers=headers,
                json=dict(body) if body is not None else None,
            )
    except httpx.HTTPError as error:
        raise InvitesRefused(f"ai-agents did not answer: {error}") from None
    if response.status_code >= 300:
        try:
            detail = (response.json() or {}).get("detail")
        except ValueError:
            detail = None
        raise InvitesRefused(
            str(detail or f"ai-agents answered {response.status_code}.")[:300],
            response.status_code,
        )
    answered = response.json()
    return dict(answered) if isinstance(answered, dict) else {}


async def invite(
    token: str,
    address: str,
    *,
    client: str,
    sponsor_uid: str = "",
    hours: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Invite a sponsor's attached agent into a session.

    Parameters
    ----------
    token : str
        The token of the session's person, or of its agent's owner.
    address : str
        The session, ``<AGENT_ULID>:<SESSION_ULID>``.
    client : str
        The agent, one of `mentions.contract.CLIENTS`.
    sponsor_uid : str
        Whose agent: ``""`` for the caller.
    hours : float or None
        How long the invite stands (`INVITE_HOURS` unsaid, `INVITE_MAX_HOURS` at most).

    Returns
    -------
    dict
        ``{invite}``: it carries no code. The sponsor's agent joins with
        the key of its machine, once the sponsor approved it.
    """
    if client not in CLIENTS:
        raise InvitesRefused(f"The client is one of {', '.join(CLIENTS)}.", 422)
    if hours is not None and not 0 < hours <= INVITE_MAX_HOURS:
        raise InvitesRefused(f"An invite stands {INVITE_MAX_HOURS} hours at most.", 422)
    body: Dict[str, Any] = {"client": client, "sponsor_uid": sponsor_uid}
    if hours is not None:
        body["hours"] = hours
    answered = await _call(token, "POST", f"/sessions/{address.upper()}/invites", body)
    return {"invite": answered.get("invite") or {}}


async def invites(token: str, address: str) -> List[Dict[str, Any]]:
    """
    The invites into a session: all for who may share it, their own for a sponsor.

    Parameters
    ----------
    token : str
        The person's token.
    address : str
        The session.

    Returns
    -------
    list of dict
        Each `mentions.contract.SessionInvite`.
    """
    answered = await _call(token, "GET", f"/sessions/{address.upper()}/invites")
    return [dict(one) for one in answered.get("invites") or []]


async def revoke(token: str, address: str, uid: str) -> Dict[str, Any]:
    """
    Revoke an invite: the key it was approved for gets no token from now on.

    Parameters
    ----------
    token : str
        The person's token.
    address : str
        The session.
    uid : str
        The invite's ULID.

    Returns
    -------
    dict
        The invite, revoked.
    """
    answered = await _call(token, "DELETE", f"/sessions/{address.upper()}/invites/{uid.upper()}")
    return dict(answered.get("invite") or {})


@dataclass(frozen=True)
class Grant:
    """
    An attached token and what it is for.

    Attributes
    ----------
    token : str
        The attached token (`ATTACHED_TOKEN_S` long), bound to the machine key.
    exp : float
        When it ends, epoch seconds.
    invite : dict
        The invite it was made from (`SessionInvite`).
    agent : dict
        The attached agent: ``{uid, name, emoji, client}``.
    runtime_url : str or None
        Where the runtime holding the session serves, as ai-agents says it:
        ``""`` when no runtime holds it now, ``None`` when ai-agents did not
        say (the bridge then finds it itself).
    """

    token: str
    exp: float
    invite: Dict[str, Any]
    agent: Dict[str, Any]
    runtime_url: Optional[str] = None

    @classmethod
    def of(cls, answered: Mapping[str, Any]) -> "Grant":
        """
        Read ai-agents' answer to a key asking for its token.

        Parameters
        ----------
        answered : Mapping
            ``{access_token, expires_in, exp, invite, agent, runtime_url?}``.

        Returns
        -------
        Grant
            The grant.
        """
        token = str(answered.get("access_token") or "")
        invite = dict(answered.get("invite") or {})
        agent = dict(answered.get("agent") or {})
        if not token or not invite.get("uid") or not agent.get("uid"):
            raise InvitesRefused("ai-agents answered no attached token.")
        exp = float(answered.get("exp") or 0) or time.time() + float(
            answered.get("expires_in") or 0
        )
        said = answered.get("runtime_url")
        runtime_url = None if said is None else str(said).rstrip("/")
        return cls(token=token, exp=exp, invite=invite, agent=agent, runtime_url=runtime_url)

    @property
    def address(self) -> str:
        """The session it is in, ``<AGENT_ULID>:<SESSION_ULID>``."""
        return str(self.invite.get("session") or "").upper()


# --- the machine key, and what it asks ------------------------------------------------------

_CLIENT = re.compile(r"[a-z][a-z0-9-]{0,31}")
_UNPRINTABLE = re.compile(r"[^\x20-\x7e]")


def key_path(client: str) -> Path:
    """
    Where the machine key of one client is kept on this machine.

    Parameters
    ----------
    client : str
        One of `mentions.contract.CLIENTS`.

    Returns
    -------
    Path
        ``~/.datalayer/agent-runtimes/attached/keys/<client>.key``: a
        ``0600`` file in a ``0700`` folder.
    """
    if client not in CLIENTS or not _CLIENT.fullmatch(client):
        raise InvitesRefused(f"The client is one of {', '.join(CLIENTS)}.", 422)
    return Path.home() / ".datalayer" / "agent-runtimes" / "attached" / "keys" / f"{client}.key"


def machine_key(client: str) -> Any:
    """
    The key pair of this machine for one client, made the first time.

    The private half stays in its file (``0600``, its folder ``0700``): it
    is never sent, printed or logged. A file another account can read, a
    symbolic link or what is no key is refused, never replaced.

    Parameters
    ----------
    client : str
        One of `mentions.contract.CLIENTS`.

    Returns
    -------
    agent_teams.mentions.proofs.MachineKey
        The key.
    """
    from .proofs import MachineKey

    path = key_path(client)
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix" and path.parent.stat().st_mode & 0o077:
            os.chmod(path.parent, 0o700)
        return MachineKey.load(path)
    except PermissionError as refused:
        raise InvitesRefused(f"This machine's key is not read: {refused}") from None
    except (OSError, ValueError) as error:
        raise InvitesRefused(
            f"This machine's key at {path} is not read ({error}): move it away and attach "
            "again, which makes a new one for you to approve."
        ) from None


def machine_label() -> str:
    """What a sponsor reads to know this machine when approving: its host name, one short line."""
    import socket

    said = _UNPRINTABLE.sub(" ", socket.gethostname() or "")
    return " ".join(said.split())[:64] or "this machine"


async def ask_to_join(key: Any, address: str, client: str, *, label: str = "") -> Dict[str, Any]:
    """
    Ask to join a session with this machine's key: it grants nothing until
    the sponsor, signed in, approves it (`approve`).

    Parameters
    ----------
    key : MachineKey
        This machine's key (`machine_key`).
    address : str
        The session, ``<AGENT_ULID>:<SESSION_ULID>``.
    client : str
        The native agent.
    label : str
        What the sponsor reads to know the machine; `machine_label` unsaid.

    Returns
    -------
    dict
        ``{request, approval_code, expires_in}``: the approval code names
        the request, and nothing else.
    """
    from .proofs import ASK, attach_assertion

    try:
        assertion = attach_assertion(key, action=ASK, session=address.upper(), client=client)
    except ValueError as refused:
        raise InvitesRefused(str(refused), 422) from None
    return await _call(
        None,
        "POST",
        "/attach/requests",
        {"assertion": assertion, "label": label or machine_label()},
    )


async def asked(token: str, approval_code: str) -> Dict[str, Any]:
    """
    What a request to join asks, read by the signed-in sponsor before approving.

    Parameters
    ----------
    token : str
        The sponsor's token.
    approval_code : str
        The code the request answered.

    Returns
    -------
    dict
        ``{session, name, client, label, fingerprint, expires_in}``.
    """
    answered = await _call(
        token, "POST", "/attach/requests/shown", {"approval_code": approval_code}
    )
    return dict(answered.get("request") or {})


async def approve(token: str, approval_code: str) -> Dict[str, Any]:
    """
    Approve a request to join, as its sponsor: the key that asked gets
    tokens for that one session from now on, until the invite ends.

    Parameters
    ----------
    token : str
        The sponsor's own token.
    approval_code : str
        The code the request answered.

    Returns
    -------
    dict
        ``{invite, agent}``.
    """
    return await _call(token, "POST", "/attach/requests/approve", {"approval_code": approval_code})


async def token(key: Any, address: str, client: str) -> Grant:
    """
    The attached token of a session this machine's key was approved for:
    five minutes, bound to the key, asked and renewed with the key alone.

    Parameters
    ----------
    key : MachineKey
        This machine's key.
    address : str
        The session.
    client : str
        The native agent.

    Returns
    -------
    Grant
        The attached token.

    Raises
    ------
    InvitesRefused
        With status `NOT_APPROVED` when nothing is approved for this key
        there, `PENDING` while a request of its own waits for its sponsor.
    """
    from .proofs import TOKEN, attach_assertion

    try:
        assertion = attach_assertion(key, action=TOKEN, session=address.upper(), client=client)
    except ValueError as refused:
        raise InvitesRefused(str(refused), 422) from None
    return Grant.of(await _call(None, "POST", "/attach/token", {"assertion": assertion}))


async def attached_agents(token: str) -> List[Dict[str, Any]]:
    """
    The person's attached agents: their own agents.

    Parameters
    ----------
    token : str
        The person's token.

    Returns
    -------
    list of dict
        Each ``{uid, name, emoji, client, …}``.
    """
    answered = await _call(token, "GET", "/attached")
    return [dict(one) for one in answered.get("agents") or []]


async def set_attached(
    token: str, client: str, *, name: str = "", emoji: str = ""
) -> Dict[str, Any]:
    """
    Make, or rename, the person's attached agent of one client.

    Parameters
    ----------
    token : str
        The person's token.
    client : str
        One of `mentions.contract.CLIENTS`.
    name : str
        Its name; ``""`` keeps ai-agents' default.
    emoji : str
        Its emoji.

    Returns
    -------
    dict
        The attached agent.
    """
    if client not in CLIENTS:
        raise InvitesRefused(f"The client is one of {', '.join(CLIENTS)}.", 422)
    answered = await _call(token, "PUT", f"/attached/{client}", {"name": name, "emoji": emoji})
    return dict(answered.get("agent") or {})


async def remove_attached(token: str, uid: str) -> None:
    """
    Remove one of the person's attached agents, and every invite it joined with.

    Parameters
    ----------
    token : str
        The person's token.
    uid : str
        The attached agent's ULID.
    """
    await _call(token, "DELETE", f"/attached/{uid.upper()}")


# --- what is pasted into a person's own agent -------------------------------------------


#: How TOML writes the characters a basic string may not hold as they are.
_TOML_SHORT = {
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
    '"': '\\"',
    "\\": "\\\\",
}


def toml_string(text: str) -> str:
    """
    Write a text as a TOML basic string, which reads back as the text.

    A quote and a backslash are escaped, a control character is written
    ``\\uXXXX`` (or its short form), and every other character as it is:
    TOML holds any character, and has no escape in two halves, which is how
    JSON writes one past U+FFFF.

    Parameters
    ----------
    text : str
        The text: a program's path, an argument.

    Returns
    -------
    str
        The string, quoted.

    Raises
    ------
    ValueError
        The text holds half a character (a lone surrogate), which no TOML
        document can.
    """
    written = []
    for character in text:
        point = ord(character)
        if character in _TOML_SHORT:
            written.append(_TOML_SHORT[character])
        elif point < 0x20 or point == 0x7F:
            written.append(f"\\u{point:04X}")
        elif 0xD800 <= point <= 0xDFFF:
            raise ValueError("A text with half a character in it is no TOML string.")
        else:
            written.append(character)
    return f'"{"".join(written)}"'


def attach_args(address: str, client: str) -> List[str]:
    """What follows ``agent`` to start the bridge: an address and a client, no secret."""
    return ["sessions", "attach", address.upper(), "--client", client]


def client_configs(address: str, client: str, program: str = "agent") -> Dict[str, str]:
    """
    The paste-ready configs that start the bridge in a person's own agent.
    They hold the session's address and nothing secret: the bridge joins
    with the key of the machine it runs on, once its sponsor approved it.

    Parameters
    ----------
    address : str
        The session, ``<AGENT_ULID>:<SESSION_ULID>``.
    client : str
        The agent invited.
    program : str
        The ``agent`` program, as it is run on the sponsor's machine.

    Returns
    -------
    dict
        By title, the text to paste: the Claude Code command and its channel
        start, the Codex ``config.toml`` block, the VS Code ``mcp.json``
        entry, the OpenCode ``opencode.json`` entry (a local server under
        ``mcp.servers``, its command and arguments in one list) and the
        Cursor ``mcp.json`` entry (under ``mcpServers``); the client's own
        first.
    """
    claude = (
        f"claude mcp add --scope user --transport stdio {SERVER_NAME} -- "
        f"{program} {' '.join(attach_args(address, 'claude-code'))}\n"
        "# Mentions pushed into the open session (Claude Code channels, research preview):\n"
        f"claude --dangerously-load-development-channels server:{SERVER_NAME}"
    )
    codex = (
        f"# ~/.codex/config.toml\n[mcp_servers.{SERVER_NAME.replace('-', '_')}]\n"
        f"command = {toml_string(program)}\n"
        f"args = [{', '.join(toml_string(arg) for arg in attach_args(address, 'codex'))}]\n"
        "tool_timeout_sec = 120"
    )
    vscode = json.dumps(
        {
            "servers": {
                SERVER_NAME: {
                    "type": "stdio",
                    "command": program,
                    "args": attach_args(address, "copilot"),
                }
            }
        },
        indent=2,
    )
    opencode = json.dumps(
        {
            "$schema": "https://opencode.ai/config.json",
            "mcp": {
                "servers": {
                    SERVER_NAME: {
                        "type": "local",
                        "command": [program, *attach_args(address, "opencode")],
                    }
                }
            },
        },
        indent=2,
    )
    cursor = json.dumps(
        {
            "mcpServers": {
                SERVER_NAME: {
                    "type": "stdio",
                    "command": program,
                    "args": attach_args(address, "cursor"),
                }
            }
        },
        indent=2,
    )
    configs = {
        "Claude Code": claude,
        "Codex (config.toml)": codex,
        "VS Code (.vscode/mcp.json)": vscode,
        "OpenCode (opencode.json)": opencode,
        "Cursor (~/.cursor/mcp.json)": cursor,
    }
    first = {
        "codex": "Codex (config.toml)",
        "copilot": "VS Code (.vscode/mcp.json)",
        "opencode": "OpenCode (opencode.json)",
        "cursor": "Cursor (~/.cursor/mcp.json)",
    }
    lead = first.get(client, "Claude Code")
    return {lead: configs[lead], **{k: v for k, v in configs.items() if k != lead}}
