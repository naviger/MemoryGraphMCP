const ACTIVE_STATES = new Set(['open', 'in_progress']);

export function indexTaskBlockers(tasks, blockers = {}) {
  const tasksByKey = new Map(tasks.map((task) => [task.key, task]));
  const prerequisites = new Map();
  const dependents = new Map();
  for (const task of tasks) {
    if (!ACTIVE_STATES.has(task.status)) continue;
    const entry = blockers[task.key];
    const keys = [...new Set(entry?.keys ?? [])];
    const remaining = keys.filter((key) => tasksByKey.has(key) && tasksByKey.get(key).status !== 'done');
    const unavailable = Boolean(entry?.unavailable || keys.some((key) => !tasksByKey.has(key)));
    prerequisites.set(task.key, { remaining, unavailable });
    for (const key of remaining) {
      if (!ACTIVE_STATES.has(tasksByKey.get(key).status)) continue;
      if (!dependents.has(key)) dependents.set(key, []);
      dependents.get(key).push(task.key);
    }
  }
  return { tasksByKey, prerequisites, dependents };
}

export function blockerImpact(index, blocker) {
  const direct = new Set(index.dependents.get(blocker) ?? []);
  const distance = new Map([[blocker, 0]]);
  const edges = [];
  const queue = [blocker];
  for (let i = 0; i < queue.length; i += 1) {
    const source = queue[i];
    for (const target of index.dependents.get(source) ?? []) {
      edges.push({ source, target });
      if (distance.has(target)) continue;
      distance.set(target, distance.get(source) + 1);
      queue.push(target);
    }
  }
  const immediate = [];
  const stillBlocked = [];
  const downstream = [];
  for (const key of queue.slice(1)) {
    if (!direct.has(key)) {
      downstream.push(key);
      continue;
    }
    const { remaining, unavailable } = index.prerequisites.get(key);
    (remaining.length === 1 && !unavailable ? immediate : stillBlocked).push(key);
  }
  return { immediate, stillBlocked, downstream, distance, edges };
}

export function layoutTaskDependencies(index) {
  const columns = new Map([...index.prerequisites.keys()].map((key) => [key, 0]));
  const edges = [...index.dependents].flatMap(([source, targets]) =>
    targets.map((target) => ({ source, target })));
  const outgoing = new Map([...columns.keys()].map((key) => [key, []]));
  for (const edge of edges) outgoing.get(edge.source).push(edge);

  const active = new Set();
  const finished = new Set();
  const circular = [];
  // Keep every component, including isolated tasks. Omit only cycle-closing arrows.
  for (const root of columns.keys()) {
    if (finished.has(root)) continue;
    const stack = [{ key: root, edges: outgoing.get(root).values() }];
    active.add(root);
    while (stack.length) {
      const frame = stack.at(-1);
      const { value: edge, done } = frame.edges.next();
      if (done) {
        active.delete(frame.key);
        finished.add(frame.key);
        stack.pop();
      } else if (active.has(edge.target)) {
        circular.push(edge);
      } else if (!finished.has(edge.target)) {
        active.add(edge.target);
        stack.push({ key: edge.target, edges: outgoing.get(edge.target).values() });
      }
    }
  }

  const circularEdges = new Set(circular);
  for (const source of [...finished].reverse()) {
    for (const edge of outgoing.get(source)) {
      if (!circularEdges.has(edge)) {
        columns.set(edge.target, Math.max(columns.get(edge.target), columns.get(source) + 1));
      }
    }
  }
  return { columns, forward: edges.filter((edge) => !circularEdges.has(edge)), circular };
}

export function forwardConnectorPath(sourceX, sourceY, targetX, targetY, laneY) {
  const start = `M ${sourceX} ${sourceY}`;
  if (laneY === undefined) {
    if (sourceY === targetY) return `${start} H ${targetX}`;
    return `${start} H ${(sourceX + targetX) / 2} V ${targetY} H ${targetX}`;
  }

  // A shortcut uses the empty gutters and passes above the intervening columns.
  const bend = Math.min(18, (targetX - sourceX) / 4);
  return `${start} H ${sourceX + bend} V ${laneY} H ${targetX - bend} V ${targetY} H ${targetX}`;
}
