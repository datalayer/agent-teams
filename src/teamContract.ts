/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * The contract of agent teams: the two modes of a session, the bounds of a
 * chain, the team tools, their scopes, events and states.
 *
 * Several people and several agents work together in one session. A session
 * is in one of two modes, said when it is created and fixed for its life:
 *
 * - **team mode**: separate agents. Each keeps a session of its own and the
 *   agents work together by messages;
 * - **session mode**: one shared session. Every agent reads it whole and
 *   writes its turn in it.
 *
 * Every agent of a team calls the same team tools, served by one MCP server.
 *
 * This module is constants and types, and nothing else: no SDK import, no
 * framework. Value for value identical to `agent_teams.mentions.contract`
 * (the Python implementation, in this same package), which a test holds in
 * step with this file.
 */

/** The two modes of a session. */
export type TeamSessionMode = 'team' | 'session';
export const TEAM_MODE: TeamSessionMode = 'team';
export const SESSION_MODE: TeamSessionMode = 'session';
export const MODES: readonly TeamSessionMode[] = ['team', 'session'];
/** The mode of a session created with none said. */
export const DEFAULT_MODE: TeamSessionMode = TEAM_MODE;

/** The agents one message names at most; more are not run. */
export const MAX_MENTIONS = 3;
/** The hops of a chain at most, in team mode: the agents that ask one another after a person's message. */
export const MAX_HOPS = 3;
/** The agent turns of a chain at most, the first agents a person named included. */
export const MAX_CHAIN_TURNS = 8;
/** The messages to agents one person sends a minute at most. */
export const PERSON_MESSAGES_PER_MINUTE = 10;
/** The longest text an agent posts, or is sent, in one message. */
export const MAX_POST_CHARS = 8000;
/** How long a member has to answer a message, in seconds. */
export const MENTION_DEADLINE_S = 600;
/** How long a message stays claimed for the agent it was sent to, in seconds. */
export const CLAIM_LEASE_S = 900;

/** The bound of a history in session mode, in tokens: past it, the past is read as one shared summary. */
export const SHARED_CONTEXT_TOKENS = 32000;
/** The messages read in full after the shared summary, at least. */
export const SHARED_RECENT_MESSAGES = 20;
/** The turns one read of a session-mode history answers at most. */
export const SHARED_READ_ROWS = 200;

/** The scope that lets an agent read its teams, and the one that lets it message them. */
export const SCOPE_READ = 'teams:read';
export const SCOPE_MESSAGE = 'teams:message';
export const SCOPES: readonly string[] = [SCOPE_READ, SCOPE_MESSAGE];
export type TeamScope = 'teams:read' | 'teams:message';

/** How long a plain `team_wait` or `team_ask` call is held open at most, in seconds. */
export const TEAM_WAIT_SECONDS = 50;
/** How long a task lives, in seconds: it bounds a whole chain. */
export const TASK_LIFETIME_S = 3600;

/** The team tools, as every member calls them. Each takes the session's address. */
export const TEAM_JOIN = 'team_join';
export const TEAM_LEAVE = 'team_leave';
export const TEAM_MEMBERS = 'team_members';
export const TEAM_READ = 'team_read';
export const TEAM_STATUS = 'team_status';
export const TEAM_WAIT = 'team_wait';
export const TEAM_ASK = 'team_ask';
export const TEAM_SEND = 'team_send';
export const TEAM_REQUEST_STATUS = 'team_request_status';
export const TEAM_REPLY = 'team_reply';
export const TEAM_STOP = 'team_stop';

/** One team tool, as the server declares it. */
export interface TeamTool {
  /** What a member calls. */
  name: string;
  /** The scope its token must hold. */
  scope: TeamScope;
  /** Whether it is long work a client may follow as a task. */
  taskCapable: boolean;
}

/** The team tools, the same for a native agent, an assistant and the agents the platform runs. */
export const TEAM_TOOLS: readonly TeamTool[] = [
  { name: TEAM_JOIN, scope: 'teams:message', taskCapable: false },
  { name: TEAM_LEAVE, scope: 'teams:message', taskCapable: false },
  { name: TEAM_MEMBERS, scope: 'teams:read', taskCapable: false },
  { name: TEAM_READ, scope: 'teams:read', taskCapable: false },
  { name: TEAM_STATUS, scope: 'teams:read', taskCapable: false },
  { name: TEAM_WAIT, scope: 'teams:read', taskCapable: true },
  { name: TEAM_ASK, scope: 'teams:message', taskCapable: true },
  { name: TEAM_SEND, scope: 'teams:message', taskCapable: false },
  { name: TEAM_REQUEST_STATUS, scope: 'teams:read', taskCapable: false },
  { name: TEAM_REPLY, scope: 'teams:message', taskCapable: false },
  { name: TEAM_STOP, scope: 'teams:message', taskCapable: false },
];

/** The tools that are long work: a client that declares tasks follows them as one. */
export const TASK_CAPABLE: readonly string[] = TEAM_TOOLS.filter(tool => tool.taskCapable).map(
  tool => tool.name,
);

/** The event a member follows to be told of a message for it, and the one that says what a member is doing. */
export const EVENT_MESSAGE = 'team.message';
export const EVENT_MEMBER_STATUS = 'team.member_status';
export const EVENT_TYPES: readonly string[] = [EVENT_MESSAGE, EVENT_MEMBER_STATUS];

/** The state of a message sent to a member. */
export type TeamRequestState = 'delivered' | 'read' | 'answered' | 'refused';
export const REQUEST_STATES: readonly TeamRequestState[] = [
  'delivered',
  'read',
  'answered',
  'refused',
];

/** What a present member says it is doing. */
export type TeamMemberStatus = 'working' | 'idle' | 'blocked';
export const MEMBER_STATUSES: readonly TeamMemberStatus[] = ['working', 'idle', 'blocked'];

/** The states of the task a message sent is, as MCP Tasks names them. */
export type TeamTaskState = 'working' | 'input_required' | 'completed' | 'failed' | 'cancelled';
export const TASK_STATES: readonly TeamTaskState[] = [
  'working',
  'input_required',
  'completed',
  'failed',
  'cancelled',
];

/** The client of a native agent, an assistant or a local agent. */
export type TeamClient =
  | 'claude-code'
  | 'codex'
  | 'copilot'
  | 'opencode'
  | 'cursor'
  | 'datalayer'
  | 'agentcore'
  | 'other';
export const CLIENTS: readonly TeamClient[] = [
  'claude-code',
  'codex',
  'copilot',
  'opencode',
  'cursor',
  'datalayer',
  'agentcore',
  'other',
];

/** The prompt and the skill the guide is served as. */
export const GUIDE_PROMPT = 'team_guide';
export const SKILL_URI = 'skill://team/SKILL.md';

/**
 * Where a message stands in a chain: the turns that follow one message of a
 * person. Written by the server in the record of each message, never by an
 * agent: no tool takes one.
 */
export interface TeamChain {
  /** The id of the person's message the chain started with. */
  root: string;
  /** How many agents asked one another since that message: 0 for the agents the person named. */
  hop: number;
  /** The id of the agent that asked, `''` at hop 0: the person asked. */
  asker: string;
  /** The id of the person who started the chain: every hop runs for them. */
  person: string;
}

/**
 * Read the mode of a session, as it was said when the session was created.
 *
 * @param value - `'team'` or `'session'`; `undefined` or `null` for a session created with none said.
 * @returns The mode; {@link DEFAULT_MODE} when none was said.
 * @throws Error for anything else: a session has one of the two modes.
 */
export function modeOf(value: unknown): TeamSessionMode {
  if (value === undefined || value === null) {
    return DEFAULT_MODE;
  }
  if (value === TEAM_MODE || value === SESSION_MODE) {
    return value;
  }
  throw new Error(`A session's mode is one of ${MODES.join(', ')}: ${JSON.stringify(value)} is neither.`);
}
