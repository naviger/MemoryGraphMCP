import assert from 'node:assert/strict';
import { test } from 'node:test';
import { blockerImpact, indexTaskBlockers } from '../src/taskBlockerMap.js';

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
