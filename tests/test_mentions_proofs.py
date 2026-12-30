# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The machine key and its proofs: bound to the token, to the call, to the moment, good once."""

from __future__ import annotations

import json
import os
import pickle
import stat
import time
from pathlib import Path
from typing import Any

import pytest

from agent_teams.mentions.proofs import (
    PROOF_LIFE_S,
    REPLAY_MEMORY_S,
    MachineKey,
    ReplaySet,
    hello_proof,
    http_proof,
    new_nonce,
    thumbprint,
    token_hash,
    verify_hello_proof,
    verify_http_proof,
)
from agent_teams.mentions.tokens import AttachedToken, TokenRefused, session_audience
from agent_teams.mentions.verifier import PublishedKeys, opened, unb64url, verify

from .session_keys import SESSION, StandInSigner, b64, part
from .test_mentions_tokens import attached

URL = "https://runtime.test/api/v1/agents/01JAAAAAAAAAAAAAAAAAAAAAAA/sessions/01JBBBBBBBBBBBBBBBBBBBBBBB/messages"


@pytest.fixture(scope="module")
def key() -> MachineKey:
    return MachineKey.generate()


@pytest.fixture(scope="module")
def signer() -> StandInSigner:
    return StandInSigner()


@pytest.fixture
def token(key: MachineKey, signer: StandInSigner) -> str:
    return signer.sign(attached(jkt=key.jkt))


def http_refused(proof: Any, key: MachineKey, token: str, **changed: Any) -> str:
    call: dict[str, Any] = {"method": "POST", "url": URL, "token": token, "jkt": key.jkt, **changed}
    with pytest.raises(TokenRefused) as error:
        verify_http_proof(proof, **call)
    return error.value.reason


def hello_refused(proof: Any, key: MachineKey, token: str, nonce: str, **changed: Any) -> str:
    call: dict[str, Any] = {"nonce": nonce, "token": token, "jkt": key.jkt, **changed}
    with pytest.raises(TokenRefused) as error:
        verify_hello_proof(proof, **call)
    return error.value.reason


# ---------------------------------------------------------------------------
# The key
# ---------------------------------------------------------------------------


def test_a_machine_key_is_written_only_where_the_caller_says(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    key = MachineKey.generate()
    seed = key.seed()
    assert len(seed) == 32 and MachineKey.from_seed(seed).jkt == key.jkt
    # Made in memory: nothing was written anywhere.
    assert list(tmp_path.iterdir()) == []
    # Nothing that represents it says the private half.
    for said in (repr(key), str(key), repr(key.jwk)):
        assert seed.hex() not in said and b64(seed) not in said
    assert "d" not in key.jwk and set(key.jwk) == {"kty", "crv", "x"}
    assert not hasattr(key, "__dict__")
    with pytest.raises(TypeError, match="not pickled"):
        pickle.dumps(key)
    for seed in (b"short", "a" * 32, None):
        with pytest.raises(ValueError, match="32 bytes"):
            MachineKey.from_seed(seed)  # type: ignore[arg-type]


def test_a_key_file_is_0600_in_a_0700_folder(tmp_path: Path) -> None:
    path = tmp_path / "attached" / "claude-code.key"
    key = MachineKey.create(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert [entry.name for entry in tmp_path.iterdir()] == ["attached"]
    assert MachineKey.read(path).jkt == key.jkt
    # Never written over.
    with pytest.raises(FileExistsError):
        MachineKey.create(path)
    assert MachineKey.read(path).jkt == key.jkt
    # One that others can read is refused, and so is what is not a seed.
    os.chmod(path, 0o640)
    with pytest.raises(PermissionError, match="chmod 600"):
        MachineKey.read(path)
    other = tmp_path / "attached" / "codex.key"
    other.write_bytes(b"x" * 33)
    os.chmod(other, 0o600)
    with pytest.raises(ValueError, match="32 bytes"):
        MachineKey.read(other)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_a_key_file_is_checked_on_the_descriptor_that_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "attached" / "claude-code.key"
    key = MachineKey.create(path)
    # One lookup of the path: the file checked is the file read, so one put
    # there between a check and a read is never loaded.
    opens: list[Any] = []
    checked: list[int] = []
    real_open, real_fstat = os.open, os.fstat

    def counted_open(target: Any, flags: int, *more: Any, **options: Any) -> int:
        descriptor = real_open(target, flags, *more, **options)
        opens.append((os.fspath(target), flags, descriptor))
        return descriptor

    def counted_fstat(descriptor: int) -> os.stat_result:
        checked.append(descriptor)
        return real_fstat(descriptor)

    def no_lookup(*_: Any, **__: Any) -> None:
        raise AssertionError("the path is looked up a second time")

    with monkeypatch.context() as patched:
        patched.setattr(os, "open", counted_open)
        patched.setattr(os, "fstat", counted_fstat)
        patched.setattr(os, "stat", no_lookup)
        patched.setattr(os, "lstat", no_lookup)
        patched.setattr("builtins.open", no_lookup)
        assert MachineKey.read(path).jkt == key.jkt
    assert len(opens) == 1 and opens[0][0] == str(path)
    assert opens[0][1] & os.O_NOFOLLOW and opens[0][2] in checked
    # A link is not followed, even to a file of one's own that is 0600.
    link = tmp_path / "attached" / "link.key"
    link.symlink_to(path)
    with pytest.raises(PermissionError, match="symbolic link"):
        MachineKey.read(link)
    # What is not a file is not read: a folder, a pipe (which is not waited on).
    with pytest.raises(OSError):
        MachineKey.read(tmp_path / "attached")
    pipe = tmp_path / "attached" / "pipe.key"
    os.mkfifo(pipe, 0o600)
    with pytest.raises(PermissionError, match="not a file"):
        MachineKey.read(pipe)
    # No descriptor is left open by a refusal.
    os.chmod(path, 0o644)
    before = len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else None
    with pytest.raises(PermissionError, match="chmod 600"):
        MachineKey.read(path)
    if before is not None:
        assert len(os.listdir("/proc/self/fd")) == before


def test_the_thumbprint_is_rfc_7638s() -> None:
    # RFC 8037, appendix A.3: the thumbprint of its Ed25519 key.
    jwk = {
        "kty": "OKP",
        "crv": "Ed25519",
        "x": "11qYAYKxCrfVS_7TyWQHOg7hcvPapiMlrwIaaPcHURo",
        "use": "sig",
    }
    assert thumbprint(jwk) == "kPrK_qmxVWaYVA9wwBF6Iuo3vVzz7TxHCTwXBygrS4k"
    for not_public in (
        {**jwk, "d": "c2VjcmV0"},
        {**jwk, "kty": "EC"},
        {**jwk, "crv": "X25519"},
        {"kty": "OKP"},
        None,
    ):
        with pytest.raises(TokenRefused):
            thumbprint(not_public)


# ---------------------------------------------------------------------------
# A proof for an HTTP call
# ---------------------------------------------------------------------------


def test_an_http_proof_is_bound_to_the_token_the_method_and_the_url(
    key: MachineKey, token: str
) -> None:
    proof = http_proof(key, method="post", url=URL + "?since=4#top", token=token)
    header, _, _, payload = opened(proof, "dpop+jwt", "proof", own_key=True)
    assert header == {"typ": "dpop+jwt", "alg": "EdDSA", "jwk": key.jwk}
    claims = json.loads(unb64url(payload))
    assert set(claims) == {"htm", "htu", "iat", "jti", "ath"}
    assert (claims["htm"], claims["htu"], claims["ath"]) == ("POST", URL, token_hash(token))
    verified = verify_http_proof(proof, method="POST", url=URL, token=token, jkt=key.jkt)
    assert (verified.jti, verified.jkt) == (claims["jti"], key.jkt)
    assert verified.replay_key == f"{key.jkt}:{claims['jti']}"
    # The same call, said otherwise.
    verify_http_proof(
        proof,
        method="post",
        url=URL.replace("https://runtime.test", "HTTPS://Runtime.Test:443"),
        token=token,
        jkt=key.jkt,
    )


def test_the_binding_is_read_from_the_verified_token(
    key: MachineKey, signer: StandInSigner, token: str
) -> None:
    keys = PublishedKeys("https://ai-agents.test/keys", fetch=signer.fetch)
    read = verify(token, AttachedToken, keys=keys, audience=session_audience(SESSION))
    proof = http_proof(key, method="GET", url=URL, token=token)
    assert (
        verify_http_proof(proof, method="GET", url=URL, token=token, jkt=read.jkt).jkt == read.jkt
    )


def test_a_proof_by_another_key_is_refused(key: MachineKey, token: str) -> None:
    thief = MachineKey.generate()
    # A copied token, with a proof by the thief's own key.
    assert (
        http_refused(http_proof(thief, method="POST", url=URL, token=token), key, token)
        == "binding"
    )
    # The thief's signature under the owner's public key in the header.
    head, payload, _ = http_proof(key, method="POST", url=URL, token=token).split(".")
    _, _, signature = http_proof(thief, method="POST", url=URL, token=token).split(".")
    assert http_refused(f"{head}.{payload}.{signature}", key, token) == "signature"
    # The owner's proof with its claims changed.
    changed = part(
        {"htm": "DELETE", "htu": URL, "iat": int(time.time()), "jti": "x", "ath": token_hash(token)}
    )
    honest = http_proof(key, method="POST", url=URL, token=token).split(".")
    assert http_refused(f"{honest[0]}.{changed}.{honest[2]}", key, token) == "signature"


def test_a_proof_for_another_call_is_refused(key: MachineKey, token: str) -> None:
    proof = http_proof(key, method="POST", url=URL, token=token)
    assert http_refused(proof, key, token, method="GET") == "method"
    assert http_refused(proof, key, token, method="DELETE") == "method"
    assert http_refused(proof, key, token, url=URL + "/x") == "url"
    assert http_refused(proof, key, token, url=URL.replace("runtime.test", "other.test")) == "url"
    assert http_refused(proof, key, token, url=URL.replace("https://", "http://")) == "url"
    assert (
        http_refused(proof, key, token, url=URL.replace("runtime.test", "runtime.test:8443"))
        == "url"
    )


def test_a_proof_for_another_token_is_refused(
    key: MachineKey, signer: StandInSigner, token: str
) -> None:
    renewed = signer.sign(attached(jkt=key.jkt))
    proof = http_proof(key, method="POST", url=URL, token=token)
    assert http_refused(proof, key, renewed) == "token_hash"
    # No hash at all.
    bare = key.sign(
        {"htm": "POST", "htu": URL, "iat": int(time.time()), "jti": "j"}, typ="dpop+jwt"
    )
    assert http_refused(bare, key, token) == "token_hash"


def test_an_old_proof_is_refused(key: MachineKey, token: str) -> None:
    now = time.time()
    verify_http_proof(
        http_proof(key, method="POST", url=URL, token=token, now=now - 55),
        method="POST",
        url=URL,
        token=token,
        jkt=key.jkt,
    )
    assert (
        http_refused(http_proof(key, method="POST", url=URL, token=token, now=now - 65), key, token)
        == "stale"
    )
    assert (
        http_refused(http_proof(key, method="POST", url=URL, token=token, now=now + 45), key, token)
        == "stale"
    )
    proof = http_proof(key, method="POST", url=URL, token=token, now=7000)
    verify_http_proof(
        proof, method="POST", url=URL, token=token, jkt=key.jkt, now=7000 + PROOF_LIFE_S
    )
    assert http_refused(proof, key, token, now=7001 + PROOF_LIFE_S) == "stale"
    for iat in (None, "now", True, float("inf")):
        claims = {"htm": "POST", "htu": URL, "iat": iat, "jti": "j", "ath": token_hash(token)}
        assert http_refused(key.sign(claims, typ="dpop+jwt"), key, token) == "claims"


def test_a_proof_without_an_id_or_of_another_kind_is_refused(key: MachineKey, token: str) -> None:
    base = {"htm": "POST", "htu": URL, "iat": int(time.time()), "ath": token_hash(token)}
    for jti in (None, "", 5, "j" * 129):
        claims = {**base, **({} if jti is None else {"jti": jti})}
        assert http_refused(key.sign(claims, typ="dpop+jwt"), key, token) == "claims"
    good = {**base, "jti": "j"}
    assert http_refused(key.sign(good, typ="JWT"), key, token) == "type"
    assert http_refused(key.sign(good, typ="attached+jwt"), key, token) == "type"
    # The token itself is no proof, and neither is anything else.
    assert http_refused(token, key, token) == "type"
    for junk in ("", "a.b.c", None, "x" * 9000):
        assert http_refused(junk, key, token) == "malformed"
    # Another algorithm, no key, a key with a private part.
    head = {"typ": "dpop+jwt", "alg": "none", "jwk": key.jwk}
    assert http_refused(f"{part(head)}.{part(good)}.{b64(b'0' * 64)}", key, token) == "algorithm"
    for jwk in (None, {**key.jwk, "d": "c2VjcmV0"}, {**key.jwk, "x": "AA"}):
        head = {"typ": "dpop+jwt", "alg": "EdDSA", **({} if jwk is None else {"jwk": jwk})}
        assert http_refused(f"{part(head)}.{part(good)}.{b64(b'0' * 64)}", key, token) == "proof"


def raw_proof(key: MachineKey, header: dict[str, Any], claims: Any) -> str:
    """A proof of any header and claims, signed by `key`: what a holder of a
    machine key can send."""
    signed = f"{part(header)}.{part(claims)}"
    return f"{signed}.{b64(key._key.sign(signed.encode()))}"


def test_a_proof_with_a_critical_header_or_an_unencoded_payload_is_refused(
    key: MachineKey, token: str
) -> None:
    claims = {
        "htm": "POST",
        "htu": URL,
        "iat": int(time.time()),
        "jti": "j",
        "ath": token_hash(token),
    }
    head = {"typ": "dpop+jwt", "alg": "EdDSA", "jwk": key.jwk}
    verify_http_proof(
        raw_proof(key, head, claims), method="POST", url=URL, token=token, jkt=key.jkt
    )
    for more in (
        {"crit": ["b64"], "b64": False},
        {"crit": ["exp"]},
        {"crit": []},
        {"crit": None},
        {"b64": False},
        {"b64": True},
        {"jku": "https://elsewhere.test/keys"},
        {"x5c": ["MIIB"]},
        {"x5u": "https://elsewhere.test/cert"},
        {"x5t": "abc"},
        {"x5t#S256": "abc"},
    ):
        assert http_refused(raw_proof(key, {**head, **more}, claims), key, token) == "header", more
    hello = {"nonce": "n", "iat": int(time.time()), "jti": "j", "ath": token_hash(token)}
    head = {"typ": "hello-proof+jwt", "alg": "EdDSA", "jwk": key.jwk}
    verify_hello_proof(raw_proof(key, head, hello), nonce="n", token=token, jkt=key.jkt)
    critical = raw_proof(key, {**head, "crit": ["b64"], "b64": False}, hello)
    assert hello_refused(critical, key, token, "n") == "header"


def test_a_token_hash_or_a_nonce_that_is_no_text_is_refused(key: MachineKey, token: str) -> None:
    # JSON reads an escaped lone surrogate as a string; no encoder writes it.
    base = {"htm": "POST", "htu": URL, "iat": int(time.time()), "jti": "j"}
    for ath in ("\ud800", token_hash(token) + "\udfff", "é" * 43, "", None, 5, [token_hash(token)]):
        proof = key.sign({**base, "ath": ath}, typ="dpop+jwt")
        assert http_refused(proof, key, token) == "token_hash", repr(ath)
    hello = {"iat": int(time.time()), "jti": "j", "ath": token_hash(token)}
    for nonce in ("\ud800", "n\udfff", "é", "", None, 5, ["n"]):
        proof = key.sign({**hello, "nonce": nonce}, typ="hello-proof+jwt")
        assert hello_refused(proof, key, token, "n") == "nonce", repr(nonce)
    # The id of a proof is remembered and may be logged: text, too.
    for jti in ("\ud800", "j\nk", "j\x00"):
        proof = key.sign({**base, "jti": jti, "ath": token_hash(token)}, typ="dpop+jwt")
        assert http_refused(proof, key, token) == "claims", repr(jti)
    # The runtime's own nonce, token and thumbprint are its arguments.
    good = key.sign({**hello, "nonce": "n"}, typ="hello-proof+jwt")
    for call in (
        lambda: verify_hello_proof(good, nonce="\ud800", token=token, jkt=key.jkt),
        lambda: verify_hello_proof(good, nonce="é", token=token, jkt=key.jkt),
        lambda: verify_hello_proof(good, nonce="n", token=token + "\ud800", jkt=key.jkt),
        lambda: verify_hello_proof(good, nonce="n", token=token, jkt="\ud800"),
    ):
        with pytest.raises(ValueError):
            call()


def test_a_proof_time_no_clock_can_say_is_refused(key: MachineKey, token: str) -> None:
    base = {"htm": "POST", "htu": URL, "jti": "j", "ath": token_hash(token)}
    for iat in (10**400, -(10**400), float("nan"), float("-inf"), [], {}, "1"):
        proof = key.sign({**base, "iat": iat}, typ="dpop+jwt")
        assert http_refused(proof, key, token) == "claims", repr(iat)
    for iat in (1e308, -1e308, 10**300):
        proof = key.sign({**base, "iat": iat}, typ="dpop+jwt")
        assert http_refused(proof, key, token) == "stale", repr(iat)


def test_the_callers_own_arguments_are_said(key: MachineKey, token: str) -> None:
    proof = http_proof(key, method="POST", url=URL, token=token)
    for call in (
        lambda: http_proof(key, method="POST", url="/messages", token=token),
        lambda: http_proof(key, method="POST", url="https://user:pw@runtime.test/x", token=token),
        lambda: http_proof(key, method="PO ST", url=URL, token=token),
        lambda: http_proof(key, method="POST", url=URL, token=""),
        lambda: hello_proof(key, nonce="", token=token),
        lambda: verify_http_proof(proof, method="POST", url=URL, token=token, jkt=""),
        lambda: verify_http_proof(proof, method="POST", url=URL, token="", jkt=key.jkt),
        lambda: verify_hello_proof(proof, nonce="", token=token, jkt=key.jkt),
    ):
        with pytest.raises(ValueError):
            call()


# ---------------------------------------------------------------------------
# A proof for the socket hello
# ---------------------------------------------------------------------------


def test_a_hello_proof_answers_the_runtimes_nonce(key: MachineKey, token: str) -> None:
    nonce = new_nonce()
    assert len(nonce) >= 43 and nonce != new_nonce()
    proof = hello_proof(key, nonce=nonce, token=token)
    verified = verify_hello_proof(proof, nonce=nonce, token=token, jkt=key.jkt)
    assert verified.jkt == key.jkt and verified.jti
    # A recorded hello, replayed on a new socket: another nonce.
    assert hello_refused(proof, key, token, new_nonce()) == "nonce"
    assert (
        hello_refused(
            hello_proof(MachineKey.generate(), nonce=nonce, token=token), key, token, nonce
        )
        == "binding"
    )
    assert (
        hello_refused(
            hello_proof(key, nonce=nonce, token=token, now=time.time() - 61), key, token, nonce
        )
        == "stale"
    )
    assert (
        hello_refused(hello_proof(key, nonce=nonce, token=token + "x"), key, token, nonce)
        == "token_hash"
    )


def test_one_kind_of_proof_is_never_read_as_the_other(key: MachineKey, token: str) -> None:
    nonce = new_nonce()
    assert (
        hello_refused(http_proof(key, method="POST", url=URL, token=token), key, token, nonce)
        == "type"
    )
    assert http_refused(hello_proof(key, nonce=nonce, token=token), key, token) == "type"
    # An HTTP proof that also says the nonce is still an HTTP proof.
    claims = {
        "htm": "POST",
        "htu": URL,
        "nonce": nonce,
        "iat": int(time.time()),
        "jti": "j",
        "ath": token_hash(token),
    }
    assert hello_refused(key.sign(claims, typ="dpop+jwt"), key, token, nonce) == "type"


# ---------------------------------------------------------------------------
# Replays
# ---------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 50.0

    def __call__(self) -> float:
        return self.now


def test_a_proof_seen_twice_is_a_replay(key: MachineKey, token: str) -> None:
    seen = ReplaySet()
    proof = http_proof(key, method="POST", url=URL, token=token)
    first = verify_http_proof(proof, method="POST", url=URL, token=token, jkt=key.jkt)
    assert seen.seen(first.replay_key) is False
    again = verify_http_proof(proof, method="POST", url=URL, token=token, jkt=key.jkt)
    assert seen.seen(again.replay_key) is True
    # The next call's proof is another one.
    fresh = verify_http_proof(
        http_proof(key, method="POST", url=URL, token=token),
        method="POST",
        url=URL,
        token=token,
        jkt=key.jkt,
    )
    assert fresh.jti != first.jti and seen.seen(fresh.replay_key) is False
    # The same id under another key is another proof.
    assert seen.seen(f"{MachineKey.generate().jkt}:{first.jti}") is False


def test_the_replay_set_is_bounded_in_age_and_in_size() -> None:
    clock = Clock()
    seen = ReplaySet(max_size=3, max_age=REPLAY_MEMORY_S, clock=clock)
    assert [seen.seen(key) for key in ("a", "b", "a")] == [False, False, True]
    clock.now += 60
    assert seen.seen("c") is False and len(seen) == 3
    # Full of ids still remembered: the next is refused, none is forgotten early.
    with pytest.raises(TokenRefused) as error:
        seen.seen("d")
    assert error.value.reason == "busy"
    assert seen.seen("a") is True and len(seen) == 3
    # Past their age the old ones go, as new ones come.
    clock.now += 61
    assert seen.seen("d") is False and len(seen) == 2
    assert seen.seen("a") is False and seen.seen("c") is True
    clock.now += 1000
    assert seen.seen("e") is False and len(seen) == 1
    # It remembers longer than any proof is accepted.
    for too_small in ({"max_age": 60}, {"max_size": 0}):
        with pytest.raises(ValueError):
            ReplaySet(**too_small)  # type: ignore[arg-type]


def test_what_a_proof_check_costs(key: MachineKey, token: str) -> None:
    proof = http_proof(key, method="POST", url=URL, token=token)
    rounds = 2000
    started = time.perf_counter()
    for _ in range(rounds):
        verify_http_proof(proof, method="POST", url=URL, token=token, jkt=key.jkt)
    each = (time.perf_counter() - started) / rounds
    assert each < 0.001, f"{each * 1e6:.0f} µs per proof"
