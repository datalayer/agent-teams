# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A session token verified where it is presented: a signature check with keys already held.

`verify` reads a token ai-agents signed
(:mod:`agent_teams.mentions.tokens`) and answers its shape, or refuses it
(`TokenRefused`) in a sentence:

- the algorithm is EdDSA and nothing else: ``none``, HS256 (with the public
  key as its secret or any other), RS256 and every other one are refused
  before a key is looked up;
- a header that names a key of its own (``jwk``, ``jku``, ``x5u``, ``x5c``…)
  is refused: the key is the one ai-agents publishes for the ``kid``; so is
  one that says an extension must be understood (``crit``) or that the
  payload is not encoded (``b64``): none is read here;
- the header's ``typ`` is the shape's, exactly; ``iss`` is ai-agents;
  ``aud`` is the one string the caller says, not a list holding it;
- ``exp``, ``iat`` and ``jti`` are required; the clock skew allowed is
  bounded (`MAX_LEEWAY_S`); a life longer than the shape's is refused.

Whatever is presented, nothing but `TokenRefused` comes out: a time no clock
can say, JSON nested past the parser, a string that is half a character are
refusals like the others, and a refusal's sentence repeats nothing of the
token but a ``kid`` of the ring.

Whether a ``jti`` was seen before is the caller's to say: it knows what a
replay is for its kind.

**No call per token.** The public keys are held by ``kid`` (`PublishedKeys`):
read once, held `KEYS_TTL_S`, read again for a ``kid`` not among them, and
whatever the reason and the outcome at most once every `KEYS_REFETCH_S`. A
read that fails keeps the keys held. The read itself is bounded: the
document is streamed and left at 64 KiB, asked unpacked, given one deadline,
and a redirect is not followed. A ``kid`` that is not the ring's costs
no read. With no key at all, every token is refused.

**From a coroutine**, `verify_async`: the signature check is pure CPU (tens
of microseconds) and runs in line; the rare read of the keys is the one
blocking call, and runs in a thread (``asyncio.to_thread``), so the loop
never waits on the network.

The signature library (``cryptography``) is imported at the first
verification, not with this module.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
import threading
import time
from typing import Any, Callable, Protocol, TypeVar

from agent_teams.mentions.tokens import (
    ALGORITHM,
    ISSUER,
    KEYS_NAME,
    KEYS_REFETCH_S,
    KEYS_TTL_S,
    LEEWAY_S,
    MAX_JTI_CHARS,
    MAX_LEEWAY_S,
    TokenRefused,
    number,
)

__all__ = ["PublishedKeys", "verify", "verify_async"]

logger = logging.getLogger(__name__)

#: Header members that would name the key to verify with: never followed, so
#: refused. A proof carries its own key as ``jwk``, and nothing else of these.
_OWN_KEY_HEADER = "jwk"
_KEY_NAMING_HEADERS = (_OWN_KEY_HEADER, "jku", "x5c", "x5u", "x5t", "x5t#S256")
#: Header members that change how a JWS is read (RFC 7515 ``crit``, RFC 7797
#: ``b64``): no extension is understood here and the payload is always
#: base64url, so a header that says either is refused, whatever it says.
_EXTENSION_HEADERS = ("crit", "b64")
#: The whole read of the published keys, in seconds: one deadline from the
#: request to the document's last byte, whatever each wait on the network.
_READ_TIMEOUT_S = 5.0
#: More published versions than a rotation ever lists is not the ring's document.
_MAX_PUBLISHED_KEYS = 16
_MAX_DOCUMENT_BYTES = 65536
#: Longer than any token of the ring.
_MAX_TOKEN_CHARS = 8192
_COMPACT = re.compile(r"([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)")
_PUBLIC_KEY_BYTES = 32
_SIGNATURE_BYTES = 64

_ed25519: Any = None


def ed25519() -> Any:
    """``cryptography``'s Ed25519 module and its ``InvalidSignature``, imported once, when first needed."""
    global _ed25519
    if _ed25519 is None:
        try:
            from cryptography.exceptions import InvalidSignature
            from cryptography.hazmat.primitives.asymmetric import ed25519 as module
        except ImportError as error:
            raise ImportError(
                "Session tokens and proofs need `cryptography`: pip install 'agent-teams[mentions]'."
            ) from error
        _ed25519 = (module, InvalidSignature)
    return _ed25519


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64url(text: str) -> bytes:
    """
    :raises ValueError: Not base64url.
    """
    try:
        return base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)
    except binascii.Error as error:
        raise ValueError("not base64url") from error


def unjson(data: bytes) -> Any:
    """
    :raises ValueError: Not JSON, or JSON nested deeper than the parser goes.
    """
    try:
        return json.loads(data)
    except RecursionError:
        raise ValueError("not JSON") from None


def opened(
    token: Any, typ: str, what: str = "token", *, own_key: bool = False
) -> tuple[dict[str, Any], bytes, bytes, str]:
    """A compact JWS taken apart, nothing of it trusted yet: its header, the
    bytes that were signed, the signature, and the payload still encoded.

    Refused here, for a token and for a proof alike: anything that is not
    three base64url parts, an algorithm that is not EdDSA, another ``typ``,
    a header that names a key (but ``jwk`` with `own_key`, a proof's), that
    lists critical extensions (``crit``) or says how the payload is encoded
    (``b64``).

    :raises TokenRefused: With reason ``malformed``, ``algorithm``, ``type``
        or ``header``.
    """
    if not isinstance(token, str) or len(token) > _MAX_TOKEN_CHARS:
        raise TokenRefused("malformed", f"Not a {what}.")
    parts = _COMPACT.fullmatch(token)
    if parts is None:
        raise TokenRefused("malformed", f"Not a {what}.")
    try:
        header = unjson(unb64url(parts[1]))
        signature = unb64url(parts[3])
    except ValueError:
        raise TokenRefused("malformed", f"Not a {what}.") from None
    if not isinstance(header, dict):
        raise TokenRefused("malformed", f"Not a {what}.")
    algorithm = header.get("alg")
    if algorithm != ALGORITHM:
        # Said back only when it is a short plain word: the header is anyone's.
        said = (
            f"{algorithm!r}"
            if isinstance(algorithm, str) and algorithm.isalnum() and len(algorithm) <= 16
            else "the one it says"
        )
        raise TokenRefused("algorithm", f"Only {ALGORITHM} is accepted; {said} is refused.")
    if header.get("typ") != typ:
        raise TokenRefused("type", f"Not a {typ} {what}.")
    named = [
        name
        for name in _KEY_NAMING_HEADERS
        if name in header and not (own_key and name == _OWN_KEY_HEADER)
    ]
    if named:
        raise TokenRefused(
            "header", f"A header naming its own key ({', '.join(named)}) is refused."
        )
    extensions = [name for name in _EXTENSION_HEADERS if name in header]
    if extensions:
        raise TokenRefused(
            "header",
            f"A header saying {' and '.join(extensions)} is refused: "
            f"no extension is read, and the payload is base64url.",
        )
    if len(signature) != _SIGNATURE_BYTES:
        raise TokenRefused("malformed", f"Not a {what}.")
    return header, token[: parts.end(2)].encode("ascii"), signature, parts[2]


def signed_claims(
    key: Any, signed: bytes, signature: bytes, payload: str, what: str = "token"
) -> dict[str, Any]:
    """The payload, once `key` signed it.

    :raises TokenRefused: With reason ``signature`` or ``malformed``.
    """
    try:
        key.verify(signature, signed)
    except ed25519()[1]:
        raise TokenRefused("signature", f"The {what}'s signature is not its key's.") from None
    try:
        claims = unjson(unb64url(payload))
    except ValueError:
        raise TokenRefused("malformed", f"Not a {what}.") from None
    if not isinstance(claims, dict):
        raise TokenRefused("malformed", f"Not a {what}.")
    return claims


class PublishedKeys:
    """ai-agents' session public keys, read from where it publishes them.

    Parameters
    ----------
    url : str
        The JWKS document: ai-agents' base URL followed by `KEYS_PATH`.
    name : str
        The ring's name: only ``<name>-v<N>`` is looked up.
    ttl, refetch : float
        How long the keys are held, and the least time between two reads.
    fetch : callable, optional
        ``fetch(url)`` answers the parsed document; a blocking GET by default.
    clock : callable
        A monotonic clock.

    `held` never blocks and never reads: it answers a key, or ``None`` when
    only a read could tell. `public_key` makes that read, in the calling
    thread, while the others go on with the keys held.
    """

    def __init__(
        self,
        url: str,
        *,
        name: str = KEYS_NAME,
        ttl: float = KEYS_TTL_S,
        refetch: float = KEYS_REFETCH_S,
        fetch: Callable[[str], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not isinstance(url, str) or not url:
            raise ValueError(f"Where {name}'s public keys are published is not set.")
        self._url = url
        self._name = name
        self._kid = re.compile(re.escape(name) + r"-v[1-9][0-9]{0,5}")
        self._ttl = ttl
        self._refetch = refetch
        self._fetch = fetch or self._get
        self._clock = clock
        self._lock = threading.Lock()
        #: (keys by kid, when read, when last asked, whether a read is under
        #: way): replaced whole, never changed in place, so read without the lock.
        self._state: tuple[dict[str, Any], float | None, float | None, bool] = (
            {},
            None,
            None,
            False,
        )
        #: The reads made, failed ones included.
        self.reads = 0

    @staticmethod
    def _get(url: str) -> Any:
        """The document at `url`, read no further than a document of the
        ring goes: streamed and left as soon as it passes
        `_MAX_DOCUMENT_BYTES`, asked unpacked (what is counted is what is
        held), and from `url` only: a redirect is an error, to another host
        or the same.

        One deadline, `_READ_TIMEOUT_S`, runs from the request to the last
        byte: the connection, the answer's head, its body and its end. The
        read is a task that is cancelled at the deadline, which closes the
        connection wherever it waits, so an answer dripped a byte at a
        time, head or body, never buys another wait. It runs on a loop of
        its own, in a thread of its own when the caller's thread runs one.

        :raises ValueError: Longer than a document of the ring, packed, or not JSON.
        :raises TimeoutError: Not whole within the time allowed.
        """
        import asyncio

        import httpx

        async def read() -> bytes:
            body = bytearray()
            async with httpx.AsyncClient(timeout=_READ_TIMEOUT_S, follow_redirects=False) as client:
                async with client.stream(
                    "GET",
                    url,
                    headers={"User-Agent": "agent-teams", "Accept-Encoding": "identity"},
                ) as response:
                    response.raise_for_status()
                    packed = response.headers.get("content-encoding", "identity").strip().lower()
                    declared = response.headers.get("content-length", "0")
                    if packed != "identity" or not declared.isdecimal() or len(declared) > 9:
                        raise ValueError("not a JWKS document of this ring")
                    if int(declared) > _MAX_DOCUMENT_BYTES:
                        raise ValueError("not a JWKS document of this ring")
                    async for chunk in response.aiter_raw():
                        if len(body) + len(chunk) > _MAX_DOCUMENT_BYTES:
                            raise ValueError("not a JWKS document of this ring")
                        body += chunk
            return bytes(body)

        async def bounded() -> bytes:
            try:
                return await asyncio.wait_for(read(), _READ_TIMEOUT_S)
            except (asyncio.TimeoutError, httpx.TimeoutException):
                raise TimeoutError("the published keys were not read in time") from None

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return unjson(asyncio.run(bounded()))
        # This thread runs a loop already: the read has its own.
        answered: list[Any] = []

        def work() -> None:
            try:
                answered.append((asyncio.run(bounded()), None))
            except BaseException as error:  # noqa: BLE001 - raised in the caller
                answered.append((None, error))

        thread = threading.Thread(target=work, name="agent-teams-keys", daemon=True)
        thread.start()
        thread.join()
        body, error = answered[0]
        if error is not None:
            raise error
        return unjson(body)

    def owns(self, kid: Any) -> bool:
        """Whether `kid` says it is one of the ring's (not whether it is published)."""
        return isinstance(kid, str) and self._kid.fullmatch(kid) is not None

    def _parsed(self, document: Any) -> dict[str, Any]:
        listed = document.get("keys") if isinstance(document, dict) else None
        if not isinstance(listed, list) or len(listed) > _MAX_PUBLISHED_KEYS:
            raise ValueError("not a JWKS document of this ring")
        if any(isinstance(key, dict) and "d" in key for key in listed):
            raise ValueError("a published key carries a private part")
        public = ed25519()[0].Ed25519PublicKey
        keys: dict[str, Any] = {}
        for key in listed:
            if not isinstance(key, dict) or not self.owns(key.get("kid")):
                continue
            if (
                key.get("kty") != "OKP"
                or key.get("crv") != "Ed25519"
                or key.get("alg", ALGORITHM) != ALGORITHM
            ):
                continue
            raw = unb64url(str(key.get("x") or ""))
            if len(raw) != _PUBLIC_KEY_BYTES:
                raise ValueError("a published key is not an Ed25519 public key")
            keys[key["kid"]] = public.from_public_bytes(raw)
        return keys

    def _unknown(self, kid: Any) -> TokenRefused:
        # A `kid` is said back only when it reads as one of the ring's: the
        # header is anyone's, and a refusal is a sentence a log can hold.
        said = kid if self.owns(kid) else "The `kid` presented"
        return TokenRefused("key", f"{said} is not a published key of {self._name}.")

    def held(self, kid: Any) -> Any | None:
        """The key of `kid` from those held, with no read and no wait.

        :returns: The key (one held past `ttl` while its read is under way,
            or not due yet); ``None`` when a read is due, or under way for a
            ``kid`` not held, and only it can tell.
        :raises TokenRefused: Not the ring's, or not published and no read is due.
        """
        if not self.owns(kid):
            raise self._unknown(kid)
        keys, read_at, asked_at, reading = self._state
        now = self._clock()
        key = keys.get(kid)
        if key is not None and read_at is not None and now - read_at <= self._ttl:
            return key
        if key is not None and reading:
            return key
        if reading or asked_at is None or now - asked_at >= self._refetch:
            return None
        if key is None:
            raise self._unknown(kid)
        return key

    def public_key(self, kid: Any) -> Any:
        """The published key of `kid`, read when it has to be: a blocking
        call then, and at most one every `refetch` seconds.

        :raises TokenRefused: Not the ring's, or not published.
        """
        key = self.held(kid)
        if key is not None:
            return key
        # Without the signature library no document is read: said now, as
        # what to install, and not as a key that is not published.
        ed25519()
        with self._lock:
            key = self.held(kid)
            if key is not None:
                return key
            keys, read_at, _, _ = self._state
            now = self._clock()
            self._state = (keys, read_at, now, True)
            self.reads += 1
            try:
                keys, read_at = self._parsed(self._fetch(self._url)), now
            except Exception as error:
                logger.warning(
                    "The public keys of %s could not be read: %s", self._name, type(error).__name__
                )
            finally:
                self._state = (keys, read_at, now, False)
        key = keys.get(kid)
        if key is None:
            raise self._unknown(kid)
        return key


class _Shape(Protocol):
    TYP: str
    LIFE_S: int

    @classmethod
    def from_claims(cls, claims: Any) -> Any: ...


T = TypeVar("T", bound=_Shape)


def _kid(
    token: str, shape: type[Any], audience: Any, leeway: float
) -> tuple[str, bytes, bytes, str]:
    if not isinstance(audience, str) or not audience:
        raise ValueError("`audience` is one exact, non-empty string.")
    if not 0 <= leeway <= MAX_LEEWAY_S:
        raise ValueError(f"`leeway` is between 0 and {int(MAX_LEEWAY_S)} seconds.")
    header, signed, signature, payload = opened(token, shape.TYP)
    kid = header.get("kid")
    if not isinstance(kid, str) or not kid:
        raise TokenRefused("key", "No kid.")
    return kid, signed, signature, payload


def _read(
    key: Any,
    signed: bytes,
    signature: bytes,
    payload: str,
    shape: type[T],
    audience: str,
    leeway: float,
    now: float | None,
) -> T:
    claims = signed_claims(key, signed, signature, payload)
    if claims.get("iss") != ISSUER:
        raise TokenRefused("issuer", f"Not signed by {ISSUER}.")
    if claims.get("aud") != audience:
        raise TokenRefused("audience", "Not for this audience.")
    issued_at, expires_at = number(claims, "iat"), number(claims, "exp")
    jti = claims.get("jti")
    if not isinstance(jti, str) or not jti or len(jti) > MAX_JTI_CHARS:
        raise TokenRefused(
            "claims", f"`jti` is missing or not a string of 1 to {MAX_JTI_CHARS} characters."
        )
    # Two finite times can be an infinity apart: compared, never converted.
    life = expires_at - issued_at
    if not 1 <= life <= shape.LIFE_S:
        raise TokenRefused("life", f"The token's life is not within {shape.LIFE_S} s.")
    at = time.time() if now is None else now
    if expires_at <= at - leeway:
        raise TokenRefused("expired", "The token has expired.")
    if issued_at > at + leeway:
        raise TokenRefused("not_yet", "The token says it was signed in the future.")
    if "nbf" in claims and number(claims, "nbf") > at + leeway:
        raise TokenRefused("not_yet", "The token is not valid yet.")
    return shape.from_claims(claims)


def verify(
    token: str,
    shape: type[T],
    *,
    keys: PublishedKeys,
    audience: str,
    leeway: float = LEEWAY_S,
    now: float | None = None,
) -> T:
    """The token as its shape, verified here.

    Parameters
    ----------
    token : str
        The compact JWS presented.
    shape : type
        What it must be: `MentionToken`, `AttachedToken` or `RevocationNotice`.
    keys : PublishedKeys
        ai-agents' published keys.
    audience : str
        The one audience this verifier is: `agent_audience` of the agent a
        mention is for, `session_audience` of the session otherwise.
    leeway : float
        The clock skew allowed on ``exp`` and ``iat``, `MAX_LEEWAY_S` at most.
    now : float, optional
        Epoch seconds, for a test's clock.

    Blocks only when the keys have to be read (see `PublishedKeys`): from a
    coroutine, call `verify_async`.

    :raises ValueError: The caller's own arguments.
    :raises TokenRefused: Every refusal of the token.
    """
    kid, signed, signature, payload = _kid(token, shape, audience, leeway)
    return _read(keys.public_key(kid), signed, signature, payload, shape, audience, leeway, now)


async def verify_async(
    token: str,
    shape: type[T],
    *,
    keys: PublishedKeys,
    audience: str,
    leeway: float = LEEWAY_S,
    now: float | None = None,
) -> T:
    """`verify`, for a coroutine: the check runs in line, a read of the keys in a thread."""
    kid, signed, signature, payload = _kid(token, shape, audience, leeway)
    key = keys.held(kid)
    if key is None:
        import asyncio

        key = await asyncio.to_thread(keys.public_key, kid)
    return _read(key, signed, signature, payload, shape, audience, leeway, now)
