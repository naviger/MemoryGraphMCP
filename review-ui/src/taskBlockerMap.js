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

export function upstreamBlockers(index, taskKey) {
  const seen = new Set([taskKey]);
  const queue = [taskKey];
  for (let i = 0; i < queue.length; i += 1) {
    for (const key of index.prerequisites.get(queue[i])?.remaining ?? []) {
      if (seen.has(key)) continue;
      seen.add(key);
      queue.push(key);
    }
  }
  return queue.slice(1);
}

export function dependencyHighlight(index, taskKey) {
  const upstream = upstreamBlockers(index, taskKey);
  const impact = blockerImpact(index, taskKey);
  const ancestors = new Set(upstream);
  const descendants = new Set([...impact.distance.keys()].filter((key) => key !== taskKey));

  function direction(isUpstream, isDownstream) {
    if (isUpstream && isDownstream) return 'both';
    if (isUpstream) return 'upstream';
    if (isDownstream) return 'downstream';
    return undefined;
  }

  return {
    upstream,
    impact,
    taskDirection: (key) => direction(ancestors.has(key), descendants.has(key)),
    arrowDirection: (source, target) => direction(
      ancestors.has(source) && (target === taskKey || ancestors.has(target)),
      descendants.has(target) && (source === taskKey || descendants.has(source)),
    ),
  };
}

export function assignConnectorLanes({ columns, forward }, cardWidth) {
  const gutters = new Map();
  const shortcuts = new Map();
  function reserve(column, source) {
    if (!gutters.has(column)) gutters.set(column, new Map());
    const lanes = gutters.get(column);
    if (!lanes.has(source)) lanes.set(source, lanes.size);
  }
  for (const { source, target } of forward) {
    const from = columns.get(source);
    const to = columns.get(target);
    reserve(from, source);
    if (to - from > 1) {
      reserve(to - 1, source);
      if (!shortcuts.has(source)) shortcuts.set(source, -24 - shortcuts.size * 12);
    }
  }

  const columnX = [0];
  for (let column = 0; column < gutters.size; column += 1) {
    const laneCount = gutters.get(column)?.size ?? 0;
    columnX.push(columnX[column] + cardWidth + Math.max(76, 24 + laneCount * 12));
  }

  function laneX(column, source) {
    const lanes = gutters.get(column);
    return columnX[column] + cardWidth + 18 + lanes.get(source) * 12;
  }
  const routes = forward.map(({ source, target }) => {
    const from = columns.get(source);
    const to = columns.get(target);
    const departureX = laneX(from, source);
    return to - from === 1 ? { departureX } : {
      departureX,
      arrivalX: laneX(to - 1, source),
      laneY: shortcuts.get(source),
    };
  });
  return { columnX, routes, topY: shortcuts.size ? -24 - (shortcuts.size - 1) * 12 : 0 };
}

export function forwardConnectorPath(sourceX, sourceY, targetX, targetY, { departureX, arrivalX, laneY }) {
  const points = [[sourceX, sourceY]];
  if (laneY !== undefined) {
    points.push([departureX, sourceY], [departureX, laneY], [arrivalX, laneY],
      [arrivalX, targetY]);
  } else if (sourceY !== targetY) {
    points.push([departureX, sourceY], [departureX, targetY]);
  }
  points.push([targetX, targetY]);

  let path = `M ${points[0].join(' ')}`;
  for (let i = 1; i < points.length - 1; i += 1) {
    const [x, y] = points[i];
    const [previousX, previousY] = points[i - 1];
    const [nextX, nextY] = points[i + 1];
    const radius = Math.min(7, Math.hypot(x - previousX, y - previousY) / 2,
      Math.hypot(nextX - x, nextY - y) / 2);
    const enterX = x + Math.sign(previousX - x) * radius;
    const enterY = y + Math.sign(previousY - y) * radius;
    const exitX = x + Math.sign(nextX - x) * radius;
    const exitY = y + Math.sign(nextY - y) * radius;
    path += ` L ${enterX} ${enterY} Q ${x} ${y} ${exitX} ${exitY}`;
  }
  return `${path} L ${targetX} ${targetY}`;
}
