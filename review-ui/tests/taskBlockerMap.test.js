import assert from 'node:assert/strict';
import { test } from 'node:test';
import { blockerImpact, forwardConnectorPath, indexTaskBlockers, layoutBlockerImpact } from '../src/taskBlockerMap.js';

const task = (key, status = 'open') => ({ key, status });

test('separates immediate relief, direct tasks with other prerequisites, and downstream work', () => {
  const tasks = [task('contract'), task('pipe', 'in_progress'), task('review'), task('delivery'),
    task('approval'), task('done', 'done'), task('cancelled', 'cancelled')];
  const index = indexTaskBlockers(tasks, {
    pipe: { keys: ['contract', 'contract', 'done'] },
    review: { keys: ['contract', 'approval', 'cancelled'] },
    delivery: { keys: ['pipe', 'review'] },
    cancelled: { keys: ['contract'] },
  });
  const impact = blockerImpact(index, 'contract');
  assert.deepEqual(impact.immediate, ['pipe']);
  assert.deepEqual(impact.stillBlocked, ['review']);
  assert.deepEqual(impact.downstream, ['delivery']);
  assert.deepEqual(impact.edges, [
    { source: 'contract', target: 'pipe' },
    { source: 'contract', target: 'review' },
    { source: 'pipe', target: 'delivery' },
    { source: 'review', target: 'delivery' },
  ]);
  assert.deepEqual(index.prerequisites.get('review').remaining, ['contract', 'approval', 'cancelled']);
});

test('unavailable prerequisites prevent immediate relief and stay out of the map', () => {
  const index = indexTaskBlockers([task('root'), task('redacted'), task('missing')], {
    redacted: { keys: ['root'], unavailable: true },
    missing: { keys: ['root', 'unavailable-key'] },
  });
  const impact = blockerImpact(index, 'root');
  assert.deepEqual(impact.immediate, []);
  assert.deepEqual(impact.stillBlocked, ['redacted', 'missing']);
  assert.equal(impact.distance.has('unavailable-key'), false);
  assert.equal(index.prerequisites.get('missing').unavailable, true);
});

test('visits each task once even when stored dependencies contain a cycle', () => {
  const index = indexTaskBlockers([task('a'), task('b'), task('c')], {
    a: { keys: ['c'] },
    b: { keys: ['a'] },
    c: { keys: ['b'] },
  });
  const impact = blockerImpact(index, 'a');
  assert.deepEqual([...impact.distance], [['a', 0], ['b', 1], ['c', 2]]);
  assert.deepEqual(impact.downstream, ['c']);
});


test('lays out every acyclic link left to right even with a shortcut to a later task', () => {
  const index = indexTaskBlockers([
    task('contract'), task('implementation'), task('integration'), task('delivery'),
  ], {
    implementation: { keys: ['contract'] },
    integration: { keys: ['implementation'] },
    delivery: { keys: ['contract', 'implementation', 'integration'] },
  });
  const impact = blockerImpact(index, 'contract');
  assert.equal(impact.distance.get('delivery'), 1);
  const { columns, forward, circular } = layoutBlockerImpact(impact);
  assert.deepEqual([...columns.entries()].sort(), [
    ['contract', 0], ['delivery', 3], ['implementation', 1], ['integration', 2],
  ]);
  assert.deepEqual(forward, impact.edges);
  assert.deepEqual(circular, []);
  assert.ok(forward.every(({ source, target }) => columns.get(source) < columns.get(target)));
});

test('leaves cycle-closing edges in the prerequisite data and out of the drawing', () => {
  const index = indexTaskBlockers([task('a'), task('b'), task('c'), task('d')], {
    a: { keys: ['c'] },
    b: { keys: ['a'] },
    c: { keys: ['b'] },
    d: { keys: ['a', 'c'] },
  });
  const { columns, forward, circular } = layoutBlockerImpact(blockerImpact(index, 'a'));
  assert.deepEqual(circular, [{ source: 'c', target: 'a' }]);
  assert.equal(forward.length, 4);
  assert.ok(forward.every(({ source, target }) => columns.get(source) < columns.get(target)));
  assert.deepEqual(index.prerequisites.get('a').remaining, ['c']);
});


test('routes a shortcut above intervening cards without reversing direction', () => {
  const path = forwardConnectorPath(226, 31, 556, 31, -20);
  assert.equal(path, 'M 226 31 C 235 31 235 -20 244 -20 L 538 -20 C 547 -20 547 31 556 31');
  assert.equal(forwardConnectorPath(226, 31, 278, 80), 'M 226 31 L 278 80');
});
