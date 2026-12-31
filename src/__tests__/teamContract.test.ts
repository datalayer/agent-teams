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
  DEFAULT_MODE,
  EVENT_TYPES,
  MAX_CHAIN_TURNS,
  MAX_HOPS,
  MEMBER_STATUSES,
  MODES,
  REQUEST_STATES,
  SCOPES,
  TASK_CAPABLE,
  TASK_LIFETIME_S,
  TEAM_TOOLS,
  TEAM_WAIT_SECONDS,
  modeOf,
} from '../teamContract.js';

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
  test('eleven tools, each under one of the two scopes', () => {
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
      'team_stop',
    ]);
  });

  test('team_wait and team_ask are the long work', () => {
    assert.deepEqual(TASK_CAPABLE, ['team_wait', 'team_ask']);
  });

  test('the events and the states', () => {
    assert.deepEqual(EVENT_TYPES, ['team.message', 'team.member_status']);
    assert.deepEqual(REQUEST_STATES, ['delivered', 'read', 'answered', 'refused']);
    assert.deepEqual(MEMBER_STATUSES, ['working', 'idle', 'blocked']);
  });
});
