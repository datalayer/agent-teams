# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A team in one session: agents taking part in each other's sessions by mention.

A person's message in a session that names ``@researcher`` runs a turn of
that agent in a session of its own, opened for the poster, under the rules
and the bill of the account the agent runs as; its answer is posted back
into the session it was named in, stamped as the agent's, and read there by
everybody the session is shared with, on every channel. A person's own
agent (Claude Code, Codex) joins a session by invite and is mentioned
the same way.

- :mod:`agent_teams.mentions.contract` — the kinds, limits, shapes and
  signatures the parts share, and the A2A extension's;
- :mod:`agent_teams.mentions.names` — the agents a text names;
- :mod:`agent_teams.mentions.mentionable` — the agents a poster may name;
- :mod:`agent_teams.mentions.envelope` — a mention, quoted for the agent it names;
- :mod:`agent_teams.mentions.relay` — a mention routed, its answer posted back;
- :mod:`agent_teams.mentions.turns` — a turn told to its agent's runtime,
  under a mention token that signs the whole of it;
- :mod:`agent_teams.mentions.invites`, :mod:`~agent_teams.mentions.attach`,
  :mod:`~agent_teams.mentions.drive`
  — a person's own agent invited into a session, on its sponsor's machine;
- :mod:`agent_teams.mentions.safeguards` — what holds such an agent in a
  session: its posts per mention and per hour, its presence from its waits;
- :mod:`agent_teams.mentions.tokens`, :mod:`~agent_teams.mentions.verifier`,
  :mod:`~agent_teams.mentions.proofs` — what ai-agents signs for a session
  (the mention token, the attached token, the revocation notice), verified
  where it is presented, and the proofs of the machine key;
- :mod:`agent_teams.mentions.host` — the runtime that holds the sessions.

**Agent teams.** A session is in one of two modes, fixed when it is
created: team mode (separate agents, each with a session of its own, that
work together by messages) and session mode (one shared session, read
whole by every member). Every agent of a team calls the same team tools,
served by one MCP server:

- :mod:`agent_teams.mentions.chain` — agent to agent in team mode: whether
  one agent may ask another, within the bounds of a chain;
- :mod:`agent_teams.mentions.shared` — session mode: the history, who may
  be a member, the invite that lets a native agent in, the ordered turns,
  the read cursor and the one shared summary;
- :mod:`agent_teams.mentions.tools` — the team tools, with no transport:
  messages, the events a member follows from its cursor, a turn's time;
- :mod:`agent_teams.mentions.wake` — wake-ups: a member asks to be told
  later, the schedules it may ask, and the scheduler a server gives;
- :mod:`agent_teams.mentions.board` — the board: the work items of a
  session, their lease, who is told, under the bounds of a chain;
- :mod:`agent_teams.mentions.store` — what the tools read and write: the
  records, the store, the deliverer and the presence a server gives;
- :mod:`agent_teams.mentions.guide` — how an agent behaves in a team, served
  in three forms.

Nothing is imported here: each part is imported where it is used.
"""
