const RING_GAP = 130;
const NODE_CLEARANCE = 120;

export function layoutGraph(graph, relationships, hiddenTypes) {
  const nodes = new Map([[graph.center.key, { entity: graph.center, depth: 0 }]]);
  const edges = new Map();
  const inverse = new Map(Object.entries(relationships).map(([kind, back]) => [back, kind]));
  for (const path of graph.paths) {
    path.nodes.forEach((entity, depth) => {
      if (hiddenTypes.includes(entity.entity_type)) return;
      const previous = nodes.get(entity.key);
      if (!previous || depth < previous.depth) nodes.set(entity.key, { entity, depth });
    });
    for (const edge of path.relationships) {
      let { source_key: from, target_key: to, relationship_type: kind } = edge;
      if (inverse.has(kind) && !(kind in relationships)) {
        [from, to] = [to, from];
        kind = inverse.get(kind);
      }
      if (kind === 'related_to' && from > to) [from, to] = [to, from];
      edges.set(JSON.stringify([from, to, kind, edge.source]), { from, to, kind, edge });
    }
  }

  const linkedNodes = new Set();
  for (const [key, { from, to }] of edges) {
    if (!nodes.has(from) || !nodes.has(to)) {
      edges.delete(key);
      continue;
    }
    linkedNodes.add(from);
    linkedNodes.add(to);
  }
  for (const key of nodes.keys()) {
    if (key !== graph.center.key && !linkedNodes.has(key)) nodes.delete(key);
  }

  const layers = new Map();
  for (const node of nodes.values()) {
    if (node.depth === 0) continue;
    if (!layers.has(node.depth)) layers.set(node.depth, []);
    layers.get(node.depth).push(node);
  }
  const rings = [];
  let radius = 0;
  for (const [depth, layer] of [...layers].sort(([a], [b]) => a - b)) {
    const spacing = layer.length > 1 ? NODE_CLEARANCE / (2 * Math.sin(Math.PI / layer.length)) : 0;
    radius = Math.max(radius + RING_GAP, depth * RING_GAP, spacing);
    rings.push({ radius, depth, layer });
  }
  Object.assign(nodes.get(graph.center.key), { x: 0, y: 0 });
  for (const { radius, depth, layer } of rings) {
    layer.sort((a, b) => a.entity.name.localeCompare(b.entity.name) || a.entity.key.localeCompare(b.entity.key));
    layer.forEach((node, index) => {
      const angle = -Math.PI / 2 + (depth - 1) * Math.PI / 4 + index * 2 * Math.PI / layer.length;
      node.x = Math.cos(angle) * radius;
      node.y = Math.sin(angle) * radius;
    });
  }
  return { nodes, edges, rings, radius };
}
