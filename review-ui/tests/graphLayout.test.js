import assert from 'node:assert/strict';
import test from 'node:test';
import { layoutGraph } from '../src/graphLayout.js';

const center = { key: 'project', name: 'Project', entity_type: 'Project' };
const service = { key: 'service', name: 'Service', entity_type: 'Service' };
const module = { key: 'module', name: 'Module', entity_type: 'Module' };
const suite = { key: 'suite', name: 'Test suite', entity_type: 'TestSuite' };
const path = (...nodes) => ({
  nodes,
  relationships: nodes.slice(1).map((node, index) => ({
    source_key: nodes[index].key,
    target_key: node.key,
    relationship_type: 'depends_on',
  })),
});

test('hiding a connector removes outer nodes with no visible edges', () => {
  const graph = { center, paths: [path(center, service, module, suite)] };
  const filtered = layoutGraph(graph, {}, ['Module']);
  assert.deepEqual([...filtered.nodes.keys()], ['project', 'service']);
  assert.equal(filtered.edges.size, 1);
  assert.deepEqual(filtered.rings.map(({ depth }) => depth), [1]);

  const unfiltered = layoutGraph(graph, {}, []);
  assert.deepEqual([...unfiltered.nodes.keys()], ['project', 'service', 'module', 'suite']);
  assert.equal(unfiltered.edges.size, 3);
});

test('a node stays visible if any of its edges survives the filters', () => {
  const graph = { center, paths: [path(center, module, suite), path(center, suite)] };
  const diagram = layoutGraph(graph, {}, ['Module']);
  assert.deepEqual([...diagram.nodes.keys()], ['project', 'suite']);
  assert.equal(diagram.edges.size, 1);
});

test('the center stays visible when all relationships are filtered out', () => {
  const graph = { center, paths: [path(center, module, suite)] };
  const diagram = layoutGraph(graph, {}, ['Module']);
  assert.deepEqual([...diagram.nodes.keys()], ['project']);
  assert.equal(diagram.edges.size, 0);
  assert.equal(diagram.rings.length, 0);
});
