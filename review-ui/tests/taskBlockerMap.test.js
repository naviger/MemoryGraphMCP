import assert from 'node:assert/strict';
import { test } from 'node:test';
import { assignConnectorLanes, blockerImpact, dependencyHighlight, forwardConnectorPath, indexTaskBlockers,
  layoutTaskDependencies, upstreamBlockers } from '../src/taskBlockerMap.js';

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
  const { columns, forward, circular } = layoutTaskDependencies(index);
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
  const { columns, forward, circular } = layoutTaskDependencies(index);
  assert.deepEqual(circular, [{ source: 'c', target: 'a' }]);
  assert.equal(forward.length, 4);
  assert.ok(forward.every(({ source, target }) => columns.get(source) < columns.get(target)));
  assert.deepEqual(index.prerequisites.get('a').remaining, ['c']);
});


test('keeps all active components and preserves task order within each column', () => {
  const index = indexTaskBlockers([
    task('second-chain-dependent'), task('unlinked'), task('first-chain-blocker'),
    task('second-chain-blocker', 'in_progress'), task('first-chain-dependent'),
    task('finished', 'done'), task('cancelled', 'cancelled'),
  ], {
    'second-chain-dependent': { keys: ['second-chain-blocker'] },
    'first-chain-dependent': { keys: ['first-chain-blocker'] },
  });
  const { columns, forward } = layoutTaskDependencies(index);
  assert.deepEqual([...columns], [
    ['second-chain-dependent', 1], ['unlinked', 0], ['first-chain-blocker', 0],
    ['second-chain-blocker', 0], ['first-chain-dependent', 1],
  ]);
  assert.equal(forward.length, 2);
});

test('shows direct and indirect upstream blockers once, even when there is a cycle', () => {
  const index = indexTaskBlockers([task('a'), task('b'), task('c'), task('d', 'cancelled'), task('done', 'done')], {
    a: { keys: ['c', 'd'] },
    b: { keys: ['a'] },
    c: { keys: ['b', 'done'] },
  });
  assert.deepEqual(upstreamBlockers(index, 'c'), ['b', 'a', 'd']);
});

test('shares routing lanes for one source and reserves distinct lanes for other sources', () => {
  const index = indexTaskBlockers(['a', 'b', 'middle', 'late', 'other', 'last'].map((key) => task(key)), {
    middle: { keys: ['a'] },
    late: { keys: ['middle', 'a', 'b'] },
    other: { keys: ['middle', 'a'] },
    last: { keys: ['late', 'a'] },
  });
  const layout = layoutTaskDependencies(index);
  const { columnX, routes, topY } = assignConnectorLanes(layout, 226);
  const paths = new Map(layout.forward.map(({ source, target }, i) => [`${source}-${target}`, routes[i]]));
  assert.equal(paths.get('a-middle').departureX, paths.get('a-late').departureX);
  assert.deepEqual(paths.get('a-late'), paths.get('a-other'));
  assert.equal(paths.get('a-late').laneY, paths.get('a-last').laneY);
  assert.notEqual(paths.get('a-late').departureX, paths.get('b-late').departureX);
  assert.notEqual(paths.get('a-late').arrivalX, paths.get('b-late').arrivalX);
  assert.notEqual(paths.get('a-late').laneY, paths.get('b-late').laneY);
  assert.ok(topY <= paths.get('b-late').laneY);
  assert.ok(paths.get('a-late').arrivalX < columnX[2]);
});

test('rounds orthogonal paths without reversing direction or moving endpoints', () => {
  assert.equal(forwardConnectorPath(226, 31, 302, 117, { departureX: 244 }),
    'M 226 31 L 237 31 Q 244 31 244 38 L 244 110 Q 244 117 251 117 L 302 117');
  assert.equal(forwardConnectorPath(226, 117, 302, 113, { departureX: 244 }),
    'M 226 117 L 242 117 Q 244 117 244 115 L 244 115 Q 244 113 246 113 L 302 113');
  assert.equal(forwardConnectorPath(226, 31, 302, 31, { departureX: 244 }),
    'M 226 31 L 302 31');
  assert.equal(forwardConnectorPath(226, 31, 604, 117, { departureX: 244, arrivalX: 546, laneY: -24 }),
    'M 226 31 L 237 31 Q 244 31 244 24 L 244 -17 Q 244 -24 251 -24 L 539 -24 Q 546 -24 546 -17 L 546 110 Q 546 117 553 117 L 604 117');
});

test('highlights all arrows in each dependency chain without including unrelated branches', () => {
  const index = indexTaskBlockers([
    'root', 'blocker', 'selected', 'child', 'grandchild', 'other-blocker', 'other-dependent',
  ].map((key) => task(key)), {
    blocker: { keys: ['root'] },
    selected: { keys: ['blocker'] },
    child: { keys: ['selected', 'other-blocker'] },
    grandchild: { keys: ['child', 'selected', 'root'] },
    'other-dependent': { keys: ['blocker'] },
  });
  const highlight = dependencyHighlight(index, 'selected');
  assert.deepEqual([...index.prerequisites.keys()].map(highlight.taskDirection), [
    'upstream', 'upstream', undefined, 'downstream', 'downstream', undefined, undefined,
  ]);
  assert.deepEqual(layoutTaskDependencies(index).forward.map(({ source, target }) =>
    [source, target, highlight.arrowDirection(source, target)]), [
    ['root', 'blocker', 'upstream'],
    ['root', 'grandchild', undefined],
    ['blocker', 'selected', 'upstream'],
    ['blocker', 'other-dependent', undefined],
    ['selected', 'child', 'downstream'],
    ['selected', 'grandchild', 'downstream'],
    ['other-blocker', 'child', undefined],
    ['child', 'grandchild', 'downstream'],
  ]);
});

test('marks tasks and connectors in both directions when circular prerequisites exist', () => {
  const index = indexTaskBlockers([task('a'), task('b'), task('c')], {
    a: { keys: ['c'] }, b: { keys: ['a'] }, c: { keys: ['b'] },
  });
  const highlight = dependencyHighlight(index, 'a');
  assert.equal(highlight.taskDirection('a'), undefined);
  assert.equal(highlight.taskDirection('b'), 'both');
  assert.equal(highlight.arrowDirection('b', 'c'), 'both');
});
