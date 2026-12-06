import test from 'node:test';
import assert from 'node:assert/strict';
import { codeLifetimes, layoutTimeline, preservedScrollLeft, timelineCenter } from '../src/timelineLayout.js';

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

test('zoom preserves the same date at the center even when all events fit', () => {
  const entries = [
    event('older', 'task', '2026-02-15T12:00:00Z'),
    event('newer', 'task', '2026-04-04T12:00:00Z'),
  ];
  const before = layoutTimeline(entries, 700);
  const anchor = timelineCenter(before, 200);
  for (const scale of ['week', 'month', 'day']) {
    const after = layoutTimeline(entries, 700, scale, anchor);
    const scrollLeft = preservedScrollLeft(before, after, 200, anchor);
    assert.ok(scrollLeft >= 0 && scrollLeft <= after.width - 700);
    assert.equal(timelineCenter(after, scrollLeft), anchor);
  }
});

test('calendar ticks follow Mondays and month starts with widths responsive to the viewport', () => {
  const entries = [
    event('older', 'task', '2026-02-15T12:00:00Z'),
    event('newer', 'task', '2026-04-04T12:00:00Z'),
  ];
  const wide = layoutTimeline(entries, 1400, 'month');
  const narrow = layoutTimeline(entries, 640, 'month');
  assert.ok(wide.pixelsPerMs > narrow.pixelsPerMs);
  assert.deepEqual(wide.ticks.map(({ time }) => new Date(time).toISOString().slice(0, 10)),
    ['2026-02-01', '2026-03-01', '2026-04-01']);
  const weeks = layoutTimeline(entries, 700, 'week').ticks;
  assert.ok(weeks.length > 1 && weeks.every(({ time }) => new Date(time).getUTCDay() === 1));
});

test('code paths show distinct lifetimes after deletion and recreation', () => {
  const events = ['created', 'changed', 'deleted', 'created', 'changed'].map((action) => ({ action }));
  assert.deepEqual(codeLifetimes(events), [[events[0], events[2]], [events[3], events[4]]]);
});

test('markers in different groups use independent vertical lanes', () => {
  const stamp = '2026-12-05T12:00:00Z';
  const entries = [event('task', 'task', stamp), event('goal', 'goal', stamp), event('adr', 'adr', stamp)];
  const layout = layoutTimeline(entries, 700, 'day', null, [], [], {
    task: 'Work', goal: 'Work', adr: 'Architecture',
  });
  assert.deepEqual(layout.groupLanes, { Work: 2, Architecture: 1 });
  assert.equal(layout.markers.find(({ kind }) => kind === 'adr').lane, 0);
});
