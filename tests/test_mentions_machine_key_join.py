# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A native agent joins a session with its machine's key: the key's file,
what the key signs to ask and to get its token, the token presented with a
proof to the runtime, and the bridge that renews it on the socket it holds.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_teams.mentions import invites, presented, proofs
from agent_teams.mentions.attach import Bridge
from agent_teams.mentions.tokens import AttachedToken, RunsAs, Sponsor, TokenRefused
from agent_teams.mentions.verifier import PublishedKeys

from .session_keys import AGENT, ATTACHED, OTHER_SESSION, SESSION, StandInSigner

SESSION_UID = SESSION.partition(":")[2]
PATH = f"/api/v1/agents/{AGENT}/sessions/{SESSION_UID}/messages"
URL = f"https://runtime.test/agent-runtimes/pool/one{PATH}"


def _shape(key: proofs.MachineKey, session: str = SESSION) -> AttachedToken:
    return AttachedToken(
        session=session,
        agent_uid=ATTACHED,
        jkt=key.jkt,
        invite="01JINVITE00000000000000000",
        client="claude-code",
        name="Claude Code",
        emoji="",
        sponsor=Sponsor("ann", "Ann"),
        runs_as=RunsAs("user", "ann"),
        own_account=True,
        invite_expires="2100-01-01T00:00:00Z",
    )


@pytest.fixture
def signer(mentions_host: Any) -> StandInSigner:
    """ai-agents' session key pair, its public half held by the runtime's verifier."""
    made = StandInSigner()
    presented.forget()
    presented._KEYS[mentions_host.keys_url] = PublishedKeys(
        mentions_host.keys_url, fetch=made.fetch
    )
    yield made
    presented.forget()


# --- the key on the machine -----------------------------------------------------------------


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path


def test_the_key_is_made_once_in_a_file_only_its_person_reads(home: Path) -> None:
    key = invites.machine_key("claude-code")
    path = invites.key_path("claude-code")
    assert path == home / ".datalayer" / "agent-runtimes" / "attached" / "keys" / "claude-code.key"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert len(path.read_bytes()) == 32
    # The same key the next time, and another one per client.
    assert invites.machine_key("claude-code").jkt == key.jkt
    assert invites.machine_key("codex").jkt != key.jkt
    # Nothing of the private half is in what represents it, and it is not pickled.
    assert path.read_bytes().hex() not in repr(key) and key.jkt in repr(key)
    with pytest.raises(TypeError):
        import pickle

        pickle.dumps(key)


def test_a_key_file_others_can_read_a_link_or_what_is_no_key_is_refused_never_replaced(
    home: Path,
) -> None:
    invites.machine_key("codex")
    path = invites.key_path("codex")
    seed = path.read_bytes()
    os.chmod(path, 0o644)
    with pytest.raises(invites.InvitesRefused, match="chmod 600"):
        invites.machine_key("codex")
    assert path.read_bytes() == seed
    os.chmod(path, 0o600)
    path.write_bytes(b"short")
    with pytest.raises(invites.InvitesRefused, match="move it away"):
        invites.machine_key("codex")
    assert path.read_bytes() == b"short"
    target = home / "elsewhere.key"
    target.write_bytes(seed)
    os.chmod(target, 0o600)
    link = invites.key_path("copilot")
    link.symlink_to(target)
    with pytest.raises(invites.InvitesRefused, match="symbolic link"):
        invites.machine_key("copilot")
    # A folder others could enter is closed again.
    os.chmod(path.parent, 0o755)  # noqa: S103 - what the key's reader closes again
    os.chmod(path, 0o600)
    path.write_bytes(seed)
    invites.machine_key("codex")
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    with pytest.raises(invites.InvitesRefused):
        invites.key_path("../../etc/passwd")


# --- what the key signs for ai-agents ---------------------------------------------------------


def test_an_assertion_says_its_key_its_session_its_client_and_one_action() -> None:
    key = proofs.MachineKey.generate()
    asked = proofs.attach_assertion(key, action=proofs.ASK, session=SESSION, client="codex")
    said = proofs.verify_attach_assertion(asked, action=proofs.ASK)
    assert (said.jkt, said.session, said.client, said.jwk) == (key.jkt, SESSION, "codex", key.jwk)
    assert "d" not in said.jwk
    # To ask is not to get a token.
    with pytest.raises(TokenRefused) as other:
        proofs.verify_attach_assertion(asked, action=proofs.TOKEN)
    assert other.value.reason == "action"
    # A minute, no more; not from the future.
    old = proofs.attach_assertion(
        key, action=proofs.ASK, session=SESSION, client="codex", now=time.time() - 61
    )
    with pytest.raises(TokenRefused) as stale:
        proofs.verify_attach_assertion(old, action=proofs.ASK)
    assert stale.value.reason == "stale"
    # Seen twice, it is a replay: the caller's set says so.
    seen = proofs.ReplaySet()
    assert seen.seen(said.replay_key) is False and seen.seen(said.replay_key) is True
    # A proof for the runtime is no assertion, and neither is one signed by another key.
    proof = proofs.http_proof(key, method="GET", url=URL, token="a.b.c")  # noqa: S106
    with pytest.raises(TokenRefused):
        proofs.verify_attach_assertion(proof, action=proofs.ASK)
    thief = proofs.MachineKey.generate()
    head = asked.split(".")[0]
    _, payload, signature = proofs.attach_assertion(
        thief, action=proofs.ASK, session=SESSION, client="codex"
    ).split(".")
    with pytest.raises(TokenRefused) as forged:
        proofs.verify_attach_assertion(f"{head}.{payload}.{signature}", action=proofs.ASK)
    assert forged.value.reason == "signature"
    for bad in ({"session": "nowhere"}, {"client": "a2a"}, {"action": "approve"}):
        with pytest.raises(ValueError):
            proofs.attach_assertion(
                key, **{"action": proofs.ASK, "session": SESSION, "client": "codex", **bad}
            )


# --- the token presented to the runtime ---------------------------------------------------------


def _http(
    key: proofs.MachineKey, token: str, *, method: str = "GET", url: str = URL
) -> tuple[str, str]:
    return f"DPoP {token}", proofs.http_proof(key, method=method, url=url, token=token)


def test_a_token_with_its_proof_is_let_in_with_no_call_but_one_read_of_the_keys(
    signer: StandInSigner,
) -> None:
    key = proofs.MachineKey.generate()
    token = signer.sign(_shape(key))

    async def run() -> None:
        for _ in range(50):
            authorization, proof = _http(key, token)
            attached = await presented.http(
                authorization, proof, method="GET", path=PATH, session=SESSION
            )
            assert attached.agent_uid == ATTACHED and attached.sponsor.uid == "ann"

    asyncio.run(run())
    assert signer.fetches == 1


def test_a_copied_token_is_useless_without_its_key(signer: StandInSigner) -> None:
    key, thief = proofs.MachineKey.generate(), proofs.MachineKey.generate()
    token = signer.sign(_shape(key))

    async def refused(authorization: Any, proof: Any, **how: Any) -> presented.PresentedRefused:
        asked = {"method": "GET", "path": PATH, "session": SESSION, **how}
        with pytest.raises(presented.PresentedRefused) as said:
            await presented.http(authorization, proof, **asked)
        return said.value

    async def run() -> None:
        # As a bearer, or with no proof: not read.
        assert (await refused(f"Bearer {token}", None)).status == 401
        assert (await refused(f"DPoP {token}", None)).status == 401
        # With another key's proof.
        authorization, proof = _http(thief, token)
        other = await refused(authorization, proof)
        assert (other.status, other.reason) == (401, "binding")
        # A proof presented twice.
        authorization, proof = _http(key, token)
        await presented.http(authorization, proof, method="GET", path=PATH, session=SESSION)
        again = await refused(authorization, proof)
        assert (again.status, again.reason) == (401, "replayed")
        # A proof for a read does not post, and one for another route does not read this one.
        authorization, proof = _http(key, token)
        assert (await refused(authorization, proof, method="POST")).reason == "method"
        authorization, proof = _http(key, token, url=URL.replace("/messages", "/share"))
        assert (await refused(authorization, proof)).reason == "url"
        # A proof made for another token.
        authorization, _ = _http(key, token)
        _, proof = _http(key, signer.sign(_shape(key)))
        assert (await refused(authorization, proof)).reason == "token_hash"
        # Another session's route: the token is for one session.
        authorization, proof = _http(key, token)
        elsewhere = await refused(authorization, proof, session=OTHER_SESSION)
        assert (elsewhere.status, elsewhere.reason) == (403, "audience")

    asyncio.run(run())


def test_an_expired_token_is_refused_and_so_is_one_signed_by_anybody_else(
    signer: StandInSigner,
) -> None:
    key = proofs.MachineKey.generate()
    expired = signer.sign(_shape(key), now=time.time() - 400)
    forged = StandInSigner().sign(_shape(key))

    async def run() -> None:
        for token, reason in ((expired, "expired"), (forged, "signature")):
            authorization, proof = _http(key, token)
            with pytest.raises(presented.PresentedRefused) as said:
                await presented.http(authorization, proof, method="GET", path=PATH, session=SESSION)
            assert (said.value.status, said.value.reason) == (401, reason)

    asyncio.run(run())


def test_a_runtime_that_reads_no_keys_lets_no_attached_agent_in(mentions_host: Any) -> None:
    presented.forget()
    key = proofs.MachineKey.generate()
    signer = StandInSigner()
    signer.down = True
    presented._KEYS[mentions_host.keys_url] = PublishedKeys(
        mentions_host.keys_url, fetch=signer.fetch
    )
    token = signer.sign(_shape(key))

    async def run() -> None:
        authorization, proof = _http(key, token)
        with pytest.raises(presented.PresentedRefused) as said:
            await presented.http(authorization, proof, method="GET", path=PATH, session=SESSION)
        assert said.value.status == 401
        mentions_host.keys_url = ""
        with pytest.raises(presented.PresentedRefused) as unset:
            await presented.http(authorization, proof, method="GET", path=PATH, session=SESSION)
        assert unset.value.status == 503

    asyncio.run(run())
    presented.forget()


def test_a_hello_is_proved_over_the_nonce_of_its_own_connection(signer: StandInSigner) -> None:
    key = proofs.MachineKey.generate()
    token = signer.sign(_shape(key))
    nonce = proofs.new_nonce()
    credential = presented.joined(token, proofs.hello_proof(key, nonce=nonce, token=token))
    assert presented.is_joined(credential) and not presented.is_joined(token)

    async def run() -> None:
        attached, said = await presented.hello(credential, nonce=nonce, session=SESSION)
        assert attached.jkt == key.jkt and said == token
        # The same hello again, on that connection or another: refused.
        for other in (nonce, proofs.new_nonce()):
            with pytest.raises(presented.PresentedRefused) as refused:
                await presented.hello(credential, nonce=other, session=SESSION)
            assert refused.value.reason in ("replayed", "nonce")
        # No nonce was asked on the connection: no hello is taken.
        fresh = presented.joined(token, proofs.hello_proof(key, nonce=nonce, token=token))
        with pytest.raises(presented.PresentedRefused):
            await presented.hello(fresh, nonce="", session=SESSION)
        # A renewal is said in one frame, and read back as its credential.
        frame = presented.renew_frame(token, "proof")
        assert presented.renewed_of(frame) == presented.joined(token, "proof")
        assert presented.renewed_of('{"t":"pong"}') is None
        with pytest.raises(ValueError):
            presented.renewed_of('{"t":"renew","token":"no-proof"}')

    asyncio.run(run())


# --- the calls to ai-agents ---------------------------------------------------------------------


def test_the_key_asks_and_gets_its_token_with_no_sign_in_and_the_sponsor_approves_with_theirs(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATALAYER_AI_AGENTS_URL", "https://ai-agents.test")
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path.endswith("/attach/requests"):
            return httpx.Response(
                200, json={"request": "R", "approval_code": "ABCD-EFGH", "expires_in": 600}
            )
        if path.endswith("/attach/requests/approve"):
            return httpx.Response(200, json={"invite": {"uid": "I"}, "agent": {"uid": ATTACHED}})
        if path.endswith("/attach/token"):
            if len([r for r in seen if r.url.path.endswith("/attach/token")]) == 1:
                return httpx.Response(409, json={"detail": "Not approved yet."})
            return httpx.Response(
                200,
                json={
                    "access_token": "a.b.c",
                    "expires_in": 300,
                    "invite": {"uid": "I", "session": SESSION},
                    "agent": {"uid": ATTACHED},
                    "runtime_url": "https://runtime.test/",
                },
            )
        return httpx.Response(404, json={"detail": "No such route."})

    invites.use_transport(httpx.MockTransport(answer))
    try:
        key = invites.machine_key("claude-code")
        seed = invites.key_path("claude-code").read_bytes()

        async def run() -> None:
            asked = await invites.ask_to_join(key, SESSION.lower(), "claude-code", label="laptop")
            assert asked["approval_code"] == "ABCD-EFGH"
            with pytest.raises(invites.InvitesRefused) as waiting:
                await invites.token(key, SESSION, "claude-code")
            assert waiting.value.status == invites.PENDING
            await invites.approve("token-of-ann", "ABCD-EFGH")
            grant = await invites.token(key, SESSION, "claude-code")
            assert (grant.token, grant.address, grant.runtime_url) == (
                "a.b.c",
                SESSION,
                "https://runtime.test",
            )
            with pytest.raises(invites.InvitesRefused, match="sign-in"):
                await invites.approve("", "ABCD-EFGH")

        asyncio.run(run())
    finally:
        invites.use_transport(None)
    ask, _waiting, _approve, token = seen
    # What the key signs carries nobody's sign-in; only the approval carries the sponsor's.
    assert [request.headers.get("authorization") for request in seen] == [
        None,
        None,
        "Bearer token-of-ann",
        None,
    ]
    body = json.loads(ask.content)
    said = proofs.verify_attach_assertion(body["assertion"], action=proofs.ASK)
    assert (said.jkt, said.session, body["label"]) == (key.jkt, SESSION, "laptop")
    assert (
        proofs.verify_attach_assertion(
            json.loads(token.content)["assertion"], action=proofs.TOKEN
        ).jkt
        == key.jkt
    )
    # The private half is in no request.
    for request in seen:
        assert seed not in request.content and seed.hex() not in request.content.decode()
        assert proofs.b64url(seed) not in request.content.decode()


def test_the_configs_hold_an_address_and_no_secret() -> None:
    configs = invites.client_configs(SESSION.lower(), "codex", "/opt/agent")
    assert next(iter(configs)) == "Codex (config.toml)"
    assert (
        f'args = ["sessions", "attach", "{SESSION}", "--client", "codex"]'
        in configs["Codex (config.toml)"]
    )
    assert f"-- /opt/agent sessions attach {SESSION} --client claude-code" in configs["Claude Code"]
    assert json.loads(configs["VS Code (.vscode/mcp.json)"])["servers"]["datalayer-session"][
        "args"
    ] == [
        "sessions",
        "attach",
        SESSION,
        "--client",
        "copilot",
    ]


def test_every_native_agent_that_is_invited_has_its_set_up_block() -> None:
    titles = {
        "claude-code": "Claude Code",
        "codex": "Codex (config.toml)",
        "copilot": "VS Code (.vscode/mcp.json)",
        "opencode": "OpenCode (opencode.json)",
        "cursor": "Cursor (~/.cursor/mcp.json)",
    }
    for client, title in titles.items():
        configs = invites.client_configs(SESSION, client, "/opt/agent")
        # The five blocks, the invited client's own first.
        assert next(iter(configs)) == title and set(configs) == set(titles.values())
    configs = invites.client_configs(SESSION.lower(), "opencode", "/opt/my agent")
    # OpenCode: a local server under `mcp.servers`, its command and arguments in one list.
    opencode = json.loads(configs["OpenCode (opencode.json)"])
    assert opencode == {
        "$schema": "https://opencode.ai/config.json",
        "mcp": {
            "servers": {
                "datalayer-session": {
                    "type": "local",
                    "command": [
                        "/opt/my agent",
                        "sessions",
                        "attach",
                        SESSION,
                        "--client",
                        "opencode",
                    ],
                }
            }
        },
    }
    # Cursor: a stdio server under `mcpServers` of its mcp.json.
    cursor = json.loads(configs["Cursor (~/.cursor/mcp.json)"])
    assert cursor == {
        "mcpServers": {
            "datalayer-session": {
                "type": "stdio",
                "command": "/opt/my agent",
                "args": ["sessions", "attach", SESSION, "--client", "cursor"],
            }
        }
    }
    # An address and nothing secret, whatever the client.
    for text in configs.values():
        assert SESSION in text and "token" not in text.lower() and "key" not in text.lower()


# --- the bridge -----------------------------------------------------------------------------


def _grant(token: str, exp: float) -> invites.Grant:
    return invites.Grant.of(
        {
            "access_token": token,
            "exp": exp,
            "invite": {"uid": "01JINVITE00000000000000000", "session": SESSION},
            "agent": {"uid": ATTACHED, "name": "Claude Code", "emoji": "", "client": "claude-code"},
        }
    )


class Socket:
    """The session's socket as the host's `listen` reads it, with the runtime's nonce."""

    def __init__(self) -> None:
        self.nonces: list[str] = []
        self.hellos: list[str] = []
        self.sent: list[dict[str, Any]] = []
        self.close: asyncio.Event = asyncio.Event()

    async def listen(
        self,
        base: str,
        token: str,
        session_uid: str,
        *,
        opened: Callable[[Callable[[str], Awaitable[None]]], Awaitable[None]],
        prove: Callable[[str], str],
        **how: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        assert token == ""
        nonce = proofs.new_nonce()
        self.nonces.append(nonce)
        self.hellos.append(prove(nonce))

        async def send(text: str) -> None:
            self.sent.append(json.loads(text))

        await opened(send)
        await self.close.wait()
        return
        yield {}  # pragma: no cover - an iterator that says nothing


def test_the_bridge_proves_each_call_and_says_its_renewed_token_on_the_open_socket(
    signer: StandInSigner, mentions_host: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = proofs.MachineKey.generate()
    socket = Socket()
    mentions_host.listen = socket.listen
    calls: list[httpx.Request] = []

    def runtime(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"messages": [], "last": "m1"})

    async def run() -> None:
        now = time.time()
        first = signer.sign(_shape(key))
        second = signer.sign(_shape(key))
        renewals: list[float] = []

        async def renew() -> invites.Grant:
            renewals.append(time.time())
            if len(renewals) > 1:
                raise invites.InvitesRefused("The invite this agent joined with was revoked.", 404)
            return _grant(second, now + 300)

        # A token that ends within the minute: renewed at once.
        bridge = Bridge(
            "https://runtime.test",
            _grant(first, now + 61),
            renew,
            key,
            http=httpx.AsyncClient(transport=httpx.MockTransport(runtime)),
        )
        running = asyncio.ensure_future(bridge.run())
        for _ in range(200):
            await asyncio.sleep(0.01)
            if any(frame.get("t") == "renew" for frame in socket.sent):
                break
        # One connection: the hello proved over its nonce, the renewal said on it.
        assert len(socket.hellos) == 1 and len(renewals) == 1
        attached, said = await presented.hello(
            socket.hellos[0], nonce=socket.nonces[0], session=SESSION
        )
        assert said == first and attached.jkt == key.jkt
        renewed = next(frame for frame in socket.sent if frame.get("t") == "renew")
        _, said = await presented.hello(renewed["token"], nonce=socket.nonces[0], session=SESSION)
        assert said == second
        # Each call presents the current token with a proof of its own for that route.
        await bridge.read("")
        await bridge.post("Done.")
        for request, method in zip(calls, ("GET", "POST")):
            assert request.headers["authorization"] == f"DPoP {second}"
            await presented.http(
                request.headers["authorization"],
                request.headers["dpop"],
                method=method,
                path=request.url.path,
                session=SESSION,
            )
        assert calls[0].headers["dpop"] != calls[1].headers["dpop"]
        # Revoked: the next renewal is refused, and the bridge stops, saying why.
        bridge.grant = _grant(second, time.time() + 60)
        socket.close.set()
        await asyncio.wait_for(running, 5)
        assert "revoked" in bridge.stopped
        await bridge.aclose()

    monkeypatch.setattr("agent_teams.mentions.attach.RENEW_EARLY_S", 60.0)
    asyncio.run(run())


def test_ai_agents_not_answering_decides_nothing_until_the_token_ends(mentions_host: Any) -> None:
    key = proofs.MachineKey.generate()

    async def run() -> None:
        asked: list[int] = []
        now = [1000.0]

        async def renew() -> invites.Grant:
            asked.append(1)
            if len(asked) < 3:
                raise invites.InvitesRefused(
                    "ai-agents did not answer.", 0 if len(asked) == 1 else 503
                )
            return _grant("a.b.c", now[0] + 300)

        bridge = Bridge(
            "https://runtime.test", _grant("x.y.z", 1060.0), renew, key, clock=lambda: now[0]
        )
        slept: list[float] = []

        async def sleep(seconds: float) -> None:
            slept.append(seconds)
            now[0] += seconds

        import agent_teams.mentions.attach as attach

        real, attach.asyncio.sleep = attach.asyncio.sleep, sleep  # type: ignore[assignment]
        try:
            await bridge._renewed()
            assert (len(asked), bridge.grant.token, slept) == (3, "a.b.c", [5.0, 5.0])
            # Refused is refused at once; not answered past the token's end is the end.
            del asked[:]

            async def refused() -> invites.Grant:
                raise invites.InvitesRefused("Revoked.", 404)

            bridge._renew = refused
            with pytest.raises(invites.InvitesRefused, match="Revoked"):
                await bridge._renewed()

            async def down() -> invites.Grant:
                raise invites.InvitesRefused("ai-agents did not answer.", 0)

            bridge._renew = down
            bridge.grant = _grant("x.y.z", now[0] + 12)
            with pytest.raises(invites.InvitesRefused, match="did not answer"):
                await bridge._renewed()
        finally:
            attach.asyncio.sleep = real  # type: ignore[assignment]

    asyncio.run(run())
