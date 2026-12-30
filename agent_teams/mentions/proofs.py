# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The machine key of an attached agent, and the proofs it signs.

An attached token (:mod:`agent_teams.mentions.tokens`) is bound to a key
pair made on the sponsor's machine: its ``cnf.jkt`` is the thumbprint of the
public half, and the token is useless without a fresh **proof** signed by
the private half, which never leaves that machine.

- **The key** (`MachineKey`): Ed25519. It is made in memory and written
  only where the caller says: `MachineKey.seed` for a keychain,
  `MachineKey.create` for a ``0600`` file in a ``0700`` folder. Nothing here
  prints, logs or represents the private half.
- **A proof for an HTTP call** (`http_proof`, `verify_http_proof`): a DPoP
  proof as RFC 9449 says it — ``typ`` ``dpop+jwt``, the public key in the
  header, the method (``htm``), the URL without its query (``htu``), the
  time (``iat``), an id (``jti``) and the hash of the token it accompanies
  (``ath``).
- **A proof for the socket hello** (`hello_proof`, `verify_hello_proof`):
  the same, over the ``nonce`` the runtime sent as its first frame
  (`new_nonce`), with a ``typ`` of its own so one is never read as the other.

Verifying checks that the proof's key is the token's (its thumbprint equals
``cnf.jkt``), its signature, the method and URL or the nonce, the token's
hash and its age (`PROOF_LIFE_S`). It answers the `Proof`, whose
`Proof.replay_key` the caller gives to a `ReplaySet`: a proof seen twice
is refused. A check is pure CPU, no call to anybody: a coroutine runs it in
line.
"""

from __future__ import annotations

import errno
import hashlib
import hmac
import json
import os
import secrets
import stat
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlsplit

from agent_teams.mentions.tokens import ALGORITHM, TokenRefused, _text
from agent_teams.mentions.verifier import b64url, ed25519, number, opened, signed_claims, unb64url

__all__ = [
    "ASK",
    "ASSERTION_AUDIENCE",
    "ASSERTION_TYP",
    "HELLO_PROOF_TYP",
    "HTTP_PROOF_TYP",
    "PROOF_AHEAD_S",
    "PROOF_LIFE_S",
    "REPLAY_MEMORY_S",
    "REPLAY_SET_SIZE",
    "TOKEN",
    "Assertion",
    "MachineKey",
    "Proof",
    "ReplaySet",
    "attach_assertion",
    "hello_proof",
    "http_proof",
    "new_nonce",
    "thumbprint",
    "token_hash",
    "verify_attach_assertion",
    "verify_hello_proof",
    "verify_http_proof",
]

#: The header's ``typ`` of each proof.
HTTP_PROOF_TYP = "dpop+jwt"
HELLO_PROOF_TYP = "hello-proof+jwt"
#: The header's ``typ`` of what a machine key says to ai-agents with no
#: token yet, its one audience, and the two things it asks: to join a
#: session (`ASK`), and the attached token of a session it was approved for
#: (`TOKEN`). An assertion for one is never read as the other.
ASSERTION_TYP = "attach-assertion+jwt"
ASSERTION_AUDIENCE = "urn:datalayer:ai-agents:attach"
ASK = "ask"
TOKEN = "token"  # noqa: S105 - an action's name
#: How old a proof may be, in seconds, and how far ahead of the verifier's
#: clock its ``iat`` may be.
PROOF_LIFE_S = 60
PROOF_AHEAD_S = 30
#: How long a proof's id is remembered: longer than any proof is accepted
#: (`PROOF_LIFE_S` + `PROOF_AHEAD_S`).
REPLAY_MEMORY_S = 120
#: The ids a `ReplaySet` remembers at most.
REPLAY_SET_SIZE = 20000

_SEED_BYTES = 32
_MAX_JTI_CHARS = 128
_DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}
#: A seed is bytes, on every platform.
_O_BINARY = getattr(os, "O_BINARY", 0)
#: How a seed file is opened: the file itself and not what a link points to,
#: and never waiting on what is not a file.
_READ_FLAGS = (
    os.O_RDONLY
    | _O_BINARY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_CLOEXEC", 0)
)


def thumbprint(jwk: Any) -> str:
    """The SHA-256 thumbprint of an Ed25519 public JWK (RFC 7638): what
    ``cnf.jkt`` says.

    :raises TokenRefused: Not an Ed25519 public key, or one carrying a private part.
    """
    if (
        not isinstance(jwk, dict)
        or "d" in jwk
        or jwk.get("kty") != "OKP"
        or jwk.get("crv") != "Ed25519"
    ):
        raise TokenRefused("proof", "The proof's key is not an Ed25519 public key.")
    x = jwk.get("x")
    if not isinstance(x, str) or len(x) != 43:
        raise TokenRefused("proof", "The proof's key is not an Ed25519 public key.")
    canonical = '{"crv":"Ed25519","kty":"OKP","x":' + json.dumps(x) + "}"
    return b64url(hashlib.sha256(canonical.encode("ascii")).digest())


def token_hash(token: str) -> str:
    """The ``ath`` of a proof: the SHA-256 of the token it accompanies, base64url."""
    return b64url(hashlib.sha256(token.encode("utf-8")).digest())


def new_nonce() -> str:
    """A nonce for a socket's first frame: the hello's proof is over it."""
    return secrets.token_urlsafe(32)


class MachineKey:
    """The key pair of one machine and client: what an attached agent's
    tokens are bound to.

    The private half is held by this object and nowhere else until the
    caller stores it: `seed` (for a keychain entry) or `create` (a file).
    """

    __slots__ = ("_key", "jkt", "jwk")

    def __init__(self, key: Any) -> None:
        module = ed25519()[0]
        if not isinstance(key, module.Ed25519PrivateKey):
            raise TypeError("A machine key is an Ed25519 private key: MachineKey.generate().")
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

        self._key = key
        #: The public half as a JWK, and its thumbprint.
        self.jwk: dict[str, str] = {
            "kty": "OKP",
            "crv": "Ed25519",
            "x": b64url(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)),
        }
        self.jkt: str = thumbprint(self.jwk)

    @classmethod
    def generate(cls) -> MachineKey:
        """A new key pair, in memory only."""
        return cls(ed25519()[0].Ed25519PrivateKey.generate())

    @classmethod
    def from_seed(cls, seed: bytes) -> MachineKey:
        """The key pair of a seed read back from where the caller stored it."""
        if not isinstance(seed, (bytes, bytearray)) or len(seed) != _SEED_BYTES:
            raise ValueError(f"A machine key's seed is {_SEED_BYTES} bytes.")
        return cls(ed25519()[0].Ed25519PrivateKey.from_private_bytes(bytes(seed)))

    def seed(self) -> bytes:
        """The private half, for the caller to store (a keychain entry): 32 bytes.
        Never log it, print it or send it."""
        from cryptography.hazmat.primitives.serialization import (
            Encoding,
            NoEncryption,
            PrivateFormat,
        )

        return self._key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())

    @classmethod
    def create(cls, path: str | os.PathLike[str]) -> MachineKey:
        """A new key pair, its seed written to `path`: a new ``0600`` file,
        in a folder made ``0700`` when it is not there.

        :raises FileExistsError: A file is there already: `read` it.
        """
        folder = os.path.dirname(os.path.abspath(path))
        os.makedirs(folder, mode=0o700, exist_ok=True)
        key = cls.generate()
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_BINARY, 0o600)
        with os.fdopen(descriptor, "wb") as file:
            file.write(key.seed())
        return key

    @classmethod
    def read(cls, path: str | os.PathLike[str]) -> MachineKey:
        """The key pair of a file `create` wrote.

        The path is looked up once: the file checked is the file read, so
        one put there in between is never loaded. A symbolic link is not
        followed, and what is not a file (a folder, a pipe) is not read.

        :raises PermissionError: The file can be read by another account, is
            a symbolic link, or is not a file.
        :raises ValueError: Not a seed.
        """
        try:
            descriptor = os.open(path, _READ_FLAGS)
        except OSError as error:
            if error.errno in (errno.ELOOP, errno.EMLINK):
                raise PermissionError(
                    f"{os.fspath(path)} is a symbolic link: a machine key is read from its file."
                ) from None
            raise
        try:
            status = os.fstat(descriptor)
            if not stat.S_ISREG(status.st_mode):
                raise PermissionError(f"{os.fspath(path)} is not a file.")
            if os.name == "posix" and status.st_mode & 0o077:
                raise PermissionError(f"{os.fspath(path)} can be read by others: chmod 600 it.")
            seed = os.read(descriptor, _SEED_BYTES + 1)
        finally:
            os.close(descriptor)
        return cls.from_seed(seed)

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> MachineKey:
        """The key pair kept at `path`, made there the first time: `read`,
        else `create`. Of two processes that start at once, one makes it and
        both read the same."""
        try:
            return cls.read(path)
        except FileNotFoundError:
            pass
        try:
            return cls.create(path)
        except FileExistsError:
            return cls.read(path)

    def sign(self, claims: dict[str, Any], *, typ: str) -> str:
        """A compact JWS of `claims` by this key, its public half in the header."""
        header = {"typ": typ, "alg": ALGORITHM, "jwk": self.jwk}
        signed = (
            b64url(json.dumps(header, separators=(",", ":")).encode())
            + "."
            + b64url(json.dumps(claims, separators=(",", ":")).encode())
        )
        return signed + "." + b64url(self._key.sign(signed.encode("ascii")))

    def __repr__(self) -> str:
        return f"MachineKey(jkt={self.jkt!r})"

    def __reduce__(self) -> Any:
        raise TypeError("A machine key is not pickled: store its seed where it belongs.")


def _method(method: Any) -> str:
    if (
        not isinstance(method, str)
        or not method.isascii()
        or not method.isalpha()
        or len(method) > 16
    ):
        raise ValueError("`method` is an HTTP method.")
    return method.upper()


def _target(url: Any) -> str:
    """`url` as a proof says it: scheme and host in lower case, no default
    port, no query, no fragment.

    :raises ValueError: Not an absolute URL.
    """
    if not isinstance(url, str) or len(url) > 2048:
        raise ValueError("`url` is an absolute URL.")
    parts = urlsplit(url)
    scheme, host = parts.scheme.lower(), (parts.hostname or "").lower()
    if scheme not in _DEFAULT_PORTS or not host or parts.username is not None:
        raise ValueError("`url` is an absolute URL.")
    if ":" in host:
        host = f"[{host}]"
    port = parts.port
    netloc = host if port is None or port == _DEFAULT_PORTS[scheme] else f"{host}:{port}"
    return f"{scheme}://{netloc}{parts.path or '/'}"


def _ascii(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and value.isascii()


def _same(said: Any, expected: str) -> bool:
    """Whether a proof says `expected`, compared in constant time. What is
    not ASCII text (a number, a list, half a character) says nothing."""
    return _ascii(said) and hmac.compare_digest(said, expected)


def _claims(token: str, now: float | None) -> dict[str, Any]:
    if not _ascii(token):
        raise ValueError("A proof accompanies a token.")
    return {
        "jti": secrets.token_urlsafe(16),
        "iat": int(time.time() if now is None else now),
        "ath": token_hash(token),
    }


def http_proof(
    key: MachineKey, *, method: str, url: str, token: str, now: float | None = None
) -> str:
    """A proof for one HTTP call that presents `token`: sent in the ``DPoP``
    header, beside ``Authorization: DPoP <token>``. Good once, for a minute."""
    claims = {"htm": _method(method), "htu": _target(url), **_claims(token, now)}
    return key.sign(claims, typ=HTTP_PROOF_TYP)


def hello_proof(key: MachineKey, *, nonce: str, token: str, now: float | None = None) -> str:
    """A proof for a socket's hello that presents `token`, over the `nonce`
    the runtime sent as its first frame."""
    if not _ascii(nonce):
        raise ValueError("The hello's proof is over the runtime's nonce.")
    return key.sign({"nonce": nonce, **_claims(token, now)}, typ=HELLO_PROOF_TYP)


@dataclass(frozen=True, slots=True)
class Proof:
    """A proof that verified."""

    #: Its id: seen twice, it is a replay.
    jti: str
    #: When it says it was made, epoch seconds.
    issued_at: float
    #: The thumbprint of the key that signed it: the token's ``cnf.jkt``.
    jkt: str

    @property
    def replay_key(self) -> str:
        """What a `ReplaySet` remembers: the id, under its key."""
        return f"{self.jkt}:{self.jti}"


def _verified(
    proof: str, typ: str, token: str, jkt: str, now: float | None
) -> tuple[dict[str, Any], Proof]:
    if not _ascii(token) or not _ascii(jkt):
        raise ValueError(
            "A proof is checked against the token it accompanies and that token's `cnf.jkt`."
        )
    header, signed, signature, payload = opened(proof, typ, "proof", own_key=True)
    jwk = header.get("jwk")
    if not _same(thumbprint(jwk), jkt):
        raise TokenRefused("binding", "The proof is not by the key the token is bound to.")
    try:
        raw = unb64url(jwk["x"])
        key = ed25519()[0].Ed25519PublicKey.from_public_bytes(raw)
    except ValueError:
        raise TokenRefused("proof", "The proof's key is not an Ed25519 public key.") from None
    claims = signed_claims(key, signed, signature, payload, "proof")
    # Remembered and logged by the caller: one line of text, like a token's.
    jti = _text(claims.get("jti"), "jti", limit=_MAX_JTI_CHARS)
    issued_at = number(claims, "iat")
    at = time.time() if now is None else now
    if at - issued_at > PROOF_LIFE_S:
        raise TokenRefused("stale", f"The proof is older than {PROOF_LIFE_S} s.")
    if issued_at - at > PROOF_AHEAD_S:
        raise TokenRefused("stale", "The proof says it was made in the future.")
    if not _same(claims.get("ath"), token_hash(token)):
        raise TokenRefused("token_hash", "The proof is not for this token.")
    return claims, Proof(jti=jti, issued_at=issued_at, jkt=jkt)


def verify_http_proof(
    proof: str,
    *,
    method: str,
    url: str = "",
    path: str = "",
    token: str,
    jkt: str,
    now: float | None = None,
) -> Proof:
    """Check the proof of an HTTP call.

    Parameters
    ----------
    proof : str
        The ``DPoP`` header.
    method, url : str
        The call as the runtime received it; `url` as the caller addressed it.
    path : str
        Instead of `url`, for a runtime behind an ingress that rewrites the
        host and a path prefix and so knows only its own route: the path of
        the call as the runtime received it, starting with ``/``. The
        proof's URL must end with it. The token says the one session, and
        this says the one route of it.
    token : str
        The attached token presented, as received.
    jkt : str
        That token's verified ``cnf.jkt`` (`AttachedToken.jkt`).

    :raises TokenRefused: With reason ``binding`` (another key), ``method``,
        ``url``, ``token_hash``, ``stale``, ``header``, ``claims``,
        ``signature``, ``malformed``…
    """
    if bool(url) == bool(path):
        raise ValueError("A proof is checked against `url` or against `path`: one of them.")
    if path and (not _ascii(path) or not path.startswith("/") or len(path) > 2048):
        raise ValueError("`path` is the call's path, starting with `/`.")
    method = _method(method)
    expected = _target(url) if url else ""
    claims, verified = _verified(proof, HTTP_PROOF_TYP, token, jkt, now)
    if claims.get("htm") != method:
        raise TokenRefused("method", "The proof is for another method.")
    said = claims.get("htu")
    if expected:
        if said != expected:
            raise TokenRefused("url", "The proof is for another URL.")
        return verified
    try:
        addressed = urlsplit(_target(said)).path
    except ValueError:
        raise TokenRefused("url", "The proof is for another URL.") from None
    if not addressed.endswith(path) or "/" not in path[1:]:
        raise TokenRefused("url", "The proof is for another URL.")
    return verified


def verify_hello_proof(
    proof: str, *, nonce: str, token: str, jkt: str, now: float | None = None
) -> Proof:
    """Check the proof of a socket's hello against the `nonce` this runtime sent.

    :raises TokenRefused: With reason ``binding``, ``nonce``, ``token_hash``,
        ``stale``, ``signature``, ``malformed``…
    """
    if not _ascii(nonce):
        raise ValueError("The hello's proof is checked against the nonce sent: ASCII text.")
    claims, verified = _verified(proof, HELLO_PROOF_TYP, token, jkt, now)
    if not _same(claims.get("nonce"), nonce):
        raise TokenRefused("nonce", "The proof is over another nonce.")
    return verified


def _session(value: Any) -> str:
    from agent_teams.mentions.tokens import session_audience

    return session_audience(value)[len("urn:datalayer:session:") :]


def attach_assertion(
    key: MachineKey, *, action: str, session: str, client: str, now: float | None = None
) -> str:
    """What a machine key says to ai-agents, with no token and nobody's
    sign-in: `ASK` to join `session` as the native agent `client`, or
    `TOKEN` for the attached token of a session its sponsor approved it
    for. Good once, for a minute; the public half is in its header.

    :raises ValueError: Not an action, a session's address or a client.
    """
    from agent_teams.mentions.tokens import CLIENTS

    if action not in (ASK, TOKEN):
        raise ValueError(f"An assertion's action is `{ASK}` or `{TOKEN}`.")
    if client not in CLIENTS:
        raise ValueError(f"The client is one of {', '.join(CLIENTS)}.")
    try:
        address = _session(session)
    except TokenRefused as refused:
        raise ValueError(str(refused)) from None
    claims = {
        "aud": ASSERTION_AUDIENCE,
        "act": action,
        "session": address,
        "client": client,
        "jti": secrets.token_urlsafe(16),
        "iat": int(time.time() if now is None else now),
    }
    return key.sign(claims, typ=ASSERTION_TYP)


@dataclass(frozen=True, slots=True)
class Assertion:
    """An assertion that verified: its key holds the private half."""

    #: The public half, and its thumbprint: what ai-agents keeps and binds tokens to.
    jwk: dict[str, str]
    jkt: str
    #: Its id: seen twice, it is a replay.
    jti: str
    issued_at: float
    #: What it asks about: the session, ``<AGENT_ULID>:<SESSION_ULID>``, and the client.
    session: str
    client: str

    @property
    def replay_key(self) -> str:
        """What a `ReplaySet` remembers: the id, under its key."""
        return f"{self.jkt}:{self.jti}"


def verify_attach_assertion(assertion: Any, *, action: str, now: float | None = None) -> Assertion:
    """Check what a machine key says to ai-agents: signed by the key its
    header carries, for this audience and this `action`, within
    `PROOF_LIFE_S`. Whether that key is one a sponsor approved is the
    caller's to read (`Assertion.jkt`), and so is whether its id was seen
    (`Assertion.replay_key`, a `ReplaySet`).

    :raises TokenRefused: With reason ``proof``, ``audience``, ``action``,
        ``stale``, ``claims``, ``signature``, ``malformed``…
    """
    from agent_teams.mentions.tokens import CLIENTS

    if action not in (ASK, TOKEN):
        raise ValueError(f"An assertion's action is `{ASK}` or `{TOKEN}`.")
    header, signed, signature, payload = opened(assertion, ASSERTION_TYP, "assertion", own_key=True)
    jwk = header.get("jwk")
    jkt = thumbprint(jwk)
    try:
        key = ed25519()[0].Ed25519PublicKey.from_public_bytes(unb64url(jwk["x"]))
    except ValueError:
        raise TokenRefused("proof", "The proof's key is not an Ed25519 public key.") from None
    claims = signed_claims(key, signed, signature, payload, "assertion")
    if not _same(claims.get("aud"), ASSERTION_AUDIENCE):
        raise TokenRefused("audience", "The assertion is not for ai-agents' attach routes.")
    if not _same(claims.get("act"), action):
        raise TokenRefused("action", "The assertion asks for something else.")
    jti = _text(claims.get("jti"), "jti", limit=_MAX_JTI_CHARS)
    issued_at = number(claims, "iat")
    at = time.time() if now is None else now
    if at - issued_at > PROOF_LIFE_S:
        raise TokenRefused("stale", f"The assertion is older than {PROOF_LIFE_S} s.")
    if issued_at - at > PROOF_AHEAD_S:
        raise TokenRefused("stale", "The assertion says it was made in the future.")
    client = claims.get("client")
    if client not in CLIENTS:
        raise TokenRefused("claims", f"`client` is one of {', '.join(CLIENTS)}.")
    return Assertion(
        jwk={"kty": "OKP", "crv": "Ed25519", "x": jwk["x"]},
        jkt=jkt,
        jti=jti,
        issued_at=issued_at,
        session=_session(claims.get("session")),
        client=client,
    )


class ReplaySet:
    """The proofs seen lately, in memory: bounded in size and in age.

    `seen` answers whether an id was seen within `max_age` seconds, and
    remembers it when it was not. Ids older than `max_age` are forgotten as
    new ones come. With `max_size` ids all still remembered, the next one is
    refused (`TokenRefused`, reason ``busy``) rather than an older one
    forgotten early: a full set never lets a replay through.
    """

    def __init__(
        self,
        *,
        max_size: int = REPLAY_SET_SIZE,
        max_age: float = REPLAY_MEMORY_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_size < 1 or max_age < PROOF_LIFE_S + PROOF_AHEAD_S:
            least = PROOF_LIFE_S + PROOF_AHEAD_S
            raise ValueError(f"A replay set remembers at least one id, for {least} s or more.")
        self._max_size = max_size
        self._max_age = max_age
        self._clock = clock
        self._lock = threading.Lock()
        self._seen: OrderedDict[str, float] = OrderedDict()

    def __len__(self) -> int:
        return len(self._seen)

    def seen(self, key: str) -> bool:
        """Whether `key` (`Proof.replay_key`) was seen before; it is now.

        :raises TokenRefused: The set is full of ids still remembered.
        """
        with self._lock:
            now = self._clock()
            seen = self._seen
            while seen:
                oldest = next(iter(seen))
                if now - seen[oldest] <= self._max_age:
                    break
                del seen[oldest]
            if key in seen:
                return True
            if len(seen) >= self._max_size:
                raise TokenRefused("busy", "Too many proofs at once: try again in a moment.")
            seen[key] = now
            return False

    def forget(self, key: str) -> None:
        """Forget `key`: what it stood for did not happen, and may be asked again."""
        with self._lock:
            self._seen.pop(key, None)
