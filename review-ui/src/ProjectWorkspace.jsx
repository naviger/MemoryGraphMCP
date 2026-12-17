import { taskPrioritySortRank } from './taskPriority.js';
import { TASK_FILTER_STATES, visibleTaskState } from './taskStates.js';
import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { reviewRequest } from './api.js';
import { DetailLink } from './Details.jsx';
import { MarkdownEditor } from './MarkdownEditor.jsx';
import IssueTrackerSource from './TrackerOverview.jsx';
import TaskBlockerMap from './TaskBlockerMap.jsx';
import { PreviewLink } from './RecordInspector.jsx';
import { elapsedRuntime, executionSteps, patchProgress, reviewBlocked } from './executionSteps.js';

const TYPES = { Task: 'Tasks', Goal: 'Goals', Risk: 'Risks', Constraint: 'Constraints' };
const STATES = TASK_FILTER_STATES;
const MODES = { PLAN_ONLY: 'Plan', IMPLEMENT: 'Implement', REVIEW: 'Review checkout', FULL_LIFECYCLE: 'Full lifecycle' };
const ACTIVE = ['READY', 'RUNNING', 'BLOCKED', 'CANCEL_REQUESTED'];
const EMPTY = { name: '', description: '', scope: '', authority: '' };
const stamp = (date) => date ? new Date(date).toLocaleString() : '—';

function WorkEditor({ kind, send, close, draftAvailable, refresh }) {
  const [fields, setFields] = useState(EMPTY);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');
  const update = (name) => (event) => setFields({ ...fields, [name]: event.target.value });
  async function action(assist) {
    setError('');
    setBusy(assist ? 'Drafting…' : 'Saving…');
    try {
      if (assist) {
        const result = await send('/workspace/draft', { kind, brief: [fields.name, fields.description].filter(Boolean).join('\n') });
        setFields({ ...EMPTY, ...result, scope: result.scope || '', authority: result.authority || '' });
      } else {
        await send('/workspace', { kind, ...fields, scope: fields.scope || null, authority: fields.authority || null });
        refresh();
        close();
      }
    } catch (err) { setError(err.message); }
    finally { setBusy(''); }
  }
  return <form className="detail workspace-form" onSubmit={(event) => { event.preventDefault(); action(false); }}>
    <h3>New {kind.toLowerCase()}</h3>
    <label>Name<input maxLength={500} value={fields.name} onChange={update('name')} required /></label>
    {kind === 'Task' ? <MarkdownEditor label="Description" value={fields.description}
      onChange={(description) => setFields({ ...fields, description })} maxLength={8000} required rows={4} /> :
      <label>{kind === 'Constraint' ? 'Rule' : 'Description'}
      <textarea value={fields.description} onChange={update('description')} rows={4} maxLength={kind === 'Constraint' ? 4000 : 8000} required />
    </label>}
    {kind === 'Constraint' && <>
      <label>Scope<input maxLength={500} value={fields.scope} onChange={update('scope')} required /></label>
      <label>Authority<input maxLength={500} value={fields.authority} onChange={update('authority')} required /></label>
    </>}
    <div className="workspace-actions">
      <button className="button primary" disabled={!!busy}>Save {kind.toLowerCase()}</button>
      {draftAvailable && <button className="button outlined" type="button"
        disabled={!!busy || !(fields.name.trim() || fields.description.trim())} onClick={() => action(true)}>Help me draft</button>}
      <button className="button outlined" type="button" disabled={!!busy} onClick={close}>Close</button>
    </div>
    {busy && <p role="status">{busy}</p>}
    {error && <p role="alert" className="status error">{error}</p>}
  </form>;
}

const number = (value) => value.toLocaleString();
const dollars = (value) => value.toLocaleString(undefined, {
  style: 'currency', currency: 'USD', maximumFractionDigits: 6,
});

function UsageTotals({ attempts }) {
  const finished = attempts.filter((attempt) => attempt.ended_at);
  const reported = finished.map((attempt) => attempt.usage).filter(Boolean);
  const priced = reported.filter((usage) => usage.estimated_cost_usd != null);
  const total = reported.reduce((sum, usage) => sum + usage.input_tokens + usage.output_tokens, 0);
  const cost = priced.reduce((sum, usage) => sum + usage.estimated_cost_usd, 0);
  if (!finished.length) return <span>Usage pending</span>;
  return <span>
    {reported.length ? `${number(total)} reported tokens` : 'Tokens unavailable'}
    {reported.length > 0 && reported.length < finished.length ? ` (${reported.length} of ${finished.length} attempts)` : ''}
    {' · '}{priced.length ? `${dollars(cost)} estimated` : 'Cost unavailable'}
    {priced.length > 0 && priced.length < finished.length ? ` (${priced.length} of ${finished.length} attempts)` : ''}
  </span>;
}

function ExecutionUsage({ job, phaseIndex }) {
  const attempts = job.attempts || [];
  if (!attempts.length) return <p className="muted">No usage was recorded for this execution.</p>;
  return <section aria-label="Execution token usage">
    <p><strong>Execution usage</strong> · <UsageTotals attempts={attempts} /></p>
    {PHASES[job.mode]?.map((label, phase) => {
      if (phase !== phaseIndex) return null;
      const entries = attempts.filter((attempt) => attempt.phase === phase);
      if (!entries.length) return null;
      return <details key={label} open>
        <summary>{label} attempts · <UsageTotals attempts={entries} /></summary>
        <div className="table-scroll"><table className="change-table">
          <thead><tr><th>Attempt</th><th>Outcome</th><th>Input</th><th>Cached input</th><th>Output</th><th>Estimated cost</th></tr></thead>
          <tbody>{entries.map((entry, index) => <tr key={entry.started_at}>
            <td>{index + 1} · {stamp(entry.started_at)}</td><td>{entry.state}{entry.failure && <p>{entry.failure}</p>}</td>
            <td>{entry.usage ? number(entry.usage.input_tokens) : '—'}</td>
            <td>{entry.usage?.cached_input_tokens != null ? number(entry.usage.cached_input_tokens) : '—'}</td>
            <td>{entry.usage ? number(entry.usage.output_tokens) : '—'}</td>
            <td>{entry.usage?.estimated_cost_usd != null ? dollars(entry.usage.estimated_cost_usd) : 'Unavailable'}</td>
          </tr>)}</tbody>
        </table></div>
      </details>;
    })}
    <p className="muted">Totals include reported usage from failed attempts. Cached tokens are part of input tokens.</p>
  </section>;
}

function ReviewResult({ result, navigate }) {
  const target = result.reviewed_target;
  if (!target) return reviewBlocked(result) ? <div className="status error">
    <strong>Changes required — review blocked</strong><p>This older result did not record the reviewed target.</p>
  </div> : null;
  return <div className={result.review_verdict === 'blocking' ? 'status error' : 'status'}>
    <strong>{result.review_verdict === 'blocking' ? 'Changes required — review blocked' : 'Review passed'}</strong>
    <p>Reviewed {target.kind === 'implementation patch' ? (
      <>the patch from <PreviewLink destination="entities" entityKey={target.execution_id} navigate={navigate}>
        execution {target.execution_id.slice(0, 12)}
      </PreviewLink><br />Base commit <code>{target.base_commit}</code><br />Patch SHA-256 <code>{target.patch_sha256}</code></>
    ) : <>{target.kind} <code>{target.commit}</code></>}</p>
  </div>;
}

function stepTitle(step) {
  if (step.phase === 'Review' && step.job.patch_execution_key) return 'Review patch';
  if (step.phase === 'Implement' && step.job.repair_review_key) return 'Fix review findings';
  return step.phase;
}

function StepTimes({ step, now, compact = false }) {
  if (compact) return <span className="execution-times compact">
    <span><span>Started</span> {stamp(step.start)}</span>
    <span><span>Ended</span> {stamp(step.end)}</span>
    <span><span>Runtime</span> {elapsedRuntime(step, now)}</span>
  </span>;
  return <dl className="execution-times">
    <div><dt>Started</dt><dd>{stamp(step.start)}</dd></div>
    <div><dt>Ended</dt><dd>{stamp(step.end)}</dd></div>
    <div><dt>Runtime</dt><dd>{elapsedRuntime(step, now)}</dd></div>
  </dl>;
}

function StepDetails({ step, now, navigate }) {
  const { job, result } = step;
  return <section className="execution-inspector" aria-label="Selected phase">
    <header>
      <h4>{stepTitle(step)}</h4>
      <p>{job.mode === 'APPLY_APPROVED' ? 'Apply approved patch' : MODES[job.mode]} · {job.agent} · {step.state}</p>
    </header>
    <StepTimes step={step} now={now} />
    <p><PreviewLink destination="entities" entityKey={job.key} navigate={navigate}>Open execution in the graph</PreviewLink></p>
    {step.current && job.failure && <p role="alert" className="status error">{job.failure}</p>}
    {step.current && job.state === 'BLOCKED' && job.lease_until && <p>Automatic retry scheduled for {stamp(job.lease_until)}.</p>}
    {result && <section>
      {result.applied_commit && <div className="status">
        <p>Local fix branch <code>{result.applied_commit.branch}</code></p>
        <p>Commit <code>{result.applied_commit.commit}</code></p>
        <p>Publishing requires separate approval.</p>
      </div>}
      {(!result.applied_commit || result.reviewed_target) && <ReviewResult result={result} navigate={navigate} />}
      {result.verification && <details open={!result.verification.passed}>
        <summary>{result.verification.passed ? 'Required Docker tests passed' : 'Required Docker tests failed'}</summary>
        <p><code>{result.verification.command}</code></p>
        <pre>{result.verification.output}</pre>
      </details>}
      {result.regression_proof && <details open={!result.regression_proof.passed}>
        <summary>{result.regression_proof.passed ? 'Regression reproduced and fixed' : 'Regression proof incomplete'}</summary>
        <p>{result.regression_proof.summary}</p>
        {[
          ['Blocked patch with the revised tests', result.regression_proof.baseline],
          ['Revised patch with the same failing tests', result.regression_proof.revision],
        ].map(([label, check]) => check && <section key={label}>
          <h5>{label}</h5>
          <p><code>{check.command}</code></p>
          <pre>{check.output}</pre>
        </section>)}
      </details>}
      <p>{result.summary}</p>
      {result.plan && <section><h5>Plan</h5><p className="execution-text">{result.plan}</p></section>}
      {result.pull_request && <p><strong>Pull request</strong> {result.pull_request}</p>}
      {result.lesson && <p>{result.lesson}</p>}
      {[
        ['Checks reported by the agent', result.tests],
        ['Files changed', result.files_modified],
        ['Review findings', result.review_comments.filter((item) => item !== result.summary)],
        ['Artifacts', result.artifacts.map((item) => `${item.name} — ${item.reference}`)],
      ].map(([title, entries]) => entries.length > 0 && <section key={title}>
        <h5>{title}</h5><ul>{entries.map((entry, index) => <li key={index}>{entry}</li>)}</ul>
      </section>)}
      {result.logs.length > 0 && <details><summary>Execution log</summary><pre>{result.logs.join('\n')}</pre></details>}
    </section>}
    <ExecutionUsage job={job} phaseIndex={step.index} />
    {step.events.length > 0 && <section>
      <h5>Phase activity</h5>
      <ol className="execution-events">{step.events.slice().reverse().map((event, index) => <li key={index}>
        <strong>{event.action === 'retry' ? 'Retry requested' : event.state}</strong>
        <span>{stamp(event.timestamp)} · {event.actor}</span>
      </li>)}</ol>
    </section>}
  </section>;
}

export function TaskExecutionHistory({ task, send, close, navigate }) {
  const [jobs, setJobs] = useState(null);
  const [selection, setSelection] = useState(null);
  const [now, setNow] = useState(Date.now);
  const [error, setError] = useState('');
  const path = `/workspace/tasks/${encodeURIComponent(task.key)}/executions`;
  useEffect(() => {
    let disposed = false;
    let timer;
    async function load() {
      try {
        const result = await send(path);
        if (!disposed) {
          setJobs(result);
          setError('');
        }
      } catch (err) {
        if (!disposed) setError(err.message);
      } finally {
        if (!disposed) timer = window.setTimeout(load, 3000);
      }
    }
    load();
    return () => {
      disposed = true;
      window.clearTimeout(timer);
    };
  }, [path, send]);
  const active = (jobs || []).some((job) => ACTIVE.includes(job.state));
  useEffect(() => {
    if (!active) return;
    const clock = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(clock);
  }, [active]);
  const steps = executionSteps(jobs || []);
  const progress = patchProgress(jobs || []);
  const selected = steps.find((step) => step.key === selection) || steps[0];
  return <section className="detail workspace-form">
    <div className="workspace-actions"><h3>Execution history</h3>
      <button className="button outlined" type="button" onClick={close}>Close</button></div>
    {jobs === null && !error && <p role="status">Loading execution history…</p>}
    {jobs?.length === 0 && <p>No executions yet.</p>}
    {steps.length > 0 && <div className="execution-layout">
      <ol className="execution-steps" aria-label="Execution steps, newest first">
        {steps.map((step) => {
          const { job, result } = step;
          return <li key={step.key} className="execution-step" data-selected={selected?.key === step.key}>
            <button type="button" className="execution-step-select" aria-pressed={selected?.key === step.key}
              onClick={() => setSelection(step.key)}>
              <span className="execution-step-heading"><strong>{stepTitle(step)}</strong>
                <span className={step.attention ? 'execution-badge attention' : 'execution-badge'}>{step.state}</span></span>
              {(progress.superseded.has(job.key) || progress.superseded.has(result?.reviewed_target?.execution_id)) &&
                <span className="muted">Superseded by a revised patch</span>}
              <span className="muted">{job.agent} · {job.mode === 'APPLY_APPROVED' ? 'Apply approved patch' : MODES[job.mode]}{step.attempts.length > 0 ?
                ` · ${step.attempts.length} ${step.attempts.length === 1 ? 'attempt' : 'attempts'}` : ''}</span>
              <StepTimes step={step} now={now} compact />
            </button>
          </li>;
        })}
      </ol>
      {selected && <StepDetails step={selected} now={now} navigate={navigate} />}
    </div>}
    {error && <p className="status error" role="alert">{error}</p>}
  </section>;
}

function TaskIssueActions({ task, tracker, save }) {
  const [action, setAction] = useState(tracker.can_create ? 'create' : 'link');
  const [title, setTitle] = useState(task.name.slice(0, 256));
  const [body, setBody] = useState('');
  const [reference, setReference] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const issuePrefix = 'https://github.com/' + tracker.repository + '/issues/';
  async function submit(event) {
    event.preventDefault();
    setError('');
    let payload = { action, title, body };
    if (action === 'link') {
      const input = reference.trim();
      const value = input.toLowerCase().startsWith(issuePrefix.toLowerCase())
        ? input.slice(issuePrefix.length) : input.replace(/^#/, '');
      const number = Number(value);
      if (!/^\d+$/.test(value) || number < 1 || number > 2147483647) {
        setError('Enter an issue number or a GitHub issue URL from ' + tracker.repository + '.');
        return;
      }
      payload = { action, number };
    }
    setBusy(true);
    try {
      await save(payload);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }
  return <details className="task-issue-actions">
    <summary>GitHub issue</summary>
    <form className="workspace-form" onSubmit={submit}>
      {tracker.can_create && <label>Issue action<select value={action} disabled={busy}
        onChange={(event) => { setAction(event.target.value); setError(''); }}>
        <option value="create">Create new issue</option>
        <option value="link">Link existing issue</option>
      </select></label>}
      {action === 'create' ? <>
        <label>Issue title<input value={title} maxLength={256} required disabled={busy}
          onChange={(event) => setTitle(event.target.value)} /></label>
        <label>Issue description<textarea value={body} maxLength={8000} rows={3} disabled={busy}
          onChange={(event) => setBody(event.target.value)} /></label>
      </> : <label>Issue number or URL<input value={reference} required disabled={busy}
        onChange={(event) => setReference(event.target.value)} /></label>}
      <button type="submit" className="button outlined" disabled={busy}>
        {action === 'create' ? 'Create on GitHub' : 'Link GitHub issue'}
      </button>
      {error && <p role="alert" className="status error">{error}</p>}
    </form>
  </details>;
}

function TaskMapAction({ tasks, blockers, projectKey, navigate, disabled }) {
  const [open, setOpen] = useState(false);
  const heading = useId();
  const dialog = useRef(null);
  const trigger = useRef(null);

  return <>
    <button className="button outlined" type="button" aria-haspopup="dialog" ref={trigger} disabled={disabled}
      onClick={() => {
        dialog.current.showModal();
        setOpen(true);
      }}>Task Map</button>
    <dialog className="task-map-modal" ref={dialog} aria-labelledby={heading} onClose={() => {
      setOpen(false);
      trigger.current?.focus({ preventScroll: true });
    }}>
      <header>
        <h2 id={heading}>Task Map</h2>
        <button className="button outlined" type="button" autoFocus onClick={() => dialog.current.close()}>Close</button>
      </header>
      {open && <TaskBlockerMap tasks={tasks} blockers={blockers} projectKey={projectKey}
        navigate={(event, href) => {
          navigate(event, href);
          if (event.defaultPrevented) dialog.current?.close();
        }} />}
    </dialog>
  </>;
}

export default function ProjectWorkspace({ projectKey, token, navigate, onUnauthorized }) {
  const [kind, setKind] = useState('Task');
  const [states, setStates] = useState(['open', 'in_progress', 'blocked']);
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [editor, setEditor] = useState(null);
  const [sort, setSort] = useState({ field: 'position', direction: 'ascending' });
  const [dragged, setDragged] = useState(null);
  const [drop, setDrop] = useState(null);
  const [saving, setSaving] = useState(false);
  const [actionError, setActionError] = useState('');
  const [notice, setNotice] = useState('');
  const send = useCallback((suffix, body) => reviewRequest(`/projects/${encodeURIComponent(projectKey)}${suffix}`, { token, body }), [projectKey, token]);
  const refresh = useCallback(() => send('/workspace').then((result) => { setData(result); setError(''); })
    .catch((err) => { if (err.status === 401) onUnauthorized(); else setError(err.message); }), [send, onUnauthorized]);
  useEffect(() => {
    refresh();
    const timer = window.setInterval(refresh, 10000);
    return () => window.clearInterval(timer);
  }, [refresh]);
  const tasks = (data?.items || []).filter((item) => item.entity_type === 'Task');
  tasks.sort((left, right) =>
    (left.position ?? Infinity) - (right.position ?? Infinity) || left.key.localeCompare(right.key));
  const tasksByKey = new Map(tasks.map((task) => [task.key, task]));
  const taskPositions = new Map(tasks.map((item, index) => [item.key, index + 1]));
  function taskState(item) {
    const blockers = data?.task_blockers?.[item.key];
    return visibleTaskState(item.status, blockers?.unavailable || blockers?.keys.some((key) =>
      tasksByKey.get(key)?.status !== 'done'));
  }
  const items = (data?.items || []).filter((item) => item.entity_type === kind && (kind !== 'Task' || states.includes(taskState(item))));
  if (kind === 'Task') items.sort((left, right) => {
    if (sort.field === 'priority') {
      return taskPrioritySortRank(left.priority, sort.direction) - taskPrioritySortRank(right.priority, sort.direction)
        || taskPositions.get(left.key) - taskPositions.get(right.key);
    }
    const value = (item) => {
      if (sort.field === 'position') return taskPositions.get(item.key);
      if (sort.field === 'status') {
        const order = Object.keys(STATES).indexOf(taskState(item));
        return order === -1 ? NaN : order;
      }
      return Date.parse(item[sort.field]);
    };
    const a = value(left);
    const b = value(right);
    const direction = sort.direction === 'ascending' ? 1 : -1;
    if (!Number.isFinite(a) || !Number.isFinite(b)) {
      return Number(Number.isFinite(b)) - Number(Number.isFinite(a)) || left.key.localeCompare(right.key);
    }
    return direction * (a - b) || left.key.localeCompare(right.key);
  });
  const canMove = data?.can_write && sort.field === 'position' && !saving;
  function setColumn(field) {
    setSort(({ field: current, direction }) => ({
      field,
      direction: current === field && direction === 'ascending' ? 'descending' : 'ascending',
    }));
  }
  async function move(taskKey, anchorKey, placement) {
    setDragged(null);
    setDrop(null);
    if (!canMove || taskKey === anchorKey) return;
    setSaving(true);
    setActionError('');
    setNotice('');
    try {
      const positions = await send('/workspace/task-order', {
        task_key: taskKey, anchor_key: anchorKey,
        placement: sort.direction === 'ascending' ? placement : placement === 'before' ? 'after' : 'before',
      });
      setData((current) => ({
        ...current,
        items: current.items.map((item) => positions[item.key] === undefined ? item : { ...item, position: positions[item.key] }),
      }));
      setNotice('Task order saved.');
    } catch (err) { setActionError(err.message); }
    finally { setSaving(false); }
  }
  function dropPlacement(event) {
    const bounds = event.currentTarget.getBoundingClientRect();
    return event.clientY < bounds.top + bounds.height / 2 ? 'before' : 'after';
  }
  return <><section aria-label="Project workspace">
    <div className="workspace-toolbar">
    <div className="project-tabs" role="group" aria-label="Workspace views">
      {Object.entries(TYPES).map(([value, label]) => <button key={value} type="button" aria-pressed={kind === value}
        className={kind === value ? 'button primary' : 'button outlined'} onClick={() => { setKind(value); setEditor(null); }}>{label}</button>)}
    </div>
    <div className="workspace-actions">
      {kind === 'Task' && <button className="button outlined" type="button" onClick={refresh}>Refresh tasks</button>}
      {data?.can_write && <button className="button primary" type="button" onClick={() => setEditor({ type: 'create' })}>Add {kind.toLowerCase()}</button>}
      {kind === 'Task' && <TaskMapAction tasks={tasks} blockers={data?.task_blockers}
        projectKey={projectKey} navigate={navigate} disabled={!data} />}
    </div>
    </div>
    {kind === 'Task' && <fieldset className="task-state-filters">
      <legend>Filter tasks by state</legend>
      {Object.entries(STATES).map(([key, label]) => <label key={key}>
        <input type="checkbox" checked={states.includes(key)} onChange={() => setStates((current) =>
          current.includes(key) ? current.filter((item) => item !== key) : [...current, key])} /> {label}
      </label>)}
    </fieldset>}
    {editor?.type === 'create' && <WorkEditor kind={kind} send={send} refresh={refresh} draftAvailable={data.draft_available} close={() => setEditor(null)} />}
    {error && <p className="status error" role="alert">{error}</p>}
    {actionError && <p className="status error" role="alert">{actionError}</p>}
    {notice && <p role="status">{notice}</p>}
    {!data && !error && <p role="status">Loading workspace…</p>}
    {data && <div className="table-scroll"><table className="change-table workspace-table">
      <thead><tr>
        {kind === 'Task' && <th scope="col" className="task-order-column" aria-sort={sort.field === 'position' ? sort.direction : undefined}>
          <button type="button" className="task-sort-header" onClick={() => setColumn('position')}>Order</button>
        </th>}
        <th scope="col">{kind}</th>
        <th scope="col" aria-sort={kind === 'Task' && sort.field === 'status' ? sort.direction : undefined}>
          {kind === 'Task' ? <button type="button" className="task-sort-header" onClick={() => setColumn('status')}>State</button> : 'State'}
        </th>
        {kind === 'Task' && <>
          <th scope="col" title="Reported by the external tracker">Owner</th>
          <th scope="col" title="From GitHub for linked tasks" aria-sort={sort.field === 'priority' ? sort.direction : undefined}>
            <button type="button" className="task-sort-header" onClick={() => setColumn('priority')}>Priority</button>
          </th>
          {[['started_at', 'Start'], ['ended_at', 'End']].map(([field, label]) =>
            <th scope="col" key={field} aria-sort={sort.field === field ? sort.direction : undefined}>
              <button type="button" className="task-sort-header" onClick={() => setColumn(field)}>{label}</button>
            </th>)}
        </>}
      </tr></thead>
      <tbody>{items.map((item, index) => <tr key={item.key} data-task-drop={drop?.key === item.key ? drop.placement : undefined}
        onDragOver={canMove && dragged && dragged !== item.key ? (event) => {
          event.preventDefault();
          event.dataTransfer.dropEffect = 'move';
          setDrop({ key: item.key, placement: dropPlacement(event) });
        } : undefined}
        onDrop={canMove && dragged ? (event) => {
          event.preventDefault();
          move(dragged, item.key, dropPlacement(event));
        } : undefined}>
        {kind === 'Task' && <td className="task-order-column"><div className="task-order-controls">
          {canMove && <button className="task-drag-handle" type="button" draggable
            aria-label={`Reorder ${item.name}. Drag or use the arrow keys.`}
            onKeyDown={(event) => {
              const offset = event.key === 'ArrowUp' ? -1 : event.key === 'ArrowDown' ? 1 : 0;
              if (!offset) return;
              event.preventDefault();
              const anchor = items[index + offset];
              if (anchor) move(item.key, anchor.key, offset < 0 ? 'before' : 'after');
            }}
            onDragStart={(event) => {
              event.dataTransfer.setData('text/plain', item.key);
              event.dataTransfer.effectAllowed = 'move';
              setDragged(item.key);
            }}
            onDragEnd={() => { setDragged(null); setDrop(null); }}>⠿</button>}
          <span>{taskPositions.get(item.key)}</span>
        </div></td>}
        <td>{kind === 'Task' ?
          <DetailLink destination="entities" entityKey={item.key} navigate={navigate} scope={{ projectKey }}>{item.name}</DetailLink> :
          <PreviewLink destination="entities" entityKey={item.key} navigate={navigate}>{item.name}</PreviewLink>}
          {kind === 'Task' && data.task_issue_links?.[item.key] &&
            <div><a href={data.task_issue_links[item.key].url} target="_blank" rel="noreferrer">
              GitHub issue #{data.task_issue_links[item.key].number}
            </a></div>}
          {kind === 'Task' && data.task_issue_actions && !data.task_issue_links?.[item.key] &&
            <TaskIssueActions task={item} tracker={data.task_issue_actions} save={async (payload) => {
              const link = await send('/workspace/tasks/' + encodeURIComponent(item.key) + '/github-issue', payload);
              setData((current) => ({
                ...current, task_issue_links: { ...current.task_issue_links, [item.key]: link },
              }));
              refresh();
            }} />}
          {kind === 'Task' && item.status === 'done' && <div className="muted">Completion evidence in task details</div>}
        </td>
        <td>{kind === 'Task' ? <span className="task-state" data-state={taskState(item)}>
          {STATES[taskState(item)]}
        </span> : STATES[item.status] || item.status || '—'}</td>
        {kind === 'Task' && <>
          <td>{item.owner ?? '—'}</td>
          <td>{item.priority ?? '—'}</td>
          <td>{stamp(item.started_at)}</td><td>{stamp(item.ended_at)}</td>
        </>}
      </tr>)}</tbody>
    </table>{items.length === 0 && <p>No {TYPES[kind].toLowerCase()} match this view.</p>}</div>}
  </section>
    <CaptureStatus key={projectKey} projectKey={projectKey} token={token} canWrite={Boolean(data?.can_write)}
      navigate={navigate} onUnauthorized={onUnauthorized} />
  </>;
}

const CAPTURE_SOURCE_LABELS = {
  codex: 'Codex local Git', spool: 'Local Git queue', graph: 'Project activity',
  commits: 'GitHub commits', pulls: 'GitHub pull requests', index: 'GitHub code index',
};

function repositoryCaptureHealth({ captured, indexed }) {
  if (captured && indexed && captured.sha === indexed.sha) {
    return { color: 'green', label: 'In sync', reason: 'The code index matches the latest captured commit.' };
  }
  if (captured && indexed) {
    return { color: 'yellow', label: 'Revisions differ', reason: 'The code index and latest captured commit are from different revisions.' };
  }
  if (captured) {
    return { label: 'Index unavailable', reason: 'Commit activity is available, but there is no recorded code index revision.' };
  }
  return { label: 'Capture unavailable', reason: 'There is no recorded commit activity to compare with the code index.' };
}

function sourceCaptureHealth(source) {
  if (source.failure || source.failed_count > 0) {
    return { color: 'red', label: 'Needs attention' };
  }
  if (source.active === false) return { label: 'Not configured' };
  if (source.pending_count > 0 || (source.observed_head && source.observed_head !== source.cursor)) {
    return { color: 'yellow', label: 'Pending' };
  }
  if (source.last_success) return { color: 'green', label: 'Healthy' };
  if (source.stream === 'codex') return { color: 'green', label: 'Active' };
  return { label: 'Awaiting first check' };
}

function lastCaptureCheck({ last_success, last_failure }) {
  if (!last_success) return last_failure;
  if (!last_failure) return last_success;
  return Date.parse(last_failure) > Date.parse(last_success) ? last_failure : last_success;
}

function CaptureHealth({ health }) {
  return <span className="project-health" data-health={health.color}><span aria-hidden="true" />{health.label}</span>;
}

function needsCommitTrackingRepair(source) {
  return source?.stream === 'commits' && source.failure?.startsWith('Previous branch head is no longer reachable.');
}

function GitHubHistory({ source, canWrite, schedule }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const result = source.history_check;
  const repair = needsCommitTrackingRepair(source);
  const pending = source.history === 'check' || Boolean(source.history && !source.failure);
  const recovered = result && Date.parse(source.last_history_completed) > Date.parse(result.until);
  const defaultSince = new Date(Date.now() - 30 * 86400000).toISOString().slice(0, 10);

  async function request(action, since) {
    setBusy(true);
    setError('');
    try {
      await schedule(source.stream, action, since);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return <>
    <div role="status">
      {result ? <>
        <strong>{result.missing} missing out of {result.checked} checked</strong>
        <div><small>{result.since.slice(0, 10)} to {result.until.slice(0, 10)} UTC</small></div>
      </> : <small>History not checked</small>}
      {source.history === 'check' && <div><small>History check queued</small></div>}
      {source.history && source.history !== 'check' && <div><small>
        {source.retry_at ? `Recovery retries ${stamp(source.retry_at)}` : 'Recovery queued'}
      </small></div>}
      {!source.history && recovered && <div><small>Recovery completed. Check again for an updated count.</small></div>}
      {source.history_check_error && <div><small>Check failed. {source.history_check_error}</small></div>}
      {error && <div className="status error" role="alert">{error}</div>}
    </div>
    {canWrite && <>
      <details>
        <summary>{repair ? 'Check history or repair tracking' : 'Check history'}</summary>
        <form className="workspace-actions" onSubmit={(event) => {
          event.preventDefault();
          const form = new FormData(event.currentTarget);
          request(event.nativeEvent.submitter?.value || 'check', new Date(form.get('since')).toISOString());
        }}>
          <label>Check from<input type="date" name="since" defaultValue={result?.since.slice(0, 10) ?? defaultSince} required /></label>
          <button className="button outlined" value="check" disabled={busy || pending}>Check records</button>
          {repair && <button className="button outlined" value="backfill" disabled={busy || pending}>Repair commit tracking</button>}
        </form>
      </details>
      {result?.missing > 0 && !recovered && !repair && <button type="button" className="button outlined"
        disabled={busy || pending} onClick={() => request('replay', result.since)}>Recover missing records</button>}
    </>}
  </>;
}

function CaptureStatus({ projectKey, token, canWrite, navigate, onUnauthorized }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const base = `/projects/${encodeURIComponent(projectKey)}`;
  const reload = useCallback(() => reviewRequest(`${base}/capture`, { token }).then((result) => {
    setData(result);
    setError('');
  }).catch((err) => setError(err.message)), [base, token]);
  useEffect(() => {
    reload();
    const timer = window.setInterval(reload, 12000);
    return () => window.clearInterval(timer);
  }, [reload]);

  async function schedule(stream, action, since) {
    const queued = await reviewRequest(`${base}/capture`, { token, body: { stream, action, since } });
    setData((current) => current && {
      ...current,
      streams: current.streams.map((item) => item.stream === queued.stream && item.revision < queued.revision ? queued : item),
    });
  }

  return <section className="detail" aria-labelledby="repository-evidence-heading">
    <h3 id="repository-evidence-heading">Repository evidence</h3>
    <p>Shows whether the searchable code index matches the latest commit activity imported for each repository.</p>
    {error && <p className="status error" role="alert">{error}</p>}
    {!data && !error && <p>Loading repository evidence…</p>}
    {data && (data.repositories?.length ? <div className="table-scroll"><table className="change-table">
      <thead><tr><th>Repository</th><th>Evidence health</th><th>Latest commit activity</th><th>Last indexed</th></tr></thead>
      <tbody>{data.repositories.map((repository) => {
        const health = repositoryCaptureHealth(repository);
        return <tr key={repository.key}>
          <td>{repository.name}</td>
          <td><div className="project-health-summary">
            <CaptureHealth health={health} />
            <small>{health.reason}</small>
          </div></td>
          <td>{repository.captured?.timestamp ? stamp(repository.captured.timestamp) : '—'}</td>
          <td>{repository.indexed?.timestamp ? stamp(repository.indexed.timestamp) : '—'}</td>
        </tr>;
      })}</tbody>
    </table></div> : <p>No source repositories are linked to this project.</p>)}
    <section className="capture-source-details" aria-labelledby="evidence-sources-heading">
      <h4 id="evidence-sources-heading">Evidence sources</h4>
      <div className="table-scroll"><table className="change-table">
        <thead><tr><th>Source</th><th>Health</th><th>Last check</th><th>GitHub history</th></tr></thead>
        <tbody>{data?.streams.map((item) => {
          const health = sourceCaptureHealth(item);
          const checked = lastCaptureCheck(item);
          return <tr key={item.stream}>
            <td>{CAPTURE_SOURCE_LABELS[item.stream] ?? item.stream}</td>
            <td><div className="project-health-summary">
              <CaptureHealth health={health} />
              {needsCommitTrackingRepair(item) ? <small>GitHub history changed. Use recovery to resume commit tracking.</small>
                : item.failure && <small>{item.failure}</small>}
              {item.failed_count > 0 && <small>{item.failed_count} failed</small>}
              {item.pending_count > 0 && <small>{item.pending_count} waiting</small>}
              {health.label === 'Pending' && !(item.pending_count > 0) && <small>New activity awaiting import</small>}
              {item.retry_at && !item.history && <small>Retry {stamp(item.retry_at)}</small>}
            </div></td>
            <td>{checked ? stamp(checked) : item.stream === 'codex' && item.active ? 'Event-driven' : '—'}</td>
            <td>{(item.stream === 'commits' || item.stream === 'pulls') &&
              <GitHubHistory source={item} canWrite={canWrite} schedule={schedule} />}</td>
          </tr>;
        })}
          <IssueTrackerSource projectKey={projectKey} token={token} navigate={navigate} onUnauthorized={onUnauthorized} />
        </tbody>
      </table></div>
    </section>
  </section>;
}
