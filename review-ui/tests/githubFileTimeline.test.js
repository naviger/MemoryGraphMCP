import test from 'node:test';
import assert from 'node:assert/strict';
import { buildFileTimeline } from '../src/githubFileTimeline.js';

test('file history follows renames and keeps co-change evidence with the originating PR', () => {
  const events = [
    { kind: 'pull', ref: '1', timestamp: '2026-11-01T12:00:00Z' },
    { kind: 'pull', ref: '2', timestamp: '2026-11-02T12:00:00Z' },
    { kind: 'pull', ref: '3', timestamp: '2026-11-03T12:00:00Z' },
  ];
  const details = {
    'pull:1': { files: [{ path: 'a.py', status: 'added' }, { path: 'b.py', status: 'modified' }] },
    'pull:2': { files: [{ path: 'renamed.py', previous_path: 'a.py', status: 'renamed' }] },
    'pull:3': { files: [{ path: 'a.py', status: 'added' }] },
  };
  const files = buildFileTimeline(events, details);
  const renamed = files.find((track) => track.path === 'renamed.py');
  assert.deepEqual(renamed.aliases, ['a.py']);
  assert.deepEqual(renamed.events.map(({ change }) => change.ref), ['1', '2']);
  assert.deepEqual(renamed.events[0].changedFiles.map(({ path }) => path), ['a.py', 'b.py']);
  assert.deepEqual(files.find((track) => track.path === 'a.py').events.map(({ change }) => change.ref), ['3']);
});
