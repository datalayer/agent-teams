# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Datalayer Agent Teams — orchestrate teams of AI agent runtimes.

Public API
----------

Types & Models
~~~~~~~~~~~~~~
.. autosummary::
    TeamConfig
    TeamState
    TeamStatus
    AgentMemberConfig
    AgentMemberState
    TaskDefinition
    TaskResult
    TaskStatus
    ExecutionMode
    TeamEvent

Protocol
~~~~~~~~
.. autosummary::
    CoordinationMessage
    TeamChannel
    InMemoryChannel

Orchestration
~~~~~~~~~~~~~
.. autosummary::
    BaseOrchestrator
    SupervisorOrchestrator
    SequentialOrchestrator
    ParallelOrchestrator

Manager
~~~~~~~
.. autosummary::
    TeamManager

App
~~~
.. autosummary::
    create_app
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

from .__version__ import __version__

# Every name below is imported from its module when first used: `import
# agent_teams` (which the CLI plugin pays for its version, at every `agent
# --help`) loads none of them, nor pydantic, nor FastAPI.

#: Each public name and the module of this package that holds it.
_EXPORTS: dict[str, str] = {
    "AgentMemberConfig": ".types",
    "AgentMemberState": ".types",
    "ApprovalPolicy": ".types",
    "Artifact": ".types",
    "AssignTaskRequest": ".types",
    "CreateTeamRequest": ".types",
    "EventType": ".types",
    "ExecutionMode": ".types",
    "MemberStatus": ".types",
    "NotificationConfig": ".types",
    "OrchestrationProtocol": ".types",
    "OutputConfig": ".types",
    "SupervisorConfig": ".types",
    "TaskDefinition": ".types",
    "TaskPriority": ".types",
    "TaskResult": ".types",
    "TaskStatus": ".types",
    "TeamConfig": ".types",
    "TeamEvent": ".types",
    "TeamMetrics": ".types",
    "TeamState": ".types",
    "TeamStatus": ".types",
    "TeamSummary": ".types",
    "UpdateTeamRequest": ".types",
    "ValidationConfig": ".types",
    "InMemoryChannel": ".protocol.channel",
    "TeamChannel": ".protocol.channel",
    "CoordinationMessage": ".protocol.messages",
    "MemberHeartbeat": ".protocol.messages",
    "MemberStatusUpdate": ".protocol.messages",
    "MessageType": ".protocol.messages",
    "TaskAssignment": ".protocol.messages",
    "TaskDelegation": ".protocol.messages",
    "TaskResultMessage": ".protocol.messages",
    "TeamBroadcast": ".protocol.messages",
    "TeamCommand": ".protocol.messages",
    "ArtifactStore": ".state.artifact_store",
    "InMemoryArtifactStore": ".state.artifact_store",
    "SharedTaskList": ".state.task_list",
    "BaseOrchestrator": ".orchestration.base",
    "MemberProxy": ".orchestration.base",
    "OrchestratorContext": ".orchestration.base",
    "ParallelOrchestrator": ".orchestration.parallel",
    "SequentialOrchestrator": ".orchestration.sequential",
    "SupervisorOrchestrator": ".orchestration.supervisor",
    "HealthConfig": ".health",
    "HealthMonitor": ".health",
    "HealthState": ".health",
    "MemberHealth": ".health",
    "Hook": ".hooks",
    "HookEvent": ".hooks",
    "HookRegistry": ".hooks",
    "HookResult": ".hooks",
    "ReactionAction": ".reactions",
    "ReactionConfig": ".reactions",
    "ReactionEngine": ".reactions",
    "ReactionPriority": ".reactions",
    "ReactionState": ".reactions",
    "ReactionTrigger": ".reactions",
    "TeamManager": ".manager",
    "create_app": ".app",
    "ORCHESTRATION_EXTENSION_URI": ".a2a",
    "STEER_METHOD": ".a2a",
    "Budget": ".a2a",
    "ExecutionRef": ".a2a",
    "Usage": ".a2a",
    "build_delegation_meta": ".a2a",
    "error_meta": ".a2a",
    "extension_agent_extension": ".a2a",
    "is_extension_active": ".a2a",
    "paused_meta": ".a2a",
    "read_delegation_meta": ".a2a",
    "read_usage_meta": ".a2a",
    "steer_notification": ".a2a",
    "usage_meta": ".a2a",
}

#: The team-coordination extension: exported when fasta2a is installed.
_A2A_EXPORTS: dict[str, str] = {
    "TEAM_COORDINATION_URI": ".a2a",
    "agent_extension": ".a2a",
    "extract_team_metadata": ".a2a",
    "is_team_extension_active": ".a2a",
    "make_health_metadata": ".a2a",
    "make_reaction_metadata": ".a2a",
    "make_task_metadata": ".a2a",
}

#: The legacy A2A team app: exported when fasta2a's message shape is the one it
#: is written for (see `a2a/__init__.py`).
_A2A_APP_EXPORTS: dict[str, str] = {
    "A2AChannel": ".a2a",
    "A2ATeamApp": ".a2a",
    "CompositeChannel": ".a2a",
    "TeamMemberWorker": ".a2a",
    "TeamTaskStorage": ".a2a",
    "create_a2a_team_app": ".a2a",
}


def _importable(names: dict[str, str]) -> bool:
    """Whether every name of an optional group is there: `.a2a` imports without
    fasta2a (it catches its own optional imports), so the module alone says nothing."""
    try:
        modules = {module: import_module(module, __name__) for module in set(names.values())}
    except ImportError:
        return False
    return all(hasattr(modules[module], name) for name, module in names.items())


def __getattr__(name: str) -> Any:
    if name == "__all__":
        # Read by `from agent_teams import *` only: the optional exports are
        # tried then, not at import.
        listed = ["__version__", *_EXPORTS]
        for optional in (_A2A_EXPORTS, _A2A_APP_EXPORTS):
            if _importable(optional):
                listed.extend(optional)
        globals()["__all__"] = listed
        return listed
    module = _EXPORTS.get(name) or _A2A_EXPORTS.get(name) or _A2A_APP_EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    try:
        value = getattr(import_module(module, __name__), name)
    except ImportError as error:
        if name in _EXPORTS:
            raise
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}: {error}") from error
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *_EXPORTS, *_A2A_EXPORTS, *_A2A_APP_EXPORTS})


if TYPE_CHECKING:
    from .types import (
        AgentMemberConfig,
        AgentMemberState,
        ApprovalPolicy,
        Artifact,
        AssignTaskRequest,
        CreateTeamRequest,
        EventType,
        ExecutionMode,
        MemberStatus,
        NotificationConfig,
        OrchestrationProtocol,
        OutputConfig,
        SupervisorConfig,
        TaskDefinition,
        TaskPriority,
        TaskResult,
        TaskStatus,
        TeamConfig,
        TeamEvent,
        TeamMetrics,
        TeamState,
        TeamStatus,
        TeamSummary,
        UpdateTeamRequest,
        ValidationConfig,
    )
    from .protocol.channel import (
        InMemoryChannel,
        TeamChannel,
    )
    from .protocol.messages import (
        CoordinationMessage,
        MemberHeartbeat,
        MemberStatusUpdate,
        MessageType,
        TaskAssignment,
        TaskDelegation,
        TaskResultMessage,
        TeamBroadcast,
        TeamCommand,
    )
    from .state.artifact_store import (
        ArtifactStore,
        InMemoryArtifactStore,
    )
    from .state.task_list import (
        SharedTaskList,
    )
    from .orchestration.base import (
        BaseOrchestrator,
        MemberProxy,
        OrchestratorContext,
    )
    from .orchestration.parallel import (
        ParallelOrchestrator,
    )
    from .orchestration.sequential import (
        SequentialOrchestrator,
    )
    from .orchestration.supervisor import (
        SupervisorOrchestrator,
    )
    from .health import (
        HealthConfig,
        HealthMonitor,
        HealthState,
        MemberHealth,
    )
    from .hooks import (
        Hook,
        HookEvent,
        HookRegistry,
        HookResult,
    )
    from .reactions import (
        ReactionAction,
        ReactionConfig,
        ReactionEngine,
        ReactionPriority,
        ReactionState,
        ReactionTrigger,
    )
    from .manager import (
        TeamManager,
    )
    from .app import (
        create_app,
    )
    from .a2a import (
        ORCHESTRATION_EXTENSION_URI,
        STEER_METHOD,
        Budget,
        ExecutionRef,
        Usage,
        build_delegation_meta,
        error_meta,
        extension_agent_extension,
        is_extension_active,
        paused_meta,
        read_delegation_meta,
        read_usage_meta,
        steer_notification,
        usage_meta,
        TEAM_COORDINATION_URI,
        agent_extension,
        extract_team_metadata,
        is_team_extension_active,
        make_health_metadata,
        make_reaction_metadata,
        make_task_metadata,
        A2AChannel,
        A2ATeamApp,
        CompositeChannel,
        TeamMemberWorker,
        TeamTaskStorage,
        create_a2a_team_app,
    )
