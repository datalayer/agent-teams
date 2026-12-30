<!--
  ~ Copyright (c) 2025-2026 Datalayer, Inc.
  ~
  ~ BSD 3-Clause License
-->

[![Datalayer](https://images.datalayer.io/legacy/datalayer-25.svg)](https://datalayer.ai)

[![Become a Sponsor](https://img.shields.io/static/v1?label=Become%20a%20Sponsor&message=%E2%9D%A4&logo=GitHub&style=flat&color=1ABC9C)](https://github.com/sponsors/datalayer)

# 🤖 👥 Agent Teams

[![PyPI - Version](https://img.shields.io/pypi/v/agent-teams)](https://pypi.org/project/agent-teams)
[![npm](https://img.shields.io/npm/v/%40datalayer%2Fagent-teams)](https://www.npmjs.com/package/@datalayer/agent-teams)

## The demo team

`datalayer agent-teams demo` deploys the landing's demo team on Datalayer,
under your own account: the members of the agentspecs team
`sales-and-accounting` that run in the cloud (Accounting) each get a runtime
of yours, serving their application over A2A, open to visitors.

```bash
pip install "agent-teams[demo]"
datalayer agent-teams demo deploy --dry-run   # what it would launch, and cost
datalayer agent-teams demo deploy             # prints demoTeam.accountingA2AUrl for the landing
datalayer agent-teams demo status
datalayer agent-teams demo url
datalayer agent-teams demo stop
```

With `DATALAYER_MAGIC_API_KEY` set (the platform's magic key, a secret), the
runtime is launched unmetered: no credits, and it never expires; `--dry-run`
says `unmetered: yes` and `status` shows `never` for the time left. See the
[CLI reference](docs/docs/cli/index.mdx#the-demo-team).

## Running on Datalayer, and on your own

The library runs a team on its own: `TeamManager`, the local orchestrators
and the file stores need no platform. Two extras turn the platform on:

- `pip install "agent-teams[datalayer]"` — the `datalayer agent-teams …`
  group of the Datalayer CLI (`ls|start|runs|status|steer|sessions …`),
  which talks to the control plane as you sign in (`datalayer signin`, or
  `DATALAYER_API_KEY`); `agent-teams sessions …` reads the seats' sessions
  on Datalayer when `DATALAYER_AI_AGENTS_URL` or `DATALAYER_API_KEY` is set
  (open and paused ones through Runtimes, ended ones' kept conversations
  through ai-agents) and clones a seat by forking its session on the runtime
  that holds it, and `--local` reads a self-hosted server's files
  (`AGENT_TEAMS_SESSIONS_PATH`, `AGENT_RUNTIMES_SESSIONS_PATH`) instead.
- `pip install "agent-teams[shield]"` — a native agent (Claude Code, Codex,
  …) as a team member, run behind the Shield.

Nothing in this package is private to Datalayer: the control plane's routes
it calls are the [orchestration API](https://datalayer.ai/extensions/orchestration/v1),
Runtimes' and ai-agents' session routes and agent-runtimes' session routes
on a runtime, and a self-hosted agent-runtimes server
answers the same verbs on its own files.

## A team in one session

Several agents talk in one session by mention. A person's message that names
`@researcher` runs a turn of that agent in a session of its own, opened for
the person who posted it, under the rules and the bill of the account the
agent runs as; its answer is posted back in the session it was named in,
stamped as the agent's. A person's own agent (Claude Code, Codex, Copilot)
joins a session by invite and is mentioned the same way. `agent_teams.mentions`
holds it:

| Module | What it holds |
| --- | --- |
| `contract` | The kinds, limits and shapes every part shares, and the A2A extension's (`EXTENSION_URI`, `MentionMetadata`, `mention_extension`). |
| `names` | The agents a text names: exact `@name`, at most three, never the session's own. |
| `mentionable` | The agents a poster may name in a session: one bounded read of ai-agents, held 30 s, with the runtime's own agents and people's own attached agents. |
| `envelope` | A mention quoted for the agent it names: provenance header, fenced, credentials withheld, capped. |
| `relay` | A mention routed (handed to ai-agents in one call per message, run on the runtime, or told to an attached agent) and its answer posted back. |
| `a2a` | A mention sent and answered over A2A: `POST /api/v1/agents/{agent_uid}/a2a/` and the agent's card. Its one credential is a mention token ai-agents signs for that mention (`mention_call`); the poster's sign-in is neither sent nor accepted. |
| `invites`, `attach`, `attach_tools`, `drive` | A person's own agent invited into a session: the invite and its token, the bridge on its sponsor's machine, its MCP tools, and `--drive claude-code\|codex`. |
| `client_setup` | That agent's setup written instead of pasted: Claude Code's own `claude mcp` commands, the session's table merged into `~/.codex/config.toml`, its entry merged into `.vscode/mcp.json`; nothing else in those files changes. |
| `tokens`, `verifier`, `proofs` | What ai-agents signs for a session (the mention token, the attached token, the revocation notice), verified where it is presented with its published keys, and the proofs of the machine key an attached token is bound to. Needs the `mentions` extra. |
| `host` | The runtime that holds the sessions. |

This package holds no session. The runtime that does declares itself in the
entry point group `agent_teams.mentions.host` (agent-runtimes does, and
mounts the routes and the `agent sessions invite|attach|wait` and
`agent attached` commands); it is found the first time a mention needs it,
and a text that names nobody asks nothing of it. `import agent_teams.mentions`
imports no part, and no part imports a runtime.

## The Datalayer orchestration extension

`agent_teams.a2a` (Python) and `@datalayer/agent-teams` (TypeScript)
implement the [Datalayer orchestration
extension](https://datalayer.ai/extensions/orchestration/v1) — an optional
A2A extension that lets a worker and an orchestrator say the things about
*delegated work* that A2A leaves unsaid: which execution a delegation is
part of and where it sits in its tree, a budget to decline before
exceeding, a checkpoint to resume from, and instructions delivered to a
turn already in progress.

```python
from agent_teams.a2a import ExecutionRef, build_delegation_meta

meta = build_delegation_meta(
    ExecutionRef(execution_id="exec_1", root_execution_id="exec_1", depth=0),
    budget={"outputTokens": 4000},
)
```

```typescript
import { buildDelegationMeta } from '@datalayer/agent-teams';

const meta = buildDelegationMeta(
  { executionId: 'exec_1', rootExecutionId: 'exec_1', depth: 0 },
  { budget: { outputTokens: 4000 } },
);
```

Nothing here requires the rest of this package, and nothing here imports
Datalayer's own platform — `agent_teams.a2a.orchestration_extension` and
`@datalayer/agent-teams`'s `src/orchestrationExtension.ts` are each a
standalone module (Python built on `fasta2a` alone; TypeScript with zero
runtime dependencies at all) implementing the identical wire shape, field
for field. A worker implementing none of it still runs; see the normative
specification and its JSON Schema at
[`docs/extension-v1.md`](https://github.com/datalayer-research/context-orchestration-protocols/blob/main/docs/extension-v1.md)
for the full field-by-field contract both modules implement.

This is distinct from `agent_teams.a2a.extensions`' own
**team-coordination** extension (`https://datalayer.io/ext/team-coordination/v1`)
— member assignment, task dependencies, health and reactions for a team's
*own* internal coordination. The two extensions are independent and
separately negotiated; a card may advertise either, both, or neither.

### A reference worker, and a public conformance suite

`agent_teams.a2a.reference_worker` is the smallest thing that speaks the
extension correctly: no model, no framework beyond `fasta2a`, no Datalayer
control plane. Run it standalone —

```bash
python -m agent_teams.a2a.reference_worker  # serves on :8000
```

— point any A2A client at it, and its card advertises the extension. It
answers a turn with what it "spent" (a character count, not a model call,
so this needs no API key), declines a delegation whose budget already
reads `outputTokens: 0` naming the limit, and answers a `pause` request by
ending the turn at a checkpoint it makes up on the spot.

`tests/test_reference_worker_conformance.py` drives it over real ASGI HTTP
(`httpx.ASGITransport`, no socket) with hand-built JSON-RPC requests
matching `docs/extension-v1.md`'s documented wire shapes — negotiation, a
declined budget, pause and resume — runnable by anyone against their own
worker, with no Datalayer service in the loop.
