const PRIORITIES = ['P0', 'P1', 'P2', 'P3'];

export function taskPrioritySortRank(priority, direction) {
  const label = priority?.trim().toUpperCase();
  if (!label) return PRIORITIES.length + 1;
  const rank = PRIORITIES.indexOf(label);
  if (rank === -1) return PRIORITIES.length;
  return direction === 'descending' ? PRIORITIES.length - 1 - rank : rank;
}
