import { useState } from 'react';
import { DetailLink } from './Details.jsx';
import { TaskExecutionHistory } from './ProjectWorkspace.jsx';
import { TASK_STATES, visibleTaskState } from './taskStates.js';

const dateTime = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });
const count = new Intl.NumberFormat();
const cost = new Intl.NumberFormat(undefined, { style: 'currency', currency: 'USD', maximumFractionDigits: 6 });

export function TaskState({ task, workspace }) {
  const blocked = workspace?.unavailable_blockers || workspace?.blockers.some((item) => item.status !== 'done');
  const state = visibleTaskState(task.status, blocked);
  return <strong className="task-state task-state-prominent" data-state={state}>
    {state === 'blocked' ? 'Blocked' : TASK_STATES[state]}
  </strong>;
}

export function TaskBlockers({ workspace, projectKey, navigate }) {
  const outstanding = workspace.blockers.filter((item) => item.status !== 'done');
  const completed = workspace.blockers.filter((item) => item.status === 'done');
  function list(items) {
    return <ul>{items.map((item) => <li key={item.key}>
      <DetailLink destination="entities" entityKey={item.key} navigate={navigate} scope={{ projectKey }}>{item.name}</DetailLink>
      {' · '}{TASK_STATES[item.status]}
    </li>)}</ul>;
  }
  return <section className="task-detail-section">
    <h2>Blocking tasks</h2>
    {outstanding.length > 0 ? list(outstanding)
      : !workspace.unavailable_blockers && <p>No unresolved blocking tasks.</p>}
    {workspace.unavailable_blockers && <p>Some prerequisite details are unavailable in this project.</p>}
    {completed.length > 0 && <details>
      <summary>Completed prerequisites ({completed.length})</summary>
      {list(completed)}
    </details>}
  </section>;
}

export function TaskStateActions({ task, save }) {
  const [pending, setPending] = useState('');
  const [error, setError] = useState('');
  const actions = { open: 'Reopen task', in_progress: 'Mark in progress', cancelled: 'Cancel task' };
  return <details className="task-detail-section">
    <summary>Change state</summary>
    <div className="workspace-actions">
      {Object.entries(actions).filter(([state]) => state !== task.status).map(([state, label]) =>
        <button key={state} className="button outlined" type="button" disabled={Boolean(pending)} onClick={async () => {
          setPending(state);
          setError('');
          try { await save(state); }
          catch (failure) { setError(failure.message); }
          finally { setPending(''); }
        }}>{pending === state ? 'Saving…' : label}</button>)}
    </div>
    {error && <p role="alert" className="status error">{error}</p>}
  </details>;
}

export function TaskActivity({ task, workspace, send, navigate }) {
  const [execution, setExecution] = useState(false);
  const total = workspace.attempts_with_usage + workspace.attempts_without_usage;
  return <>
    <section className="task-detail-section">
      <h2>Execution usage and cost</h2>
      <dl className="facts">
        <div><dt>Reported tokens</dt><dd>{workspace.attempts_with_usage ? count.format(workspace.tokens) : 'Unavailable'}</dd></div>
        <div><dt>Estimated cost</dt><dd>{workspace.priced_attempts ? cost.format(workspace.estimated_cost_usd) : 'Unavailable'}</dd></div>
      </dl>
      {total > 0
        ? <p className="muted">A cost estimate is available for {workspace.priced_attempts} of {total} recorded attempts.</p>
        : <p>No completed execution attempts recorded.</p>}
      {workspace.attempts_without_usage > 0 && <p>{workspace.attempts_without_usage} recorded attempts lack token usage.</p>}
    </section>
    <section className="task-detail-section">
      <h2>History</h2>
      {workspace.history.length > 0 ? <ol className="execution-events" aria-label="Task history, newest first">
        {workspace.history.map((item, index) => <li key={`${item.timestamp}/${index}`}>
          <strong>{item.label}</strong>
          <span><time dateTime={item.timestamp}>{dateTime.format(new Date(item.timestamp))}</time>
            {item.actor && ` · ${item.actor}`}</span>
        </li>)}
      </ol> : <p>No task activity recorded.</p>}
      {execution ? <TaskExecutionHistory task={task} send={send} navigate={navigate} close={() => setExecution(false)} />
        : <button className="button outlined" type="button" onClick={() => setExecution(true)}>View execution history</button>}
    </section>
  </>;
}
