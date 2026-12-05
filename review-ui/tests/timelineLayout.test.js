import test from 'node:test';
import assert from 'node:assert/strict';
import { layoutTimeline, preservedScrollLeft } from '../src/timelineLayout.js';

const event = (id, kind, timestamp) => ({ id, kind, timestamp });

test('the timeline expands across a wide viewport and groups dense markers by type', () => {
  const layout = layoutTimeline([
    event('one', 'task', '2026-12-05T12:00:00Z'),
    event('two', 'task', '2026-12-05T13:00:00Z'),
    event('three', 'adr', '2026-12-05T12:30:00Z'),
  ], 1600);
  assert.equal(layout.width, 1600);
  assert.equal(layout.markers.length, 2);
  assert.equal(layout.markers[0].entries.length, 2);
  assert.notEqual(layout.markers[0].lane, layout.markers[1].lane);
});

test('prepending older activity preserves the visible point in time', () => {
  const latest = event('latest', 'task', '2026-12-05T12:00:00Z');
  const before = layoutTimeline([latest], 500);
  const after = layoutTimeline([latest, event('older', 'task', '2026-11-05T12:00:00Z')], 500);
  const priorX = before.markers.find((item) => item.entries.includes(latest)).left;
  const nextX = after.markers.find((item) => item.entries.includes(latest)).left;
  assert.equal(nextX - preservedScrollLeft(before, after, 0), priorX);
});
