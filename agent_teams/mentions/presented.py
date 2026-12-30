# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""An attached token presented to the runtime holding its session, checked there.

An attached agent presents its token (`tokens.AttachedToken`) with a proof
by the machine key the token is bound to (`proofs`):

- **on an HTTP call** (`http`): ``Authorization: DPoP <token>`` and the
  proof in the ``DPoP`` header, for that method and that route;
- **on the session's socket** (`hello`, `joined`): the hello's credential is
  the token and the proof joined by `SEPARATOR`, the proof over the nonce
  the runtime sent on that connection (`proofs.new_nonce`). A renewed token
  is said the same way on the open socket (`RENEW_FRAME`, `renewed_of`).

Each check is local: the signature of the token against ai-agents'
published keys, held by this process (`published_keys`: one read every
`tokens.KEYS_TTL_S`, never one per call), its audience (the one session),
its life, then the proof (the token's key, the token's hash, its age) and
whether that proof was seen before (`proofs.ReplaySet`). No call to
ai-agents or to anybody per read, post or frame. Whatever fails, the answer
is `PresentedRefused`: a status and one sentence. With no keys to read,
every attached token is refused.
"""

from __future__ import annotations

import json
from typing import Any

from .host import NoSessionKeys, session_keys_url
from .proofs import ReplaySet, verify_hello_proof, verify_http_proof
from .tokens import AttachedToken, TokenRefused, session_audience
from .verifier import PublishedKeys, verify_async

__all__ = [
    "RENEW_FRAME",
    "SCHEME",
    "SEPARATOR",
    "PresentedRefused",
    "forget",
    "hello",
    "http",
    "is_joined",
    "joined",
    "published_keys",
    "renew_frame",
    "renewed_of",
]

#: The ``Authorization`` scheme of an attached token, and the header of its proof.
SCHEME = "dpop"
PROOF_HEADER = "dpop"
#: What joins the token and its proof in a socket hello's credential: a
#: character no compact JWS holds.
SEPARATOR = "~"
#: The frame a bridge says a renewed token with, on the socket it holds.
RENEW_FRAME = "renew"

#: Said for every token presented with no proof, or as a bearer.
NEEDS_PROOF = (
    "An attached token is presented with a proof by its machine key "
    "(`Authorization: DPoP`): run `agent sessions attach` from a current release."
)

#: ai-agents' published keys, per URL, and the proofs seen lately: one of each per process.
_KEYS: dict[str, PublishedKeys] = {}
_SEEN: list[ReplaySet] = []


class PresentedRefused(Exception):  # noqa: N818 - a refusal, said as one
    """An attached token or its proof refused: an HTTP status and one sentence."""

    def __init__(self, status: int, sentence: str, reason: str = "") -> None:
        super().__init__(sentence)
        self.status = status
        self.sentence = sentence
        self.reason = reason


def forget() -> None:
    """Forget the keys held and the proofs seen (a test)."""
    _KEYS.clear()
    _SEEN.clear()


def published_keys() -> PublishedKeys:
    """ai-agents' published session keys, as this process holds them.

    :raises NoSessionKeys: The runtime was not told where they are published.
    """
    url = session_keys_url()
    keys = _KEYS.get(url)
    if keys is None:
        keys = _KEYS[url] = PublishedKeys(url)
    return keys


def _seen() -> ReplaySet:
    if not _SEEN:
        _SEEN.append(ReplaySet())
    return _SEEN[0]


def is_joined(credential: Any) -> bool:
    """Whether a socket hello's credential is an attached token with its proof."""
    return isinstance(credential, str) and SEPARATOR in credential


def joined(token: str, proof: str) -> str:
    """A token and its proof, as one socket credential."""
    return f"{token}{SEPARATOR}{proof}"


def renew_frame(token: str, proof: str) -> str:
    """The frame that says a renewed token on the socket a bridge holds."""
    return json.dumps({"t": RENEW_FRAME, "token": joined(token, proof)})


def renewed_of(text: str) -> str | None:
    """The credential a frame renews with, or ``None`` for any other frame.

    :raises ValueError: A renewal that says no credential.
    """
    if f'"{RENEW_FRAME}"' not in text:
        return None
    try:
        frame = json.loads(text)
    except ValueError:
        return None
    if not isinstance(frame, dict) or frame.get("t") != RENEW_FRAME:
        return None
    credential = frame.get("token")
    if not is_joined(credential):
        raise ValueError("A renewal says the new token and its proof.")
    return str(credential)


async def _token(token: str, session: str) -> AttachedToken:
    try:
        keys = published_keys()
    except NoSessionKeys:
        raise PresentedRefused(
            503,
            "This runtime was not told where ai-agents publishes its session keys: "
            "no attached agent is let in.",
            "keys",
        ) from None
    try:
        return await verify_async(
            token, AttachedToken, keys=keys, audience=session_audience(session.upper())
        )
    except TokenRefused as refused:
        if refused.reason == "audience":
            raise PresentedRefused(
                403, "The attached token is for another session.", refused.reason
            ) from None
        if refused.reason == "expired":
            raise PresentedRefused(
                401,
                "The attached token has expired: the bridge renews it while it is attached.",
                refused.reason,
            ) from None
        raise PresentedRefused(
            401, f"The attached token is refused: {refused}", refused.reason
        ) from None


def _once(replay_key: str) -> None:
    try:
        if _seen().seen(replay_key):
            raise PresentedRefused(
                401, "This proof was presented already: each call signs a new one.", "replayed"
            )
    except TokenRefused as busy:
        raise PresentedRefused(429, str(busy), busy.reason) from None


async def http(
    authorization: str | None, proof: str | None, *, method: str, path: str, session: str
) -> AttachedToken:
    """The attached token an HTTP call presents, verified for one session
    and with its proof for this method and this route.

    Parameters
    ----------
    authorization, proof : str or None
        The ``Authorization`` and ``DPoP`` headers.
    method, path : str
        The call as the runtime received it.
    session : str
        The session the route is of, ``<AGENT_ULID>:<SESSION_ULID>``.

    :raises PresentedRefused: Every refusal.
    """
    scheme, _, token = (authorization or "").partition(" ")
    token = token.strip()
    if scheme.lower() != SCHEME or not token or not proof:
        raise PresentedRefused(401, NEEDS_PROOF, "proof")
    attached = await _token(token, session)
    try:
        verified = verify_http_proof(proof, method=method, path=path, token=token, jkt=attached.jkt)
    except (TokenRefused, ValueError) as refused:
        raise PresentedRefused(
            401,
            f"The proof presented with the attached token is refused: {refused}",
            getattr(refused, "reason", "proof"),
        ) from None
    _once(verified.replay_key)
    return attached


async def hello(credential: str, *, nonce: str, session: str) -> tuple[AttachedToken, str]:
    """The attached token a socket's hello (or a renewal on it) presents,
    verified for one session and with its proof over the nonce this runtime
    sent on that connection; with it, the token as presented.

    :raises PresentedRefused: Every refusal; with no nonce asked, the hello is refused.
    """
    token, _, proof = str(credential).partition(SEPARATOR)
    if not token or not proof or not nonce:
        raise PresentedRefused(
            401,
            "An attached agent's hello says its token and a proof over the socket's nonce.",
            "proof",
        )
    attached = await _token(token, session)
    try:
        verified = verify_hello_proof(proof, nonce=nonce, token=token, jkt=attached.jkt)
    except (TokenRefused, ValueError) as refused:
        raise PresentedRefused(
            401,
            f"The proof presented with the attached token is refused: {refused}",
            getattr(refused, "reason", "proof"),
        ) from None
    _once(verified.replay_key)
    return attached, token
