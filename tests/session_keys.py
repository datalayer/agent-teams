# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A stand-in for ai-agents' session key pair: it signs and publishes as ai-agents does.

`StandInSigner.sign` signs with PyJWT exactly as ai-agents' ring: EdDSA, the
header ``{alg, kid, typ}``, the claims ``iss``, ``aud``, ``iat``, ``exp``,
``jti`` and the shape's own. `StandInSigner.forged` builds a compact JWS by
hand, for the headers and claims no honest signer writes.
"""

from __future__ import annotations

import base64
import json
import time
import uuid
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from agent_teams.mentions.tokens import ALGORITHM, ISSUER, KEYS_NAME

AGENT = "01JAAAAAAAAAAAAAAAAAAAAAAA"
SESSION = f"{AGENT}:01JBBBBBBBBBBBBBBBBBBBBBBB"
OTHER_SESSION = f"{AGENT}:01JDDDDDDDDDDDDDDDDDDDDDDD"
MENTIONED = "01JCCCCCCCCCCCCCCCCCCCCCCC"
ATTACHED = "01JEEEEEEEEEEEEEEEEEEEEEEE"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def part(value: Any) -> str:
    return b64(json.dumps(value, separators=(",", ":")).encode())


class StandInSigner:
    """One version of the session ring, and the document it publishes."""

    def __init__(self, version: int = 1) -> None:
        self.kid = f"{KEYS_NAME}-v{version}"
        self._key = Ed25519PrivateKey.generate()
        self.fetches = 0
        self.down = False

    def jwk(self) -> dict[str, str]:
        public = self._key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        return {
            "kty": "OKP",
            "crv": "Ed25519",
            "x": b64(public),
            "kid": self.kid,
            "alg": ALGORITHM,
            "use": "sig",
        }

    def public_bytes(self) -> bytes:
        return self._key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)

    def fetch(self, url: str) -> dict[str, Any]:
        """What `PublishedKeys` reads: counted, and failing while `down`."""
        self.fetches += 1
        if self.down:
            raise ConnectionError("down")
        return {"keys": [self.jwk()]}

    def claims(
        self, shape: Any, *, now: float | None = None, life: int | None = None
    ) -> dict[str, Any]:
        issued_at = int(time.time() if now is None else now)
        return {
            **shape.claims(),
            "iss": ISSUER,
            "aud": shape.audience,
            "iat": issued_at,
            "exp": issued_at + (shape.LIFE_S if life is None else life),
            "jti": shape.jti or uuid.uuid4().hex,
        }

    def sign(
        self, shape: Any, *, now: float | None = None, life: int | None = None, **changed: Any
    ) -> str:
        """`shape` signed as ai-agents signs it; `changed` replaces claims (``None`` removes one)."""
        claims = {**self.claims(shape, now=now, life=life), **changed}
        claims = {name: value for name, value in claims.items() if value is not None}
        return jwt.encode(
            claims, self._key, algorithm=ALGORITHM, headers={"kid": self.kid, "typ": shape.TYP}
        )

    def forged(
        self, header: dict[str, Any], claims: dict[str, Any], *, signature: bytes | None = None
    ) -> str:
        """A compact JWS of any header, signed by this key unless `signature` is given."""
        signed = f"{part(header)}.{part(claims)}"
        if signature is None:
            signature = self._key.sign(signed.encode())
        return f"{signed}.{b64(signature)}"
