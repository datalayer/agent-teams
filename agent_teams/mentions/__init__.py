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
- :mod:`agent_teams.mentions.a2a` — a mention answered over A2A;
- :mod:`agent_teams.mentions.invites`, :mod:`~agent_teams.mentions.attach`,
  :mod:`~agent_teams.mentions.attach_tools`, :mod:`~agent_teams.mentions.drive`
  — a person's own agent invited into a session, on its sponsor's machine;
- :mod:`agent_teams.mentions.safeguards` — what holds such an agent in a
  session: its posts per mention and per hour, its presence from its waits;
- :mod:`agent_teams.mentions.tokens`, :mod:`~agent_teams.mentions.verifier`,
  :mod:`~agent_teams.mentions.proofs` — what ai-agents signs for a session
  (the mention token, the attached token, the revocation notice), verified
  where it is presented, and the proofs of the machine key;
- :mod:`agent_teams.mentions.host` — the runtime that holds the sessions.

Nothing is imported here: each part is imported where it is used.
"""
