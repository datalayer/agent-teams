# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Invites into a session and attached agents, as ai-agents keeps them.

A person's own agent (Claude Code, Codex, Copilot) joins a session
by invite: whoever may share the session invites a sponsor (themselves, or
a collaborator who writes in it), ai-agents answers a one-time code, and the
sponsor redeems it with their own credential for a short-lived attached
token (`mentions.attach`). Every call here is one request to ai-agents
(``/api/ai-agents/v1/agents/…``), signed with the person's own token:

- `invite`, `invites`, `revoke`: a session's invites;
- `redeem`, `renew`: the sponsor's attached token, `Grant`;
- `attached_agents`, `set_attached`, `remove_attached`: the sponsor's
  attached agents.

A code redeemed is remembered on this machine by its hash, with the invite
it opened (`remember`, `remembered`): an agent that starts the bridge
again with the same code renews its token instead of redeeming a spent code.
No token is kept.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from .contract import CLIENTS, INVITE_MAX_HOURS

__all__ = [
    "Grant",
    "InvitesRefused",
    "attached_agents",
    "client_configs",
    "invite",
    "invites",
    "redeem",
    "remember",
    "remembered",
    "remembered_path",
    "remove_attached",
    "renew",
    "revoke",
    "set_attached",
    "toml_string",
    "use_transport",
]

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
    token: str, method: str, path: str, body: Optional[Mapping[str, Any]] = None
) -> Dict[str, Any]:
    """One call to ai-agents, signed with the person's token: its answer, or the refusal."""
    import httpx

    from .service import AGENTS_API, ai_agents_url

    if not token:
        raise InvitesRefused(
            "Invites are made and redeemed with your own sign-in: `datalayer sign in`."
        )
    address = ai_agents_url()
    if not address:
        raise InvitesRefused(
            "Invites cannot be read: no ai-agents service is configured (DATALAYER_AI_AGENTS_URL)."
        )
    url = f"{address}{AGENTS_API}{path}"
    try:
        async with httpx.AsyncClient(timeout=20.0, transport=_TRANSPORT) as client:
            response = await client.request(
                method,
                url,
                headers={"Authorization": f"Bearer {token}"},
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
        ``{invite, code}``: the code is shown this once.
    """
    if client not in CLIENTS:
        raise InvitesRefused(f"The client is one of {', '.join(CLIENTS)}.", 422)
    if hours is not None and not 0 < hours <= INVITE_MAX_HOURS:
        raise InvitesRefused(f"An invite stands {INVITE_MAX_HOURS} hours at most.", 422)
    body: Dict[str, Any] = {"client": client, "sponsor_uid": sponsor_uid}
    if hours is not None:
        body["hours"] = hours
    answered = await _call(token, "POST", f"/sessions/{address.upper()}/invites", body)
    return {"invite": answered.get("invite") or {}, "code": answered.get("code") or ""}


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
    Revoke an invite: its code and every token made from it are refused from now on.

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
        The attached token (`ATTACHED_TOKEN_S` long).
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
        Read ai-agents' answer to a redeem or a renewal.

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


async def redeem(token: str, code: str) -> Grant:
    """
    Redeem an invite's code with the sponsor's own token, once.

    Parameters
    ----------
    token : str
        The sponsor's token.
    code : str
        The invite's code.

    Returns
    -------
    Grant
        The attached token.
    """
    return Grant.of(await _call(token, "POST", "/invites/redeem", {"code": code}))


async def renew(token: str, invite_uid: str) -> Grant:
    """
    A new attached token for an invite the sponsor redeemed, their standing read again.

    Parameters
    ----------
    token : str
        The sponsor's token.
    invite_uid : str
        The invite's ULID.

    Returns
    -------
    Grant
        The attached token.
    """
    return Grant.of(await _call(token, "POST", f"/invites/{invite_uid.upper()}/token"))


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


# --- the codes redeemed on this machine ----------------------------------------------------


def remembered_path() -> Path:
    """Where the invites redeemed on this machine are kept, by their code's hash."""
    return Path.home() / ".datalayer" / "agent-runtimes" / "attached" / "invites.json"


def _hash(code: str) -> str:
    return hashlib.sha256(code.strip().encode("utf-8")).hexdigest()


def _kept() -> Dict[str, Any]:
    try:
        kept = json.loads(remembered_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def remembered(code: str) -> str:
    """
    The invite a code opened on this machine, ``""`` for a code never redeemed here.

    Parameters
    ----------
    code : str
        The invite's code.

    Returns
    -------
    str
        The invite's ULID.
    """
    said = _kept().get(_hash(code))
    return str(said.get("invite_uid") or "") if isinstance(said, dict) else ""


def remember(code: str, grant: Grant) -> None:
    """
    Keep the invite a code opened, by the code's hash (never the code, never a token).

    Parameters
    ----------
    code : str
        The invite's code.
    grant : Grant
        What it was redeemed for.
    """
    path = remembered_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    kept = _kept()
    kept[_hash(code)] = {
        "invite_uid": str(grant.invite["uid"]),
        "session": grant.address,
        "agent_uid": str(grant.agent["uid"]),
        "expires": str(grant.invite.get("expires") or ""),
    }
    path.write_text(json.dumps(kept, indent=1), encoding="utf-8")
    os.chmod(path, 0o600)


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


def client_configs(code: str, client: str, program: str = "agent") -> Dict[str, str]:
    """
    The paste-ready configs that start the bridge in a person's own agent.

    Parameters
    ----------
    code : str
        The invite's code.
    client : str
        The agent invited.
    program : str
        The ``agent`` program, as it is run on the sponsor's machine.

    Returns
    -------
    dict
        By title, the text to paste: the Claude Code command and its channel
        start, the Codex ``config.toml`` block, the VS Code ``mcp.json``
        entry; the client's own first.
    """
    args = ["sessions", "attach", code]
    claude = (
        f"claude mcp add --scope user --transport stdio {SERVER_NAME} -- "
        f"{program} {' '.join(args)}\n"
        "# Mentions pushed into the open session (Claude Code channels, research preview):\n"
        f"claude --dangerously-load-development-channels server:{SERVER_NAME}"
    )
    codex = (
        f"# ~/.codex/config.toml\n[mcp_servers.{SERVER_NAME.replace('-', '_')}]\n"
        f"command = {toml_string(program)}\n"
        f"args = [{', '.join(toml_string(arg) for arg in args)}]\n"
        "tool_timeout_sec = 120"
    )
    vscode = json.dumps(
        {"servers": {SERVER_NAME: {"type": "stdio", "command": program, "args": args}}},
        indent=2,
    )
    configs = {
        "Claude Code": claude,
        "Codex (config.toml)": codex,
        "VS Code (.vscode/mcp.json)": vscode,
    }
    first = {"codex": "Codex (config.toml)", "copilot": "VS Code (.vscode/mcp.json)"}
    lead = first.get(client, "Claude Code")
    return {lead: configs[lead], **{k: v for k, v in configs.items() if k != lead}}
