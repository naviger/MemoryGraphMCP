import { useEffect, useState } from 'react';
import { reviewRequest } from './api.js';
import { PreviewLink } from './RecordInspector.jsx';

const OBJECT_TYPES = {
  task: 'Tasks', adr: 'Decisions', commit: 'Commits', pull_request: 'Pull requests',
  test_run: 'Test runs', guidance: 'Guidance', observation: 'Observations',
  constraint: 'Constraints', goal: 'Goals', risk: 'Risks', evaluation: 'Evaluations',
  index: 'Index updates', deployment: 'Deployments',
};
const LABELS = {
  task: 'Task', adr: 'Decision', commit: 'Commit', pull_request: 'Pull request',
  test_run: 'Test run', guidance: 'Guidance', observation: 'Observation',
  constraint: 'Constraint', goal: 'Goal', risk: 'Risk', evaluation: 'Evaluation',
  index: 'Index update', deployment: 'Deployment',
};
const dateFormatter = new Intl.DateTimeFormat(undefined, { dateStyle: 'full', timeZone: 'UTC' });
const timeFormatter = new Intl.DateTimeFormat(undefined, { timeStyle: 'short', timeZone: 'UTC' });

export function ProjectTimeline({ projectKey, token, navigate, onUnauthorized }) {
  const [kind, setKind] = useState('');
  const [dates, setDates] = useState({ start: '', end: '' });
  const [offset, setOffset] = useState(0);
  const [result, setResult] = useState({ entries: [], next_offset: null });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [presentation, setPresentation] = useState('timeline');

  useEffect(() => {
    const controller = new AbortController();
    const params = new URLSearchParams({ offset: String(offset) });
    if (kind) params.set('kind', kind);
    if (dates.start) params.set('start', dates.start);
    if (dates.end) params.set('end', dates.end);
    setLoading(true);
    setError('');
    reviewRequest(`/projects/${encodeURIComponent(projectKey)}/timeline?${params}`, { token, signal: controller.signal })
      .then((page) => {
        if (controller.signal.aborted) return;
        setResult((previous) => ({
          entries: offset ? [...previous.entries, ...page.entries] : page.entries,
          next_offset: page.next_offset,
        }));
      }).catch((err) => {
        if (controller.signal.aborted) return;
        if (err.status === 401) onUnauthorized();
        else setError(err.message);
      }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [kind, dates, offset, projectKey, token, onUnauthorized]);

  function changeKind(value) {
    setResult({ entries: [], next_offset: null });
    setOffset(0);
    setKind(value);
  }

  function applyDates(event) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const start = form.get('start');
    const end = form.get('end');
    if (start && end && start > end) {
      setError('Start date must not be after end date.');
      return;
    }
    setResult({ entries: [], next_offset: null });
    setOffset(0);
    setDates({ start, end });
  }

  const days = new Map();
  for (const entry of result.entries) {
    const day = entry.timestamp.slice(0, 10);
    if (!days.has(day)) days.set(day, []);
    days.get(day).push(entry);
  }

  return <section className="detail project-timeline" aria-label="Project timeline">
    <div className="project-timeline-header">
      <h2>Timeline</h2>
      <div role="group" aria-label="Timeline display" className="project-tabs">
        {['timeline', 'list'].map((mode) => <button key={mode} type="button"
          className={presentation === mode ? 'button primary' : 'button outlined'}
          aria-pressed={presentation === mode} onClick={() => setPresentation(mode)}>
          {mode === 'timeline' ? 'Timeline' : 'List'}
        </button>)}
      </div>
    </div>
    <form className="project-search-controls" onSubmit={applyDates}>
      <label>Object type<select value={kind} onChange={(event) => changeKind(event.target.value)}>
        <option value="">All object types</option>
        {Object.entries(OBJECT_TYPES).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></label>
      <label>From<input type="date" name="start" /></label>
      <label>Through<input type="date" name="end" /></label>
      <button className="button outlined" type="submit">Apply dates</button>
    </form>
    {error && <p role="alert" className="status error">{error}</p>}
    {loading && <p role="status">Loading activity…</p>}
    {!loading && !error && !days.size && <p>No dated activity matches these filters.</p>}
    {[...days].map(([day, entries]) => <section key={day} className="project-timeline-day">
      <h3><time dateTime={day}>{dateFormatter.format(new Date(day))}</time></h3>
      <ol className={presentation === 'timeline' ? 'project-timeline-track' : 'project-timeline-list'}>
        {entries.map((item) => {
          const route = item.destination && !item.key
            ? `/projects/${encodeURIComponent(projectKey)}?tab=${encodeURIComponent(item.destination)}` : null;
          return <li key={item.id}>
            <div className="project-timeline-label">
              <strong>{LABELS[item.kind]}</strong><span>{item.action}</span>
            </div>
            {item.key ? <PreviewLink destination={item.destination} entityKey={item.key} navigate={navigate}>{item.title}</PreviewLink>
              : route ? <a href={route} onClick={(event) => navigate(event, route)}>{item.title}</a>
                : <span>{item.title}</span>}
            <div className="muted">
              <time dateTime={item.timestamp}>{item.kind === 'adr' ? `${item.basis} date` :
                `${item.basis} · ${timeFormatter.format(new Date(item.timestamp))} UTC`}</time>
              {item.source && ` · ${item.source}`}
            </div>
          </li>;
        })}
      </ol>
    </section>)}
    {result.next_offset != null && <button type="button" className="button outlined" disabled={loading}
      onClick={() => setOffset(result.next_offset)}>Load older activity</button>}
  </section>;
}
