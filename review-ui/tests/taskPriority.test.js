import assert from 'node:assert/strict';
import { test } from 'node:test';
import { taskPrioritySortRank } from '../src/taskPriority.js';

test('sorts P0–P3 in either direction with custom tracker values before blanks', () => {
  const priorities = [null, 'P3', 'urgent', 'P2', '', 'P0', 'p1', undefined];
  function sorted(direction) {
    return [...priorities].sort((left, right) =>
      taskPrioritySortRank(left, direction) - taskPrioritySortRank(right, direction));
  }

  assert.deepEqual(sorted('ascending'), ['P0', 'p1', 'P2', 'P3', 'urgent', null, '', undefined]);
  assert.deepEqual(sorted('descending'), ['P3', 'P2', 'p1', 'P0', 'urgent', null, '', undefined]);
  assert.equal(taskPrioritySortRank('  ', 'ascending'), taskPrioritySortRank(null, 'ascending'));
});
