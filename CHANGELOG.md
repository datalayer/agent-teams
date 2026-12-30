<!--
  ~ Copyright (c) 2025-2026 Datalayer, Inc.
  ~
  ~ BSD 3-Clause License
-->

# Changelog

## Unreleased

- **The demo team reads the catalogue as it is published (`agent-teams demo`):** a member names its `agent`, read from `agentspecs.agents`; a runtime is configured at `/api/v1/agents/configure` with `agentspec`, and starts with the `assistant` spec. Needs `agent-runtimes>=1.14.24` and `agentspecs>=0.5.49` (the `demo` extra).

## 1.1.11

- **A team session's tokens (`agent_teams.mentions.tokens`):** the shapes of what ai-agents signs for a session, each a frozen dataclass: the mention token (`MentionToken`, `mention+jwt`, 60 s, for one agent, one message and one text), the attached token (`AttachedToken`, `attached+jwt`, 5 minutes, for one session, bound to the key of the machine through `cnf.jkt`) and the revocation notice (`RevocationNotice`, `revocation+jwt`, 60 s). The claim names, the audiences (`agent_audience`, `session_audience`), the `typ` values and the lifetimes are said there once; the module imports the standard library only.
- **Verified where they are presented (`agent_teams.mentions.verifier`):** `verify` and `verify_async` read a token with ai-agents' published keys (`PublishedKeys`: held by `kid`, one read at most every 30 seconds, a failed read keeps the keys held) and refuse, in a sentence (`TokenRefused`), any algorithm but EdDSA, a header naming its own key, another kind, issuer or audience, an expired token, one from the future, a life too long, a missing `jti`. No call per token: a verification is one signature check, about a tenth of a millisecond.
- **Proof of possession (`agent_teams.mentions.proofs`):** the machine key (`MachineKey`, Ed25519, written only where the caller says), a DPoP proof for an HTTP call (`http_proof`, `verify_http_proof`), a proof over the runtime's nonce for the socket hello (`hello_proof`, `verify_hello_proof`), and a bounded memory of the proofs seen (`ReplaySet`).
- **A mention is handed over with a mention token, never the poster's sign-in (`agent_teams.mentions.a2a`):** `mention_call` builds the A2A call ai-agents sends from the mention and a signer, with the token as its one credential; `answer` takes that token and nothing else, verifies it locally, and refuses in a sentence a person's sign-in (401), a token for another agent (403) or for an agent the runtime is not the deployment of (404), for another message or text (401), expired (401), presented already (409), and every mention while the runtime does not know where the keys are published (503). The session is opened for the poster the token names. **Breaking for a host:** `Host.mention_turn` receives the verified `MentionToken` after the request (`mention_turn(agent_uid, request, mention, said, text, context_id, event_id)`), and a host says `session_keys_url()` and `runs_agent(agent_uid)`. A mention token's `jti` is the turn's id (`team:<session>:<message>:<agent>`).
- **The `mentions` extra** installs `cryptography`, imported at the first verification.

## 1.1.10

- **A team in one session (`agent_teams.mentions`):** who may be named in a session, a mention routed to the agent it names and quoted for it, its answer posted back, the A2A extension a mention is sent with, and a coding agent (Claude Code, Codex) invited into a session with its bridge, its MCP tools and `--drive`. Moved from agent-runtimes, which stays the host: it declares itself in the entry point group `agent_teams.mentions.host`, and this package imports no runtime. `ONLY_FOR`, `RELAYED`, `reader_key` and `only_for_of` are the contract's; The identifiers said on the wire are the contract's constants: the extension `https://datalayer.ai/extensions/agent-teams/v1`, the op `team_mention`, a turn's id `team:<session>:<message>:<agent>`.

## 1.1.9

- **`from agent_teams import *` on a core-only install:** `agent_teams.a2a` imports without fasta2a (it catches its own optional imports), so `__all__` listed names it did not have, such as `A2AChannel`, and the wildcard import raised AttributeError. An optional group is listed only when every one of its names is there. Needs `datalayer_reactor>=1.5.13`.

## 1.1.8

- **Faster `agent --help`:** the plugin lists `agent teams` (and `datalayer agent-teams`) by its name and line through the reactor's `add_lazy_typer`; `agent_teams.cli` is imported when one of its commands runs. `import agent_teams` imports each public name from its module when first used. Needs `datalayer_reactor>=1.5.12`.

## 1.1.7

- **`agent teams`:** the `agent` CLI of agent-runtimes gets this program as `agent teams …` through its `agent.cli` plugin group (`agent_plugin`), the same application as `agent-teams`.
- **`agent-teams server`, not `serve`:** the API server's command; `serve` is no command and has no alias.
- **Listing commands are `ls`**, the commands and options list alphabetically (reactor's Typer), the Accountant by its plain id (`accountant`), an AgentCore seat asked at the relay's `/agents` route on a ULID session, and a team's seats read as sessions of agents on runtimes.

## 1.1.6

- **agent-runtimes 1.8.0's names**: the demo team launches through `agent_runtimes.agent` (was `agent_runtimes.loop`), and the docs, help and errors name the `agent` CLI (`agent apps run`, `agent sessions list|import`). The `demo` extra requires `agent-runtimes>=1.8.0`.

## 1.1.5

- **A self-hosted run whose process is gone is ended, and its seats' sessions with it.** A run's file says which process holds it while it is open (`held_by`: its pid, the machine as a digest); a run said `open` whose process is gone from this machine — it crashed, the machine restarted — is `ended` as its file is read (`agent-teams sessions list|show --local`), each seat's session with it, by the run. Nothing is deleted: an ended run is cloned or exported. The same rule as the platform's record and `loop sessions` keep: a paused session is always resumable.
- **Resuming an ended team session names the command that clones it, whole**: `agent-teams sessions resume <run>` of an ended run says *clone it to go on from it (`agent-teams sessions clone <run>`)*, the run named. On Datalayer a seat's session now ends with its run whichever way the run ended — a failed one too — and `loop sessions` no longer lists it; `agent-teams sessions list --all` still lists ended runs, to clone or export.

## 1.1.4

- **A team's seat session is opened with a ULID**, as every session the platform opens; sessions opened before keep their uids.
- **A seat on AWS AgentCore**: a member named by its Datalayer deployment (`agentcore_deployment`) is asked over A2A through Datalayer's relay, the seat's session as the A2A context.
- **A cloned or imported team session gets its run, and a seat is swapped on Datalayer** (MH-25, MH-39, MH-40): `agent-teams sessions resume` of a team session kept as a file opens a new root execution of the team through the control plane's `executions.from-session`, carrying each seat's session uid (`--goal`, else the kept title; the file then names the run); `agent-teams sessions swap` asks the control plane's `executions.swap-seat`, which swaps the seat's session where it is — on its runtime, or in the record between tasks — and tells the supervisor; the verb says the sentence the new agent is told and whether the supervisor was told. The two *not built yet* sentences are gone.
- **A team run is a session** (MH-22, MH-23, MH-41): one run of a team owns one session per seat, opened at the seat's first task and kept until the run ends; `agent-teams sessions list|show|resume|swap|clone|export|import|end` act on it with the same names as `loop sessions …` (`--local` for a self-hosted server's files), the run's state read from the execution's and the seats' sessions from the record; `agent-teams status` gains each seat's session line; `docs/docs/sessions/` documents each verb with its refusal sentences. A harness member keeps one ACP session for the run (`HarnessRunner`), loaded again with `session/load` in another process when the agent advertises it, the start-over said otherwise.
- **A team run is extended through the reactor** (MH-F07): `teams.member.runner` (one contribution per member kind — `model`, `harness`, `a2a`) and `teams.session.orchestration` (`sequential`, `parallel`, `supervisor`; `graph` is refused in a sentence, no longer served by `supervisor` in its place). `TeamManager(platform=…)` reads both from a reactor platform (`agent_teams.plugins.teams_platform`); the constructor's `member_run_factory` and `harness_run_factory` and `set_member_run_factory` are gone; `create_app()`'s stub is a plugin. The orchestration owns the run's seat sessions and fires `session-open|resume|swap|clone|export|import|end` on the team's `HookRegistry`; a hook that disallows refuses the operation in its sentence; `post-team-stop` ends the seats' sessions.
- The sequential runner answers a task's last failure in its sentence, not *Exhausted all retries*.
- `datalayer_reactor` is a dependency; the `agent-teams` extension is advertised under `datalayer.reactor.extensions`.

- A team member may be a **coding agent** (SHIELD SH-45): `AgentMemberConfig.harness` names one of the catalogue (Claude Code, Codex, …), never with an endpoint, a spec, an MCP server, tools or a prompt (refused at load: the agent brings its own, the Shield decides them). `agent_teams.harness.harness_run_factory(workspace, policy=…, commands=…)` runs it behind `agent-shield run` over stdio, a session per task in the member's own folder, the agent's words its answer; a permission the Shield would ask a person for is refused (`reject`), nobody watching a team run. `TeamManager(harness_run_factory=…)`; a team with a harness member and no such runner is refused at start. The `shield` extra (`datalayer-agent-shield>=0.2.2,<0.3`). `tests/test_harness_member.py` (4) on a small ACP agent of the tests.
