/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * The contract of agent teams: the two modes of a session, the bounds of a
 * chain, the team tools, their scopes, events and states, wake-ups and the
 * board.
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
/** How long a member has to answer a message, in seconds: renewed by each progress post, and not running while the turn waits for a person's approval. */
export const MENTION_DEADLINE_S = 600;
/** How long before a turn's end its member is told (`team.turn_ending`), in seconds: a sixth of it. */
export const TURN_ENDING_S = 100;
/** The progress posts an agent makes on one message at most, before its one answer. */
export const ATTACHED_PROGRESS_POSTS = 3;
/** How long a message stays claimed for the agent it was sent to, in seconds. */
export const CLAIM_LEASE_S = 900;

/** The bound of a history in session mode, in tokens: past it, the past is read as one shared summary. */
export const SHARED_CONTEXT_TOKENS = 32000;
/** The characters one token is counted as, with no tokenizer: what turns a bound in tokens into characters. */
export const CHARS_PER_TOKEN = 4;
/** The longest text of a turn, in characters: the message as its agent is to read it, with the lines that say who asks. */
export const TURN_TEXT_CHARS = 32000;
/** The longest context of a turn, in characters: what was said in a shared session before the message, sent beside the text and never in it. `SHARED_CONTEXT_TOKENS * CHARS_PER_TOKEN`. None is sent to an agent of another account. */
export const TURN_CONTEXT_CHARS = 128000;
/** The most an agent takes for one turn, in characters: the context, the blank line between, and the text. */
export const TURN_CHARS = 160002;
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
export const TEAM_WAKE = 'team_wake';
export const TEAM_STOP = 'team_stop';

/** The tools of a session's board. */
export const BOARD_LIST = 'team_board_list';
export const BOARD_ADD = 'team_board_add';
export const BOARD_TAKE = 'team_board_take';
export const BOARD_UPDATE = 'team_board_update';
export const BOARD_FINISH = 'team_board_finish';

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
  { name: TEAM_WAKE, scope: 'teams:message', taskCapable: false },
  { name: TEAM_STOP, scope: 'teams:message', taskCapable: false },
];

/** The tools of a session's board, served beside the team tools. None is long work. */
export const BOARD_TOOLS: readonly TeamTool[] = [
  { name: BOARD_LIST, scope: 'teams:read', taskCapable: false },
  { name: BOARD_ADD, scope: 'teams:message', taskCapable: false },
  { name: BOARD_TAKE, scope: 'teams:message', taskCapable: false },
  { name: BOARD_UPDATE, scope: 'teams:message', taskCapable: false },
  { name: BOARD_FINISH, scope: 'teams:message', taskCapable: false },
];

/** The tools that are long work: a client that declares tasks follows them as one. */
export const TASK_CAPABLE: readonly string[] = TEAM_TOOLS.filter(tool => tool.taskCapable).map(
  tool => tool.name,
);

/**
 * The event a member follows to be told of a message for it or of the answer
 * to one it sent, the one that says what a member is doing, the one a wake-up
 * is, and the one that says a turn's time is nearly spent.
 */
export const EVENT_MESSAGE = 'team.message';
export const EVENT_MEMBER_STATUS = 'team.member_status';
export const EVENT_WAKE = 'team.wake';
export const EVENT_TURN_ENDING = 'team.turn_ending';
/** The events of the board: an item its assignee may take, a lease nearly spent, an item that ended, an item whose wait was cancelled. */
export const EVENT_ITEM_READY = 'board.item_ready';
export const EVENT_LEASE_ENDING = 'board.lease_ending';
export const EVENT_ITEM_FINISHED = 'board.item_finished';
export const EVENT_ITEM_BLOCKED = 'board.item_blocked';
/** What a person is told, once, of a wake-up that came while its member, an agent the platform runs, was not running: it is lost, and starts no agent. */
export const EVENT_WAKE_LOST = 'team.wake_lost';
/** What an item's creator is told, once, of an item its assignee was told of and did not take within `BOARD_LEASE_S`: it is ready for any member. */
export const EVENT_ITEM_RELEASED = 'board.item_released';
export type TeamEventType =
  | 'team.message'
  | 'team.member_status'
  | 'team.wake'
  | 'team.turn_ending'
  | 'board.item_ready'
  | 'board.lease_ending'
  | 'board.item_finished'
  | 'board.item_blocked'
  | 'team.wake_lost'
  | 'board.item_released';
export const EVENT_TYPES: readonly TeamEventType[] = [
  EVENT_MESSAGE,
  EVENT_MEMBER_STATUS,
  EVENT_WAKE,
  EVENT_TURN_ENDING,
  EVENT_ITEM_READY,
  EVENT_LEASE_ENDING,
  EVENT_ITEM_FINISHED,
  EVENT_ITEM_BLOCKED,
  EVENT_WAKE_LOST,
  EVENT_ITEM_RELEASED,
];
/** The events a session's log holds at most: a member whose cursor is older is told `truncated`, and repairs with `team_read`. */
export const EVENT_LOG_ROWS = 1000;
/** How long a member waits between two reads of its events, in seconds. */
export const EVENT_POLL_S = 5;

/**
 * An event, as a member is told it. Delivery is at least once: an event told
 * again has the same `id` and the same `cursor`.
 */
export interface TeamEvent {
  type: TeamEventType;
  /** The session it happened in. */
  session: string;
  /** What names it, the same each time it is told. */
  id: string;
  /** Its place in the session's log: what a member saves once it handled the event. `0` for a status, which is not logged. */
  cursor: number;
  /** The id of the one member it is for; `''` for every member, or for a person. */
  to: string;
  /** The person it is for, `''` for none: an app shows it, no agent is told. */
  person: string;
  /** The id of the agent whose act it tells, `''` for a person's or the platform's: that agent is never told of it. */
  by: string;
  /** What it says: ids and states, never the text of a message or of an item. */
  data: Record<string, unknown>;
}

/** The events after a member's cursor. */
export interface TeamFollowed {
  events: TeamEvent[];
  /** The cursor of the next read. */
  cursor: number;
  /** Whether events between the member's cursor and the first given are gone: it reads what it missed with `team_read`. */
  truncated: boolean;
  /** How long the member waits before it reads its events again, in seconds. */
  poll_after_s: number;
}

/** Whether a member is told of an event: never of its own act, of another member's event, or of a person's. */
export function told(event: TeamEvent, agentUid: string): boolean {
  if (event.by && event.by === agentUid) {
    return false;
  }
  if (event.to) {
    return event.to === agentUid;
  }
  return !event.person;
}

/** The wake-ups one member holds pending in one session at most, and one session in all. */
export const WAKE_PENDING = 10;
export const WAKE_SESSION_PENDING = 20;
/** The shortest time between two occurrences of a repeating wake-up, in seconds. */
export const WAKE_EVERY_S = 300;
/** How long a repeating wake-up runs unless a person renews it, in days. */
export const WAKE_REPEAT_DAYS = 7;
/** The longest note a member writes itself in a wake-up. */
export const WAKE_NOTE_CHARS = 1000;

/** What `team_wake` does. */
export type TeamWakeAction = 'set' | 'list' | 'end' | 'renew';

/** The input of `team_wake`. */
export interface TeamWakeIn {
  session: string;
  action?: TeamWakeAction;
  /** A delay (`in 20m`), a time with its timezone, an interval (`every 10m`) or a cron rule (`0 9 * * 1-5`). */
  when?: string;
  /** For an interval or a cron rule: the times before and after which it does not run. */
  start?: string;
  end?: string;
  /** The timezone of a time written with no offset, and of a cron rule. */
  timezone?: string;
  /** What the member writes for itself, handed to it when the wake-up comes. */
  note?: string;
  wake_id?: string;
  /** For a person: the member the wake-up is for. */
  member?: string;
}

/** One wake-up, as its member reads it. */
export interface TeamWakeUp {
  wake_id: string;
  member: string;
  when: string;
  /** Its next occurrence, ISO 8601 in UTC; `''` for one that waits for its member's next wait. */
  due: string;
  /** A repeating one: when it ends unless a person renews it; `''` otherwise. */
  ends: string;
  note: string;
}

/** How long a holder has an item, in seconds: renewed by each `team_board_update` and each progress post of its turn. */
export const BOARD_LEASE_S = 1800;
/** How long before a lease's end its holder is told (`board.lease_ending`), in seconds: a sixth of it. */
export const BOARD_LEASE_ENDING_S = 300;
/** The items not done one session's board holds at most. */
export const BOARD_OPEN_ITEMS = 200;
/** How long a done item stays on the board, in days. */
export const BOARD_DONE_DAYS = 30;
/** The labels of one item at most, and the items one item waits for at most. */
export const BOARD_LABELS = 10;
export const BOARD_BLOCKED_BY = 10;
/** The items one `team_board_list` answers at most. */
export const BOARD_ROWS = 50;
/** The longest title of an item. */
export const BOARD_TITLE_CHARS = 200;

/** The state of an item of the board. */
export type BoardItemState = 'blocked' | 'ready' | 'in_progress' | 'done';
export const ITEM_STATES: readonly BoardItemState[] = ['blocked', 'ready', 'in_progress', 'done'];
/** How an item ended: `released` gives it back, `ready` again. */
export type BoardOutcome = 'done' | 'released' | 'cancelled';
export const OUTCOMES: readonly BoardOutcome[] = ['done', 'released', 'cancelled'];

/** An item of the board, as a caller reads it. */
export interface BoardItem {
  item_id: string;
  /** Its place on the board: the cursor of a list. */
  seq: number;
  title: string;
  /** What is to be done, quoted under its provenance for an agent that neither made nor holds it. */
  text: string;
  state: BoardItemState;
  /** The id of the member it is meant for, `''`: any member takes it. */
  assignee: string;
  /** The id of the member that holds it under a lease, `''` for none. */
  holder: string;
  /** The ids of the items it waits for. */
  blocked_by: string[];
  labels: string[];
  /** Who made it, as the session shows them. */
  by: string;
  outcome: BoardOutcome | '';
  result: string;
  /** Who held it before it was given back. */
  note: string;
  /** For its holder: the seconds its lease has left. */
  lease_s: number;
  /** Who its holder waits for, while its lease does not run; `''` for nobody. */
  waits_for: string;
}

/** The input of `team_board_list`, and its output. */
export interface BoardListIn {
  session: string;
  state?: BoardItemState | '';
  assignee?: string;
  label?: string;
  after?: number;
}
export interface BoardListOut {
  items: BoardItem[];
  cursor: number;
  more: boolean;
}

/** The input of `team_board_add`: no field says the item's creator, its chain or the person it runs for. */
export interface BoardAddIn {
  session: string;
  title: string;
  text?: string;
  assignee?: string;
  blocked_by?: string[];
  labels?: string[];
  /** For an agent that adds it while it works on an item it holds. */
  for_item?: string;
  /** For a person: the message the item came from. */
  message_id?: string;
}

/** The input of `team_board_take`. */
export interface BoardTakeIn {
  session: string;
  item_id: string;
}

/** The input of `team_board_update`: a field left out changes nothing; with none, the holder renews its lease. */
export interface BoardUpdateIn {
  session: string;
  item_id: string;
  text?: string;
  labels?: string[];
  blocked_by?: string[];
  assignee?: string;
}

/** The input of `team_board_finish`. */
export interface BoardFinishIn {
  session: string;
  item_id: string;
  outcome?: BoardOutcome;
  result?: string;
}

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
  if (value === 'team' || value === 'session') {
    return value;
  }
  throw new Error(`A session's mode is one of ${MODES.join(', ')}: ${JSON.stringify(value)} is neither.`);
}
