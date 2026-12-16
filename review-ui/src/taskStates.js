export const TASK_STATES = { open: 'Open', in_progress: 'In progress', done: 'Completed', cancelled: 'Cancelled' };
export const TASK_FILTER_STATES = { open: 'Open', in_progress: 'In progress', blocked: 'Blocked', done: 'Completed', cancelled: 'Cancelled' };

export function visibleTaskState(status, hasUnresolvedBlockers) {
  return hasUnresolvedBlockers && (status === 'open' || status === 'in_progress') ? 'blocked' : status;
}
