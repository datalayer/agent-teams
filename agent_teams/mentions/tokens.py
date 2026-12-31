# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""What ai-agents signs for a session: the mention token, the attached token, the revocation notice.

Three short tokens, each a compact JWS signed by ai-agents with its session
key pair (EdDSA, ``kid`` ``ai-agents-session-v<N>``) and verified where it is
presented, with the public halves ai-agents publishes
(:mod:`agent_teams.mentions.verifier`):

- **the mention token** (`MentionToken`, ``typ`` ``mention+jwt``, 60 s): what
  a turn carries to the runtime of the agent it names. One agent, one
  message, one turn: the token says the hash of the whole turn as it is
  told (`turn_sha256`), so no field of it travels unsigned. Never the
  poster's own sign-in;
- **the attached token** (`AttachedToken`, ``typ`` ``attached+jwt``, 5
  minutes): what a person's own agent attached to a session presents to the runtime
  holding it. One session, read and post, bound to the key of the machine it
  runs on (``cnf.jkt``): useless without a proof by that key
  (:mod:`agent_teams.mentions.proofs`);
- **the revocation notice** (`RevocationNotice`, ``typ``
  ``revocation+jwt``, 60 s): what ai-agents tells the runtime holding a
  session when an attached agent is to be cut.

This module is the one place that says the claim names, the audiences, the
``typ`` values and the lifetimes: the signer, the verifier and every test
read them here. It imports the standard library only, so a service imports
it for the constants at no cost.

**Signing** (ai-agents): a shape says what the signer adds to the registered
claims — ``shape.TYP``, ``shape.LIFE_S``, ``token.audience``, ``token.jti``
and ``token.claims()``. **Verifying**: ``shape.from_claims(claims)`` reads
verified claims back, and refuses (`TokenRefused`) a token whose claims do
not agree with each other.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar

__all__ = [
    "AGENT_AUDIENCE",
    "ALGORITHM",
    "ATTACHED_LIFE_S",
    "ATTACHED_TYP",
    "CLIENTS",
    "ISSUER",
    "KEYS_NAME",
    "KEYS_PATH",
    "KEYS_REFETCH_S",
    "KEYS_TTL_S",
    "LEEWAY_S",
    "MAX_JTI_CHARS",
    "MAX_LEEWAY_S",
    "MAX_LIFE_S",
    "MENTION_LIFE_S",
    "MENTION_TYP",
    "REASONS",
    "REVOCATION_LIFE_S",
    "REVOCATION_TYP",
    "RUNS_AS_KINDS",
    "SCOPE_POST",
    "SCOPE_READ",
    "SESSION_AUDIENCE",
    "TURN_FORM",
    "TURN_KEY",
    "TURN_MODES",
    "AttachedToken",
    "MentionToken",
    "Poster",
    "RevocationNotice",
    "RunsAs",
    "Sponsor",
    "TokenRefused",
    "agent_audience",
    "mention_key",
    "session_audience",
    "turn_sha256",
]

# ---------------------------------------------------------------------------
# What every token of the session key pair says
# ---------------------------------------------------------------------------

#: Who signs: the ``iss`` claim.
ISSUER = "ai-agents"
#: The one algorithm: the header's ``alg``.
ALGORITHM = "EdDSA"
#: The ring's name: a ``kid`` is ``<KEYS_NAME>-v<N>``.
KEYS_NAME = "ai-agents-session"
#: Where ai-agents publishes the public halves (a JWKS), under its own base URL.
KEYS_PATH = "/api/ai-agents/v1/keys"
#: How long a verifier keeps the published keys, and the least time between
#: two reads of them whatever the reason, in seconds.
KEYS_TTL_S = 300
KEYS_REFETCH_S = 30

#: The header's ``typ``, one per kind: a token of one kind is never read as another.
MENTION_TYP = "mention+jwt"
ATTACHED_TYP = "attached+jwt"
REVOCATION_TYP = "revocation+jwt"

#: The lifetimes, ``exp - iat``, in seconds: what the signer signs for, and
#: the most the verifier accepts for that kind.
MENTION_LIFE_S = 60
ATTACHED_LIFE_S = 300
REVOCATION_LIFE_S = 60
#: The longest life any token of the ring is signed for.
MAX_LIFE_S = 900
#: The clock skew a verifier allows on ``exp`` and ``iat``, and the most it may be set to.
LEEWAY_S = 30.0
MAX_LEEWAY_S = 60.0
#: The longest ``jti``.
MAX_JTI_CHARS = 512

#: What a mention's turn id starts with, as the contract says it (``TURN_KEY``).
TURN_KEY = "team"

#: The form of the hash a mention token says of its turn (`turn_sha256`): the
#: token's ``mention.form``. A token of another form, or of none, is refused:
#: a verifier never reads a token that signs less than the whole turn.
TURN_FORM = 2
#: The modes a turn is told in.
TURN_MODES: tuple[str, ...] = ("team", "session")
#: The fields of a turn that are hashed, in the order they are hashed.
_TURN_FIELDS: tuple[str, ...] = (
    "session",
    "agent_uid",
    "message_id",
    "request_id",
    "mode",
    "context_id",
    "deadline",
    "text",
    "context",
)

#: The audiences: a mention token is for one agent, the two others for one session.
AGENT_AUDIENCE = "urn:datalayer:agent:"
SESSION_AUDIENCE = "urn:datalayer:session:"

#: What an attached agent may do in its session: the ``scope`` claim's words.
SCOPE_READ = "session:read"
SCOPE_POST = "session:post"

#: The native agent an attached agent is, and the kind of account an agent is run as.
CLIENTS: tuple[str, ...] = (
    "claude-code",
    "codex",
    "copilot",
    "opencode",
    "cursor",
    "datalayer",
    "agentcore",
    "other",
)
RUNS_AS_KINDS: tuple[str, ...] = ("user", "team", "organization")

#: Why an attached agent is cut: the notice's ``reason``.
REASONS: tuple[str, ...] = (
    "invite_revoked",
    "agent_removed",
    "key_removed",
    "sponsor_left",
    "account_suspended",
    "session_ended",
    "policy_off",
)

_ULID = r"[0-9A-HJKMNP-TV-Z]{26}"
_AGENT_UID = re.compile(_ULID)
_ADDRESS = re.compile(f"{_ULID}:{_ULID}")
_MESSAGE_ID = re.compile(r"[0-9A-Za-z_-]{1,64}")
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
_JKT = re.compile(r"[A-Za-z0-9_-]{43}")
#: What no one-line string holds: control characters, line breaks, and the
#: lone surrogates JSON reads as a string and no encoder writes.
_UNPRINTABLE = re.compile(r"[\x00-\x1f\x7f\u0085\u2028\u2029\ud800-\udfff]")
_MAX_NAME_CHARS = 200


class TokenRefused(Exception):  # noqa: N818 - a refusal, said as one
    """A token, a proof or a published key is refused.

    `reason` is one short word a caller maps to its answer (``expired``,
    ``audience``, ``replayed``…); the message is a sentence, and never holds
    a token, a key or a signature.
    """

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _refuse(message: str) -> TokenRefused:
    return TokenRefused("claims", message)


def _text(value: Any, name: str, *, empty: bool = False, limit: int = _MAX_NAME_CHARS) -> str:
    """`value`, when it is a one-line string within `limit`."""
    if not isinstance(value, str) or (not value and not empty) or len(value) > limit:
        raise _refuse(f"`{name}` is not a string of 1 to {limit} characters.")
    if _UNPRINTABLE.search(value):
        raise _refuse(f"`{name}` holds a control character, a line break or half a character.")
    return value


def _matching(value: Any, pattern: re.Pattern[str], name: str, what: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise _refuse(f"`{name}` is not {what}.")
    return value


def _named(value: Any, pattern: re.Pattern[str], name: str, what: str) -> str:
    """`value`, when it names one thing (`pattern`) or, as the empty string
    and nothing else, names none: ``None``, ``False``, ``0`` and an empty
    list are not ways to say nothing."""
    if isinstance(value, str) and not value:
        return value
    return _matching(value, pattern, name, what)


def _flag(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise _refuse(f"`{name}` is not true or false.")
    return value


def _member(claims: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    value = claims.get(name)
    if not isinstance(value, Mapping):
        raise _refuse(f"`{name}` is missing.")
    return value


def number(claims: Mapping[str, Any], name: str) -> float:
    """The claim `name`, when it is a number a clock can say: not a boolean,
    not NaN or an infinity, not an integer too long for a float.

    :raises TokenRefused: With reason ``claims``.
    """
    value = claims.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _refuse(f"`{name}` is missing or not a number.")
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        raise _refuse(f"`{name}` is missing or not a number.")
    return value


def _times(claims: Mapping[str, Any]) -> tuple[int, int]:
    return int(number(claims, "iat")), int(number(claims, "exp"))


def agent_audience(agent_uid: str) -> str:
    """The ``aud`` of a mention token: the mentioned agent's deployment."""
    return AGENT_AUDIENCE + _matching(agent_uid, _AGENT_UID, "agent_uid", "an agent's ULID")


def session_audience(session: str) -> str:
    """The ``aud`` of an attached token and of a notice: the one session,
    ``<AGENT_ULID>:<SESSION_ULID>``."""
    return SESSION_AUDIENCE + _matching(session, _ADDRESS, "session", "a session's address")


def turn_sha256(
    *,
    session: str,
    agent_uid: str,
    message_id: str,
    request_id: str,
    mode: str,
    text: str,
    context: str = "",
    context_id: str = "",
    deadline: float = 0.0,
) -> str:
    """The hash a mention token says of the turn it is signed for (form `TURN_FORM`).

    SHA-256, in hex, of these bytes: the line ``datalayer-team-turn-v2``,
    then one record per field, in this order: ``session``, ``agent_uid``,
    ``message_id``, ``request_id``, ``mode``, ``context_id``, ``deadline``,
    ``text``, ``context``. A record is the field's name, ``:``, the number
    of bytes of its value in decimal, ``:``, the value in UTF-8, and a line
    feed. The length before each value means no value can be read as the
    start of the next field.

    The values are hashed as they are told, with nothing trimmed, folded or
    normalised: ``session`` and ``agent_uid`` in upper case as the token
    says them, ``deadline`` as the whole milliseconds of its epoch seconds
    in decimal (``0`` for none), ``context`` and ``context_id`` empty when
    the turn has none. The runtime runs a turn only when what it was told
    hashes to what the token says.

    :raises TokenRefused: With reason ``claims``: a value that is no text
        (or holds half a character, and so has no bytes), a mode that is
        none of `TURN_MODES`, a deadline that is no time.
    """
    if mode not in TURN_MODES:
        raise _refuse(f"`mode` is one of {', '.join(TURN_MODES)}.")
    if isinstance(deadline, bool) or not isinstance(deadline, (int, float)):
        raise _refuse("`deadline` is not a time in epoch seconds.")
    if not math.isfinite(deadline) or deadline < 0:
        raise _refuse("`deadline` is not a time in epoch seconds.")
    said = {
        "session": session,
        "agent_uid": agent_uid,
        "message_id": message_id,
        "request_id": request_id,
        "mode": mode,
        "context_id": context_id,
        "deadline": str(round(deadline * 1000)),
        "text": text,
        "context": context,
    }
    hashed = hashlib.sha256(f"datalayer-team-turn-v{TURN_FORM}\n".encode())
    for name in _TURN_FIELDS:
        value = said[name]
        if not isinstance(value, str):
            raise _refuse(f"`{name}` is not a text.")
        try:
            encoded = value.encode("utf-8")
        except UnicodeEncodeError:
            raise _refuse(f"`{name}` holds half a character.") from None
        hashed.update(f"{name}:{len(encoded)}:".encode())
        hashed.update(encoded)
        hashed.update(b"\n")
    return hashed.hexdigest()


def mention_key(session: str, message_id: str, agent_uid: str) -> str:
    """The ``jti`` of a mention token, one per (session, message, agent): the
    id of the mention's turn, ``team:<session>:<message id>:<agent uid>``
    (the contract's ``turn_key``). Presented twice, it is a replay."""
    return f"{TURN_KEY}:{session}:{message_id}:{agent_uid}"


def _aud(claims: Mapping[str, Any], prefix: str) -> str:
    audience = claims.get("aud")
    if not isinstance(audience, str) or not audience.startswith(prefix):
        raise _refuse("`aud` is not of this kind of token.")
    return audience[len(prefix) :]


# ---------------------------------------------------------------------------
# The people and accounts a token names
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Poster:
    """The person who posted a mention."""

    uid: str
    name: str
    handle: str

    def __post_init__(self) -> None:
        _text(self.uid, "poster.uid", limit=128)
        _text(self.name, "poster.name")
        _text(self.handle, "poster.handle", empty=True)


@dataclass(frozen=True, slots=True)
class Sponsor:
    """The person an attached agent is the agent of."""

    uid: str
    name: str

    def __post_init__(self) -> None:
        _text(self.uid, "sponsor.uid", limit=128)
        _text(self.name, "sponsor.name")


@dataclass(frozen=True, slots=True)
class RunsAs:
    """The account an agent is run as: its policy and its bill."""

    kind: str
    handle: str

    def __post_init__(self) -> None:
        if self.kind not in RUNS_AS_KINDS:
            raise _refuse(f"`runs_as.kind` is one of {', '.join(RUNS_AS_KINDS)}.")
        _text(self.handle, "runs_as.handle")


# ---------------------------------------------------------------------------
# The mention token
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MentionToken:
    """What a mention carries to the mentioned agent's runtime.

    ====================  ====================================================
    Claim                 Says
    ====================  ====================================================
    ``aud``               ``urn:datalayer:agent:<agent_uid>``
    ``sub``               the poster's uid
    ``poster``            ``{uid, name, handle}``
    ``mention``           ``{session, message_id, agent_uid, form, turn_sha256}``
    ``runs_as``           the handle of the account the session's agent is run as
    ``verified``          whether ai-agents checked that the poster writes in the session
    ``jti``               the turn's id, ``team:<session>:<message_id>:<agent_uid>``
    ====================  ====================================================

    ``mention.form`` is `TURN_FORM` and ``mention.turn_sha256`` the hash of
    the whole turn (`turn_sha256`): its text, its context, the request it
    answers, its mode, its session, the session to continue and its
    deadline. A token that says another form, none, or the hash of a text
    alone is refused when it is read: nothing is run on a field no token
    signed.
    """

    TYP: ClassVar[str] = MENTION_TYP
    LIFE_S: ClassVar[int] = MENTION_LIFE_S

    #: The agent mentioned: the token is for its deployment and no other.
    agent_uid: str
    #: The session it is mentioned in, ``<AGENT_ULID>:<SESSION_ULID>``.
    session: str
    #: The message that names it.
    message_id: str
    #: The hash of the whole turn it is told as (`turn_sha256`).
    turn_sha256: str
    poster: Poster
    runs_as: str
    verified: bool
    #: The form of that hash: `TURN_FORM`, and no other.
    form: int = TURN_FORM
    #: Epoch seconds, read from a verified token; 0 on one not signed yet.
    issued_at: int = 0
    expires_at: int = 0

    def __post_init__(self) -> None:
        _matching(self.agent_uid, _AGENT_UID, "mention.agent_uid", "an agent's ULID")
        _matching(self.session, _ADDRESS, "mention.session", "a session's address")
        _matching(self.message_id, _MESSAGE_ID, "mention.message_id", "a message id")
        _matching(self.turn_sha256, _SHA256_HEX, "mention.turn_sha256", "a SHA-256 in hex")
        if isinstance(self.form, bool) or self.form != TURN_FORM or not isinstance(self.form, int):
            raise _refuse(
                f"`mention.form` is not {TURN_FORM}: the token does not sign the whole turn."
            )
        if not isinstance(self.poster, Poster):
            raise _refuse("`poster` is missing.")
        _text(self.runs_as, "runs_as")
        _flag(self.verified, "verified")

    @property
    def audience(self) -> str:
        return agent_audience(self.agent_uid)

    @property
    def jti(self) -> str:
        return mention_key(self.session, self.message_id, self.agent_uid)

    def signs(
        self,
        *,
        request_id: str,
        mode: str,
        text: str,
        context: str = "",
        context_id: str = "",
        deadline: float = 0.0,
    ) -> bool:
        """Whether this is the turn the token was signed for: every field of it.

        The session, the agent and the message are the token's own; the
        rest is what the turn was told with. What cannot be hashed (a value
        that is no text, a mode that is none, a deadline that is no time)
        is not the turn: nothing is raised.
        """
        try:
            told = turn_sha256(
                session=self.session,
                agent_uid=self.agent_uid,
                message_id=self.message_id,
                request_id=request_id,
                mode=mode,
                text=text,
                context=context,
                context_id=context_id,
                deadline=deadline,
            )
        except TokenRefused:
            return False
        return hmac.compare_digest(told, self.turn_sha256)

    def claims(self) -> dict[str, Any]:
        """What the signer adds to ``iss``, ``aud``, ``iat``, ``exp`` and ``jti``."""
        return {
            "sub": self.poster.uid,
            "poster": {
                "uid": self.poster.uid,
                "name": self.poster.name,
                "handle": self.poster.handle,
            },
            "mention": {
                "session": self.session,
                "message_id": self.message_id,
                "agent_uid": self.agent_uid,
                "form": self.form,
                "turn_sha256": self.turn_sha256,
            },
            "runs_as": self.runs_as,
            "verified": self.verified,
        }

    @classmethod
    def from_claims(cls, claims: Mapping[str, Any]) -> MentionToken:
        """Read verified claims.

        :raises TokenRefused: A claim missing or of the wrong kind, or claims
            that disagree (``aud`` and the agent, ``sub`` and the poster,
            ``jti`` and the mention).
        """
        poster, mention = _member(claims, "poster"), _member(claims, "mention")
        issued_at, expires_at = _times(claims)
        token = cls(
            agent_uid=mention.get("agent_uid"),  # type: ignore[arg-type]
            session=mention.get("session"),  # type: ignore[arg-type]
            message_id=mention.get("message_id"),  # type: ignore[arg-type]
            turn_sha256=mention.get("turn_sha256"),  # type: ignore[arg-type]
            form=mention.get("form"),  # type: ignore[arg-type]
            poster=Poster(poster.get("uid"), poster.get("name"), poster.get("handle")),  # type: ignore[arg-type]
            runs_as=claims.get("runs_as"),  # type: ignore[arg-type]
            verified=claims.get("verified"),  # type: ignore[arg-type]
            issued_at=issued_at,
            expires_at=expires_at,
        )
        if _aud(claims, AGENT_AUDIENCE) != token.agent_uid:
            raise _refuse("`aud` is not the agent the mention names.")
        if claims.get("sub") != token.poster.uid:
            raise _refuse("`sub` is not the poster.")
        if claims.get("jti") != token.jti:
            raise _refuse("`jti` is not the mention's key.")
        return token


# ---------------------------------------------------------------------------
# The attached token
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AttachedToken:
    """What an attached agent presents to the runtime holding its session.

    ====================  ====================================================
    Claim                 Says
    ====================  ====================================================
    ``aud``               ``urn:datalayer:session:<session>``
    ``sub``               the attached agent's uid
    ``scope``             ``session:read session:post`` (or ``session:read``)
    ``cnf``               ``{jkt}``: the thumbprint of the machine key
    ``attached``          ``{invite, client, name, emoji, sponsor: {uid, name},
                          runs_as: {kind, handle}, own_account, invite_expires}``
    ``jti``               this token's own id
    ====================  ====================================================
    """

    TYP: ClassVar[str] = ATTACHED_TYP
    LIFE_S: ClassVar[int] = ATTACHED_LIFE_S

    #: The one session, ``<AGENT_ULID>:<SESSION_ULID>``.
    session: str
    #: The attached agent.
    agent_uid: str
    #: The thumbprint of the machine key the token is bound to (RFC 7638).
    jkt: str
    #: The invite it stands on.
    invite: str
    client: str
    name: str
    emoji: str
    sponsor: Sponsor
    #: The account the attached agent is run as: its sponsor's.
    runs_as: RunsAs
    #: Whether the session's agent is run as the sponsor's own account.
    own_account: bool
    #: When the invite ends (ISO 8601, UTC).
    invite_expires: str
    #: What it may do: read, or read and post.
    scope: tuple[str, ...] = (SCOPE_READ, SCOPE_POST)
    #: Read from a verified token; empty and 0 on one not signed yet.
    jti: str = ""
    issued_at: int = 0
    expires_at: int = 0

    def __post_init__(self) -> None:
        _matching(self.session, _ADDRESS, "session", "a session's address")
        _matching(self.agent_uid, _AGENT_UID, "sub", "an attached agent's ULID")
        _matching(self.jkt, _JKT, "cnf.jkt", "a key thumbprint")
        _text(self.invite, "attached.invite", limit=128)
        if self.client not in CLIENTS:
            raise _refuse(f"`attached.client` is one of {', '.join(CLIENTS)}.")
        _text(self.name, "attached.name")
        _text(self.emoji, "attached.emoji", empty=True, limit=16)
        if not isinstance(self.sponsor, Sponsor) or not isinstance(self.runs_as, RunsAs):
            raise _refuse("`attached.sponsor` or `attached.runs_as` is missing.")
        _flag(self.own_account, "attached.own_account")
        _text(self.invite_expires, "attached.invite_expires", limit=40)
        if self.scope not in ((SCOPE_READ,), (SCOPE_READ, SCOPE_POST)):
            raise _refuse(f"`scope` is `{SCOPE_READ}` or `{SCOPE_READ} {SCOPE_POST}`.")
        _text(self.jti, "jti", empty=True, limit=MAX_JTI_CHARS)

    @property
    def audience(self) -> str:
        return session_audience(self.session)

    @property
    def may_post(self) -> bool:
        return SCOPE_POST in self.scope

    def claims(self) -> dict[str, Any]:
        """What the signer adds to ``iss``, ``aud``, ``iat``, ``exp`` and ``jti``."""
        return {
            "sub": self.agent_uid,
            "scope": " ".join(self.scope),
            "cnf": {"jkt": self.jkt},
            "attached": {
                "invite": self.invite,
                "client": self.client,
                "name": self.name,
                "emoji": self.emoji,
                "sponsor": {"uid": self.sponsor.uid, "name": self.sponsor.name},
                "runs_as": {"kind": self.runs_as.kind, "handle": self.runs_as.handle},
                "own_account": self.own_account,
                "invite_expires": self.invite_expires,
            },
        }

    def grant(self) -> dict[str, Any]:
        """The attached agent as the contract's ``AttachedGrant`` says it:
        what the runtime stamps its posts from, with no call to anybody."""
        return {
            "agent_uid": self.agent_uid,
            "name": self.name,
            "emoji": self.emoji,
            "client": self.client,
            "sponsor": {"uid": self.sponsor.uid, "name": self.sponsor.name},
            "runs_as": {"kind": self.runs_as.kind, "handle": self.runs_as.handle},
            "session": self.session,
            "invite_uid": self.invite,
            "expires": self.invite_expires,
        }

    @classmethod
    def from_claims(cls, claims: Mapping[str, Any]) -> AttachedToken:
        """Read verified claims.

        :raises TokenRefused: A claim missing or of the wrong kind.
        """
        attached = _member(claims, "attached")
        sponsor, runs_as = _member(attached, "sponsor"), _member(attached, "runs_as")
        scope = claims.get("scope")
        if not isinstance(scope, str):
            raise _refuse("`scope` is missing.")
        issued_at, expires_at = _times(claims)
        return cls(
            session=_aud(claims, SESSION_AUDIENCE),
            agent_uid=claims.get("sub"),  # type: ignore[arg-type]
            jkt=_member(claims, "cnf").get("jkt"),  # type: ignore[arg-type]
            invite=attached.get("invite"),  # type: ignore[arg-type]
            client=attached.get("client"),  # type: ignore[arg-type]
            name=attached.get("name"),  # type: ignore[arg-type]
            emoji=attached.get("emoji"),  # type: ignore[arg-type]
            sponsor=Sponsor(sponsor.get("uid"), sponsor.get("name")),  # type: ignore[arg-type]
            runs_as=RunsAs(runs_as.get("kind"), runs_as.get("handle")),  # type: ignore[arg-type]
            own_account=attached.get("own_account"),  # type: ignore[arg-type]
            invite_expires=attached.get("invite_expires"),  # type: ignore[arg-type]
            scope=tuple(scope.split(" ")),
            jti=claims.get("jti"),  # type: ignore[arg-type]
            issued_at=issued_at,
            expires_at=expires_at,
        )


# ---------------------------------------------------------------------------
# The revocation notice
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RevocationNotice:
    """What ai-agents tells the runtime holding a session: cut these attached agents.

    ====================  ====================================================
    Claim                 Says
    ====================  ====================================================
    ``aud``               ``urn:datalayer:session:<session>``
    ``reason``            one of `REASONS`
    ``invite``            the invite that stands no more, when one is named
    ``agent``             the attached agent to cut, when one is named
    ``jkt``               the machine key removed, when one is named
    ``jti``               this notice's own id
    ====================  ====================================================

    What it names is what is cut: an invite, an attached agent, a machine
    key, or any of them together. A notice that names none cuts every
    attached agent of the session, and only two reasons may say that: the
    session ended, or the policy was turned off.
    """

    TYP: ClassVar[str] = REVOCATION_TYP
    LIFE_S: ClassVar[int] = REVOCATION_LIFE_S
    WHOLE_SESSION: ClassVar[tuple[str, ...]] = ("session_ended", "policy_off")

    session: str
    reason: str
    invite: str = ""
    agent_uid: str = ""
    jkt: str = ""
    jti: str = ""
    issued_at: int = 0
    expires_at: int = 0

    def __post_init__(self) -> None:
        _matching(self.session, _ADDRESS, "session", "a session's address")
        if self.reason not in REASONS:
            raise _refuse(f"`reason` is one of {', '.join(REASONS)}.")
        _text(self.invite, "invite", empty=True, limit=128)
        _named(self.agent_uid, _AGENT_UID, "agent", "an attached agent's ULID")
        _named(self.jkt, _JKT, "jkt", "a key thumbprint")
        _text(self.jti, "jti", empty=True, limit=MAX_JTI_CHARS)
        if (
            not (self.invite or self.agent_uid or self.jkt)
            and self.reason not in self.WHOLE_SESSION
        ):
            raise _refuse(f"A notice for `{self.reason}` names an invite, an agent or a key.")

    @property
    def audience(self) -> str:
        return session_audience(self.session)

    @property
    def whole_session(self) -> bool:
        """Whether every attached agent of the session is cut."""
        return not (self.invite or self.agent_uid or self.jkt)

    def cuts(self, token: AttachedToken) -> bool:
        """Whether this notice cuts the attached agent holding `token`."""
        if token.session != self.session:
            return False
        return self.whole_session or (
            (bool(self.invite) and self.invite == token.invite)
            or (bool(self.agent_uid) and self.agent_uid == token.agent_uid)
            or (bool(self.jkt) and self.jkt == token.jkt)
        )

    def claims(self) -> dict[str, Any]:
        """What the signer adds to ``iss``, ``aud``, ``iat``, ``exp`` and ``jti``."""
        named = {"invite": self.invite, "agent": self.agent_uid, "jkt": self.jkt}
        return {"reason": self.reason, **{name: value for name, value in named.items() if value}}

    @classmethod
    def from_claims(cls, claims: Mapping[str, Any]) -> RevocationNotice:
        """Read verified claims.

        :raises TokenRefused: A claim missing or of the wrong kind.
        """
        issued_at, expires_at = _times(claims)
        return cls(
            session=_aud(claims, SESSION_AUDIENCE),
            reason=claims.get("reason"),  # type: ignore[arg-type]
            invite=claims.get("invite", ""),
            agent_uid=claims.get("agent", ""),
            jkt=claims.get("jkt", ""),
            jti=claims.get("jti"),  # type: ignore[arg-type]
            issued_at=issued_at,
            expires_at=expires_at,
        )
