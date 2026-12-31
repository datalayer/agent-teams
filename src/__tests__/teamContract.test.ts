/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * Tests for teamContract: the modes, the bounds and the team tools.
 *
 * Mirrors `tests/test_teams_contract.py` in this same package, which also
 * reads this module's source and holds every value in step with Python's.
 */

import { test, describe } from 'node:test';
import assert from 'node:assert/strict';

import {
  BOARD_LEASE_ENDING_S,
  BOARD_LEASE_S,
  BOARD_OPEN_ITEMS,
  BOARD_ROWS,
  BOARD_TOOLS,
  DEFAULT_MODE,
  EVENT_POLL_S,
  EVENT_TYPES,
  ITEM_STATES,
  MAX_CHAIN_TURNS,
  MAX_HOPS,
  MEMBER_STATUSES,
  MENTION_DEADLINE_S,
  MODES,
  OUTCOMES,
  REQUEST_STATES,
  SCOPES,
  TASK_CAPABLE,
  TASK_LIFETIME_S,
  TEAM_TOOLS,
  TEAM_WAIT_SECONDS,
  TURN_ENDING_S,
  WAKE_EVERY_S,
  WAKE_PENDING,
  WAKE_REPEAT_DAYS,
  WAKE_SESSION_PENDING,
  modeOf,
  told,
} from '../teamContract.js';
import type { TeamEvent } from '../teamContract.js';

describe('the modes', () => {
  test('a session is in team mode unless session mode is said', () => {
    assert.deepEqual(MODES, ['team', 'session']);
    assert.equal(DEFAULT_MODE, 'team');
    assert.equal(modeOf(undefined), 'team');
    assert.equal(modeOf(null), 'team');
    assert.equal(modeOf('session'), 'session');
  });

  test('no other word names a mode', () => {
    for (const bad of ['', 'shared', 'Team', 0, {}]) {
      assert.throws(() => modeOf(bad), /one of team, session/);
    }
  });
});

describe('the bounds', () => {
  test('a chain is 3 hops and 8 agent turns at most', () => {
    assert.equal(MAX_HOPS, 3);
    assert.equal(MAX_CHAIN_TURNS, 8);
  });

  test('a plain wait is 50 seconds, a task an hour', () => {
    assert.equal(TEAM_WAIT_SECONDS, 50);
    assert.equal(TASK_LIFETIME_S, 3600);
  });
});

describe('the team tools', () => {
  test('twelve tools, each under one of the two scopes', () => {
    assert.deepEqual(
      TEAM_TOOLS.map(tool => tool.name),
      [
        'team_join',
        'team_leave',
        'team_members',
        'team_read',
        'team_status',
        'team_wait',
        'team_ask',
        'team_send',
        'team_request_status',
        'team_reply',
        'team_wake',
        'team_stop',
      ],
    );
    assert.deepEqual(SCOPES, ['teams:read', 'teams:message']);
    for (const tool of TEAM_TOOLS) {
      assert.ok(SCOPES.includes(tool.scope), tool.name);
    }
  });

  test('what sends or changes a membership needs teams:message', () => {
    const message = TEAM_TOOLS.filter(tool => tool.scope === 'teams:message').map(tool => tool.name);
    assert.deepEqual(message, [
      'team_join',
      'team_leave',
      'team_ask',
      'team_send',
      'team_reply',
      'team_wake',
      'team_stop',
    ]);
  });

  test('team_wait and team_ask are the long work', () => {
    assert.deepEqual(TASK_CAPABLE, ['team_wait', 'team_ask']);
  });

  test('the events and the states', () => {
    assert.deepEqual(EVENT_TYPES, [
      'team.message',
      'team.member_status',
      'team.wake',
      'team.turn_ending',
      'board.item_ready',
      'board.lease_ending',
      'board.item_finished',
      'board.item_blocked',
      'team.wake_lost',
      'board.item_released',
    ]);
    assert.deepEqual(REQUEST_STATES, ['delivered', 'read', 'answered', 'refused']);
    assert.deepEqual(MEMBER_STATUSES, ['working', 'idle', 'blocked']);
  });
});

describe('following a session', () => {
  const event = (how: Partial<TeamEvent>): TeamEvent => ({
    type: 'team.message',
    session: 's',
    id: 'e1',
    cursor: 1,
    to: '',
    person: '',
    by: '',
    data: {},
    ...how,
  });

  test('a member is never told of its own act', () => {
    assert.equal(told(event({ by: 'A' }), 'A'), false);
    assert.equal(told(event({ by: 'A' }), 'B'), true);
    assert.equal(told(event({ to: 'A', by: 'A' }), 'A'), false);
  });

  test('an event for one member, or for a person, is told to no other agent', () => {
    assert.equal(told(event({ to: 'B' }), 'B'), true);
    assert.equal(told(event({ to: 'B' }), 'A'), false);
    assert.equal(told(event({ person: 'ann' }), 'A'), false);
  });

  test('events are read every five seconds at most, and a turn ends with a warning', () => {
    assert.equal(EVENT_POLL_S, 5);
    assert.equal(TURN_ENDING_S * 6, MENTION_DEADLINE_S);
  });
});

describe('wake-ups and the board', () => {
  test('the bounds of a wake-up', () => {
    assert.deepEqual(
      [WAKE_PENDING, WAKE_SESSION_PENDING, WAKE_EVERY_S, WAKE_REPEAT_DAYS],
      [10, 20, 300, 7],
    );
  });

  test('five board tools, none long work', () => {
    assert.deepEqual(
      BOARD_TOOLS.map(tool => [tool.name, tool.scope, tool.taskCapable]),
      [
        ['team_board_list', 'teams:read', false],
        ['team_board_add', 'teams:message', false],
        ['team_board_take', 'teams:message', false],
        ['team_board_update', 'teams:message', false],
        ['team_board_finish', 'teams:message', false],
      ],
    );
  });

  test('the lease, the states and the outcomes', () => {
    assert.equal(BOARD_LEASE_ENDING_S * 6, BOARD_LEASE_S);
    assert.deepEqual([BOARD_LEASE_S, BOARD_OPEN_ITEMS, BOARD_ROWS], [1800, 200, 50]);
    assert.deepEqual(ITEM_STATES, ['blocked', 'ready', 'in_progress', 'done']);
    assert.deepEqual(OUTCOMES, ['done', 'released', 'cancelled']);
  });
});
