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
