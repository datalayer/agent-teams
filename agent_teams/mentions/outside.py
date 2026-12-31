# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A mention sent to an agent that runs outside Datalayer, over A2A.

An outside agent (one deployed on AWS Bedrock AgentCore, or any agent that
answers A2A at an address of its own) is mentioned in a session as any
agent is (``reach: "a2a"``). ai-agents relays the mention to its A2A
address and what it answers is posted in the session as that agent. This
module is the client of that call, and nothing else: who may be mentioned,
the claim and the post are the relay's.

**What is sent.** One JSON-RPC call, ``message/send`` (A2A 0.3) or
``SendMessage`` (A2A 1.0, with the ``A2A-Version`` header), built by
`outside_call`: the mention quoted as text, the Team Sessions extension
activated (the ``A2A-Extensions`` header and the message's ``extensions``)
and the mention said in ``metadata[EXTENSION_URI]``. **No mention token is
in it**: that token is for a Datalayer runtime, which verifies it; an
outside host is sent no credential of Datalayer's but the one its owner
chose for it, which the relay adds as a header.

**What is read.** A task or a message (`answer_of`): the text of the
task's artifacts, or of the message. A task still at work is asked again
(``tasks/get``, ``GetTask``) until it ends or the time given is over
(`ask`). The answer is text and only text, cut to `MAX_ANSWER_CHARS`: it is
data from another party, posted quoted by the runtime that holds the
session, never instructions.

**Where it is sent** (`pinned`). An address is ``https`` and names a host
whose every address is public: a private, loopback, link-local, shared or
reserved address is refused, so is a name that resolves to one. The call
is made to the address that was checked (the name is sent as the ``Host``
header and for TLS), so a name cannot answer one address to the check and
another to the call. A redirect is never followed, and no connection is kept
between two calls (`client`): a connection is verified for one host, and an
address may be shared by many. What is read is bounded
(`MAX_CARD_BYTES`, `MAX_ANSWER_BYTES`) and so is the time (`CARD_SECONDS`,
the seconds `ask` is given).

**The card** (`read_card`, `card_of`): read once, when the agent is
registered; it says the agent's name, its A2A address (on the card's own
host) and the version it speaks. A mention reads no card.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import SplitResult, urlsplit

from .contract import EXTENSION_URI, EXTENSIONS_HEADER, TURN_TEXT_CHARS

__all__ = [
    "CARD_SECONDS",
    "CARD_SUFFIX",
    "MAX_ANSWER_BYTES",
    "MAX_ANSWER_CHARS",
    "MAX_CARD_BYTES",
    "VERSIONS",
    "VERSION_HEADER",
    "OutsideAnswer",
    "OutsideCall",
    "OutsideCard",
    "OutsideRefused",
    "Pinned",
    "answer_of",
    "ask",
    "card_of",
    "checked",
    "client",
    "outside_call",
    "pinned",
    "read_card",
    "use_resolver",
]

#: The A2A versions a mention is sent in, the oldest first.
VERSIONS: Tuple[str, ...] = ("0.3", "1.0")
#: The header an A2A 1.0 call says its version in.
VERSION_HEADER = "A2A-Version"
#: Where an agent's card is, at the end of its URL's path.
CARD_SUFFIX = "/.well-known/agent-card.json"

#: The most a card may weigh, and how long it is given to come.
MAX_CARD_BYTES = 262_144
CARD_SECONDS = 10.0
#: The most one answer of an outside agent may weigh on the wire.
MAX_ANSWER_BYTES = 1_048_576
#: The longest answer kept of an outside agent.
MAX_ANSWER_CHARS = 8000
#: The longest text a mention is sent with (`contract.TURN_TEXT_CHARS`). An
#: agent of another account is sent the mention's text and nothing else: no
#: context of the session crosses accounts, so there is no field for one here.
MAX_TEXT = TURN_TEXT_CHARS
#: How long between two reads of a task still at work: the first, and the longest.
POLL_FIRST_S = 1.0
POLL_MOST_S = 5.0

_METHODS: Dict[str, Tuple[str, str]] = {
    "0.3": ("message/send", "tasks/get"),
    "1.0": ("SendMessage", "GetTask"),
}
#: The states a task has ended in, and the ones it is still at work in.
_ENDED = ("completed", "failed", "canceled", "rejected")
_AT_WORK = ("submitted", "working")
#: Addresses that carry an IPv4 address inside an IPv6 one: read as public by
#: `ipaddress`, refused here.
_WRAPPING = (
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("2002::/16"),
)

Resolver = Callable[[str, int], Awaitable[List[str]]]
_RESOLVER: Dict[str, Resolver] = {}


class OutsideRefused(Exception):
    """An outside agent not asked, or not answering, in one sentence."""


def use_resolver(resolver: Optional[Resolver]) -> None:
    """
    Say who resolves a host's addresses, in place of the system.

    Parameters
    ----------
    resolver : callable or None
        ``(host, port) -> Awaitable[list of addresses]``; ``None`` asks the
        system again.
    """
    if resolver is None:
        _RESOLVER.pop("resolver", None)
    else:
        _RESOLVER["resolver"] = resolver


async def _system(host: str, port: int) -> List[str]:
    """The addresses the system resolves a host to."""
    loop = asyncio.get_running_loop()
    try:
        found = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return []
    return list(dict.fromkeys(str(entry[4][0]) for entry in found))


def _is_public(address: str) -> bool:
    """Whether an address is one of the public internet's."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return _is_public(str(ip.ipv4_mapped))
        if any(ip in wrapping for wrapping in _WRAPPING):
            return False
    return bool(ip.is_global) and not ip.is_multicast


def checked(url: str, *, what: str = "An A2A address") -> SplitResult:
    """
    Read a URL an outside agent is at, refusing what is never called.

    Parameters
    ----------
    url : str
        The URL.
    what : str
        What it is, as the refusal names it.

    Returns
    -------
    SplitResult
        Its parts.

    Raises
    ------
    OutsideRefused
        When it is not ``https``, names no host, carries a sign-in or a
        fragment, or names an address that is not public.
    """
    said = str(url or "").strip()
    if len(said) > 2000 or any(mark in said for mark in ("\r", "\n", " ", "\\")):
        raise OutsideRefused(f"{what} is one https URL.")
    try:
        parts = urlsplit(said)
        port = parts.port
    except ValueError:
        raise OutsideRefused(f"{what} is one https URL.") from None
    if parts.scheme != "https" or not parts.hostname:
        raise OutsideRefused(f"{what} is an https URL: {said[:120]!r} is not.")
    if parts.username is not None or parts.password is not None or parts.fragment:
        raise OutsideRefused(f"{what} carries no sign-in and no fragment.")
    host = parts.hostname
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
            raise OutsideRefused(f"{what} is on the public internet: {host} is not.") from None
    else:
        if not _is_public(host):
            raise OutsideRefused(f"{what} is on the public internet: {host} is not.")
    if port == 0:
        raise OutsideRefused(f"{what} is one https URL.")
    return parts


@dataclass(frozen=True)
class Pinned:
    """A URL checked, and the one address of its host a call is made to."""

    #: The URL as it was given.
    url: str
    #: Its host, as TLS and the ``Host`` header name it.
    host: str
    #: The same URL at the address checked.
    connect: str
    #: The ``Host`` header's value.
    authority: str

    def headers(self, headers: Mapping[str, str]) -> Dict[str, str]:
        """The headers of a call to it: the caller's, and its host."""
        kept = {name: value for name, value in headers.items() if name.lower() != "host"}
        return {**kept, "Host": self.authority}

    def extensions(self) -> Dict[str, Any]:
        """What makes TLS ask for, and verify, the host's own certificate."""
        return {"sni_hostname": self.host}


async def pinned(url: str, *, what: str = "An A2A address") -> Pinned:
    """
    Check a URL and resolve its host once, to the address a call is made to.

    Parameters
    ----------
    url : str
        The URL.
    what : str
        What it is, as the refusal names it.

    Returns
    -------
    Pinned
        The URL, at a public address of its host.

    Raises
    ------
    OutsideRefused
        When `checked` refuses it, its host resolves to nothing, or any
        address it resolves to is not public.
    """
    parts = checked(url, what=what)
    host = str(parts.hostname)
    port = parts.port or 443
    resolver = _RESOLVER.get("resolver") or _system
    addresses = await resolver(host, port)
    if not addresses:
        raise OutsideRefused(f"{what} could not be found: {host} resolves to no address.")
    if not all(_is_public(address) for address in addresses):
        raise OutsideRefused(f"{what} is on the public internet: {host} is not.")
    address = addresses[0]
    literal = f"[{address}]" if ":" in address else address
    path = parts.path or "/"
    query = f"?{parts.query}" if parts.query else ""
    return Pinned(
        url=parts.geturl(),
        host=host,
        connect=f"https://{literal}:{port}{path}{query}",
        authority=host if port == 443 else f"{host}:{port}",
    )


def client(*, transport: Any = None) -> Any:
    """
    Make the client outside agents are called over.

    It follows no redirect, reads no proxy from the environment and keeps no
    connection between two calls. It sets no time on an answer: `ask` and
    `read_card` do.

    Parameters
    ----------
    transport : httpx.AsyncBaseTransport, optional
        What stands for the network (a test).

    Returns
    -------
    httpx.AsyncClient
        The client; its owner closes it.
    """
    import httpx

    return httpx.AsyncClient(
        timeout=httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0),
        limits=httpx.Limits(max_connections=100, max_keepalive_connections=0),
        follow_redirects=False,
        trust_env=False,
        transport=transport,
    )


async def _bounded(response: Any, most: int, what: str) -> bytes:
    """A response's body, refused once it weighs more than ``most``."""
    declared = str(response.headers.get("content-length") or "")
    if declared.isdigit() and int(declared) > most:
        raise OutsideRefused(f"{what} is too large (more than {most} bytes).")
    read = bytearray()
    async for chunk in response.aiter_bytes():
        read.extend(chunk)
        if len(read) > most:
            raise OutsideRefused(f"{what} is too large (more than {most} bytes).")
    return bytes(read)


def _one_line(text: Any, limit: int) -> str:
    """A text on one line, of ``limit`` characters at most."""
    return " ".join(str(text or "").split())[:limit]


def _version(said: Any) -> str:
    """A protocol version as its major and minor: ``0.3`` for ``0.3.0``."""
    numbers = str(said or "").strip().split(".")
    return ".".join(numbers[:2]) if len(numbers) >= 2 else str(said or "").strip()


@dataclass(frozen=True)
class OutsideCard:
    """What an outside agent's card says, as far as a mention needs it."""

    #: Its name, on one line.
    name: str
    #: What it does, on one line.
    description: str
    #: Its A2A address: JSON-RPC, on the card's own host.
    url: str
    #: The A2A version it is spoken to in, one of `VERSIONS`.
    version: str
    #: Whether it declares the Team Sessions extension.
    extension: bool
    #: Whether it says it asks its callers for a credential.
    secured: bool


def card_of(document: Any, card_url: str) -> OutsideCard:
    """
    Read an agent card.

    Parameters
    ----------
    document : Any
        The card, as its JSON was parsed.
    card_url : str
        Where it was read: its A2A address is on the same host.

    Returns
    -------
    OutsideCard
        Its name, its A2A address and the version it speaks.

    Raises
    ------
    OutsideRefused
        When it is no card, speaks no JSON-RPC in a version of `VERSIONS`,
        or its address is refused (`checked`) or on another host.
    """
    if not isinstance(document, dict):
        raise OutsideRefused("The agent card is a JSON object.")
    name = _one_line(document.get("name"), 80)
    if not name:
        raise OutsideRefused("The agent card says no name.")
    offered: List[Tuple[str, str]] = []
    interfaces = document.get("supportedInterfaces")
    if isinstance(interfaces, list):
        for one in interfaces:
            if not isinstance(one, dict):
                continue
            binding = str(one.get("protocolBinding") or one.get("transport") or "")
            if binding.upper() == "JSONRPC":
                offered.append((_version(one.get("protocolVersion")), str(one.get("url") or "")))
    elif str(document.get("preferredTransport") or "JSONRPC").upper() == "JSONRPC":
        offered.append((_version(document.get("protocolVersion")), str(document.get("url") or "")))
    spoken = {version: url for version, url in offered if version in VERSIONS and url}
    if not spoken:
        raise OutsideRefused(
            f"{name} is not spoken to: its card offers no JSON-RPC address in A2A "
            f"{' or '.join(VERSIONS)}."
        )
    version = max(spoken, key=VERSIONS.index)
    address = checked(spoken[version], what=f"{name}'s A2A address")
    at = checked(card_url, what="The card URL")
    if (address.hostname, address.port or 443) != (at.hostname, at.port or 443):
        raise OutsideRefused(
            f"{name}'s A2A address is on {address.hostname}, not on its card's host "
            f"({at.hostname}): it is not called."
        )
    capabilities = document.get("capabilities")
    declared = capabilities.get("extensions") if isinstance(capabilities, dict) else None
    extension = any(
        isinstance(one, dict) and one.get("uri") == EXTENSION_URI
        for one in (declared if isinstance(declared, list) else [])
    )
    return OutsideCard(
        name=name,
        description=_one_line(document.get("description"), 300),
        url=address.geturl(),
        version=version,
        extension=extension,
        secured=bool(document.get("securitySchemes") or document.get("security")),
    )


async def read_card(
    client: Any, card_url: str, *, headers: Optional[Mapping[str, str]] = None
) -> OutsideCard:
    """
    Read an outside agent's card, once, bounded.

    Parameters
    ----------
    client : httpx.AsyncClient
        The client it is read over (`client`).
    card_url : str
        The card's URL: ``https``, ending in `CARD_SUFFIX`.
    headers : Mapping, optional
        The credential the agent's owner chose for it, as headers.

    Returns
    -------
    OutsideCard
        What the card says.

    Raises
    ------
    OutsideRefused
        When the URL is refused (`pinned`), the card does not come in
        `CARD_SECONDS`, weighs more than `MAX_CARD_BYTES`, or is no card.
    """
    import httpx

    parts = checked(card_url, what="The card URL")
    if not parts.path.endswith(CARD_SUFFIX):
        raise OutsideRefused(f"The card URL ends in {CARD_SUFFIX}.")
    at = await pinned(card_url, what="The card URL")

    async def read() -> bytes:
        async with client.stream(
            "GET",
            at.connect,
            headers=at.headers({**(headers or {}), "Accept": "application/json"}),
            extensions=at.extensions(),
            follow_redirects=False,
        ) as answered:
            if answered.status_code != 200:
                raise OutsideRefused(_status_sentence("The agent card", answered.status_code))
            return await _bounded(answered, MAX_CARD_BYTES, "The agent card")

    try:
        raw = await asyncio.wait_for(read(), CARD_SECONDS)
    except asyncio.TimeoutError:
        raise OutsideRefused(
            f"The agent card did not come within {int(CARD_SECONDS)} seconds."
        ) from None
    except httpx.HTTPError as error:
        raise OutsideRefused(
            f"The agent card could not be read ({type(error).__name__})."
        ) from None
    try:
        document = json.loads(raw)
    except ValueError:
        raise OutsideRefused("The agent card is not JSON.") from None
    return card_of(document, card_url)


def _status_sentence(what: str, status: int) -> str:
    if 300 <= status < 400:
        return f"{what} answered a redirect ({status}), which is not followed."
    if status in (401, 403):
        return f"{what} asks for a credential ({status})."
    return f"{what} answered {status}."


@dataclass(frozen=True)
class OutsideCall:
    """A mention, ready to post to an outside agent's A2A address."""

    #: The A2A version it is written in.
    version: str
    #: The request's headers: the extension, the version, what is accepted. No credential.
    headers: Dict[str, str]
    #: The JSON-RPC request.
    body: Dict[str, Any]


def outside_call(
    version: str,
    *,
    text: str,
    session: str,
    message_id: str,
    poster_uid: str,
    agent_runs_as: Mapping[str, str],
    context_id: str = "",
) -> OutsideCall:
    """
    Build the A2A call that hands a mention to an outside agent.

    Parameters
    ----------
    version : str
        The A2A version the agent speaks, one of `VERSIONS`.
    text : str
        The mention as the agent is to read it (quoted).
    session : str
        The session S it is mentioned in, ``<AGENT_ULID>:<SESSION_ULID>``.
    message_id : str
        The message of S that names it.
    poster_uid : str
        The uid of the person who posted it.
    agent_runs_as : Mapping
        The account the mentioned agent is run as, ``{kind, handle}``.
    context_id : str
        The context the agent last answered this poster in from S, to
        continue; ``""`` lets the agent open one.

    Returns
    -------
    OutsideCall
        The headers and the body to post; no credential is in them.

    Raises
    ------
    ValueError
        When the version is not one of `VERSIONS`, or the text is empty or
        too long.
    """
    if version not in VERSIONS:
        raise ValueError(f"A mention is sent in A2A {' or '.join(VERSIONS)}, not {version!r}.")
    sent = text.strip()
    if not sent or len(sent) > MAX_TEXT:
        raise ValueError(f"A mention is sent as text, of 1 to {MAX_TEXT} characters.")
    v1 = version == "1.0"
    message: Dict[str, Any] = {
        "role": "ROLE_USER" if v1 else "user",
        "messageId": f"{session.upper()}:{message_id}",
        "parts": [{"text": sent} if v1 else {"kind": "text", "text": sent}],
        "extensions": [EXTENSION_URI],
        "metadata": {
            EXTENSION_URI: {
                "mentioned_in": session.upper(),
                "poster": poster_uid,
                "message_id": message_id,
                "runs_as": dict(agent_runs_as),
            }
        },
    }
    if not v1:
        message["kind"] = "message"
    if context_id:
        message["contextId"] = context_id
    configuration: Dict[str, Any] = {"acceptedOutputModes": ["text/plain"]}
    if not v1:
        # A2A 1.0 waits for the task's end unless told otherwise; 0.3 is told to.
        configuration["blocking"] = True
    headers = {
        EXTENSIONS_HEADER: EXTENSION_URI,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if v1:
        headers[VERSION_HEADER] = version
    return OutsideCall(
        version=version,
        headers=headers,
        body={
            "jsonrpc": "2.0",
            "id": message_id,
            "method": _METHODS[version][0],
            "params": {"message": message, "configuration": configuration},
        },
    )


@dataclass(frozen=True)
class OutsideAnswer:
    """What an outside agent answered a call with."""

    #: ``completed``, another state a task ended in, one it is at work in, or ``""``.
    state: str
    #: The answer's text, cut to `MAX_ANSWER_CHARS`; the reason of a task that failed.
    text: str = ""
    #: The context it answered in, to continue; ``""`` when it says none.
    context_id: str = ""
    #: The task to ask again while it is at work; ``""`` for a message.
    task_id: str = field(default="")


def _texts(parts: Any) -> List[str]:
    """The text of the text parts, and of nothing else."""
    return [
        str(part["text"])
        for part in (parts if isinstance(parts, list) else [])
        if isinstance(part, dict) and isinstance(part.get("text"), str)
    ]


def _state(said: Any) -> str:
    """A task's state as 0.3 writes it: ``completed`` for ``TASK_STATE_COMPLETED``."""
    state = str(said or "")
    if state.startswith("TASK_STATE_"):
        state = state[len("TASK_STATE_") :].lower().replace("_", "-")
    return state


def _id(said: Any) -> str:
    """An id an outside agent said, kept only when it is a short plain one."""
    value = said if isinstance(said, str) else ""
    return value if 0 < len(value) <= 128 and value.isprintable() and " " not in value else ""


def answer_of(said: Any) -> OutsideAnswer:
    """
    Read what an outside agent answered a call with, in either version.

    Parameters
    ----------
    said : Any
        The JSON-RPC answer, as its JSON was parsed.

    Returns
    -------
    OutsideAnswer
        The task's state and text, or the message's text as ``completed``.

    Raises
    ------
    OutsideRefused
        When it is a JSON-RPC error (its message, cut), or no answer at all.
    """
    if not isinstance(said, dict):
        raise OutsideRefused("it answered what is no JSON-RPC answer")
    error = said.get("error")
    if isinstance(error, dict):
        raise OutsideRefused(_one_line(error.get("message"), 200) or "it refused the mention")
    result = said.get("result")
    if not isinstance(result, dict):
        raise OutsideRefused("it answered what is no JSON-RPC answer")
    if isinstance(result.get("task"), dict):
        result = result["task"]
    elif isinstance(result.get("message"), dict):
        result = result["message"]
    if "status" not in result:
        # A message: the answer itself.
        text = "\n\n".join(text.strip() for text in _texts(result.get("parts")) if text.strip())
        return OutsideAnswer(
            state="completed",
            text=text[:MAX_ANSWER_CHARS],
            context_id=_id(result.get("contextId")),
        )
    raw_status = result.get("status")
    status: Dict[str, Any] = raw_status if isinstance(raw_status, dict) else {}
    state = _state(status.get("state"))
    texts: List[str] = []
    artifacts = result.get("artifacts")
    for artifact in artifacts if isinstance(artifacts, list) else []:
        if isinstance(artifact, dict):
            texts.extend(_texts(artifact.get("parts")))
    message = status.get("message")
    if not texts or state != "completed":
        texts = _texts(message.get("parts")) if isinstance(message, dict) else texts
    text = "\n\n".join(text.strip() for text in texts if text.strip())
    return OutsideAnswer(
        state=state,
        text=text[:MAX_ANSWER_CHARS],
        context_id=_id(result.get("contextId")),
        task_id=_id(result.get("id")),
    )


async def _post(
    client: Any, at: Pinned, headers: Mapping[str, str], body: Mapping[str, Any]
) -> OutsideAnswer:
    """One JSON-RPC call to the address checked, its answer read bounded."""
    async with client.stream(
        "POST",
        at.connect,
        json=dict(body),
        headers=at.headers(headers),
        extensions=at.extensions(),
        follow_redirects=False,
    ) as answered:
        status = int(answered.status_code)
        raw = await _bounded(answered, MAX_ANSWER_BYTES, "its answer")
    try:
        said = json.loads(raw)
    except ValueError:
        said = None
    if status >= 300:
        if isinstance(said, dict) and isinstance(said.get("error"), dict):
            answer_of(said)
        raise OutsideRefused(_status_sentence("its A2A address", status))
    return answer_of(said)


async def ask(
    client: Any,
    address: str,
    call: OutsideCall,
    *,
    seconds: float,
    headers: Optional[Mapping[str, str]] = None,
    started: Optional[Callable[[], Awaitable[None]]] = None,
) -> OutsideAnswer:
    """
    Send a mention to an outside agent and wait for its answer.

    Parameters
    ----------
    client : httpx.AsyncClient
        The client it is sent over (`client`).
    address : str
        The agent's A2A address, checked and resolved here (`pinned`).
    call : OutsideCall
        The mention (`outside_call`).
    seconds : float
        How long the agent is given in all, whatever it sends meanwhile.
    headers : Mapping, optional
        The credential the agent's owner chose for it, and what its host
        routes a call by; sent with every call of this mention.
    started : callable, optional
        Awaited once the address was checked, before anything is sent.

    Returns
    -------
    OutsideAnswer
        The answer, ``completed`` with its text.

    Raises
    ------
    OutsideRefused
        In one sentence: the address is refused, the agent could not be
        reached, refused the mention, ended otherwise than ``completed``,
        asks for more than a mention gives it, answered nothing, or did not
        answer in the time given.
    """
    import httpx

    at = await pinned(address)
    if started is not None:
        await started()
    sent = {**call.headers, **(headers or {})}
    ask_again = _METHODS[call.version][1]

    async def answered() -> OutsideAnswer:
        answer = await _post(client, at, sent, call.body)
        wait = POLL_FIRST_S
        while answer.state in _AT_WORK:
            if not answer.task_id:
                raise OutsideRefused("it is at work on a task it does not name")
            await asyncio.sleep(wait)
            wait = min(wait * 2, POLL_MOST_S)
            read = {
                "jsonrpc": "2.0",
                "id": f"{call.body['id']}-read",
                "method": ask_again,
                "params": {"id": answer.task_id},
            }
            answer = await _post(client, at, sent, read)
        return answer

    try:
        answer = await asyncio.wait_for(answered(), seconds)
    except asyncio.TimeoutError:
        raise OutsideRefused(f"it did not answer within {int(seconds)} seconds") from None
    except httpx.HTTPError as error:
        raise OutsideRefused(f"it could not be reached ({type(error).__name__})") from None
    if answer.state not in _ENDED:
        raise OutsideRefused(
            f"it asks for more than a mention gives it ({answer.state or 'no state'})"
        )
    if answer.state != "completed":
        raise OutsideRefused(
            f"its task {answer.state}" + (f": {_one_line(answer.text, 200)}" if answer.text else "")
        )
    if not answer.text:
        raise OutsideRefused("it answered no text")
    return answer
