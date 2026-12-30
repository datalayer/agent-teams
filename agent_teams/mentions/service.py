# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Where ai-agents answers: the one service that knows every deployment.

Who may be mentioned, a mention handed to the agents of other runtimes, and
the invites of a session are each one request to it, signed with the
person's own token.
"""

from __future__ import annotations

__all__ = ["AGENTS_API", "ai_agents_url"]

#: The path of ai-agents' agents API, under its address.
AGENTS_API = "/api/ai-agents/v1/agents"


def ai_agents_url() -> str:
    """
    Say the address of ai-agents, as the environment configures it.

    Returns
    -------
    str
        Its address, no trailing slash; ``""`` when none is configured.

    Raises
    ------
    RuntimeError
        When Datalayer's core, which reads it, is not installed.
    """
    try:
        from datalayer_core.utils.urls import DatalayerURLs
    except ImportError:
        raise RuntimeError(
            "The address of ai-agents is read by Datalayer's core: "
            "`pip install 'agent-teams[datalayer]'`."
        ) from None
    return str(getattr(DatalayerURLs.from_environment(), "ai_agents_url", "") or "").rstrip("/")
