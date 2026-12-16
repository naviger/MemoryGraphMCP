import { useEffect, useId, useRef, useState } from 'react';
import { reviewRequest } from './api.js';

const dateTime = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });

function EventTime({ value }) {
  return <time dateTime={value}>{dateTime.format(new Date(value))}</time>;
}

function TrackerActivity({ activity, navigate, close }) {
  if (activity?.error) return <p role="alert" className="status error">{activity.error}</p>;
  if (!activity) return <p role="status">Loading tracker activity…</p>;
  if (!activity.events.length) return <p>No tracker events recorded.</p>;
  return <div className="table-scroll">
    <table className="tracker-activity" aria-label="Recent tracker events">
      <thead><tr>
        <th scope="col">Event</th><th scope="col">Task</th>
        <th scope="col">Occurred</th><th scope="col">Outcome</th>
      </tr></thead>
      <tbody>{activity.events.map((event) => {
        const taskUrl = `/entities/${encodeURIComponent(event.task_key)}`;
        return <tr key={`${event.recorded_at}/${event.event_id}`}>
          <td>{event.event_type === 'task.completed' ? 'Task completed' : 'Task upserted'}
            <div><code>{event.event_id}</code></div>
          </td>
          <td>{event.task_name ? <a href={taskUrl} onClick={(click) => {
            if (click.button === 0 && !click.metaKey && !click.ctrlKey && !click.shiftKey && !click.altKey) close();
            navigate(click, taskUrl);
          }}>{event.task_name}</a> : <code>{event.task_key}</code>}</td>
          <td><EventTime value={event.occurred_at} /></td>
          <td>{event.outcome === 'applied' ? 'Applied' : 'Ignored · stale timestamp'}</td>
        </tr>;
      })}</tbody>
    </table>
  </div>;
}

export default function IssueTrackerSource({ projectKey, token, navigate, onUnauthorized }) {
  const [status, setStatus] = useState(null);
  const [activity, setActivity] = useState(null);
  const [open, setOpen] = useState(false);
  const heading = useId();
  const dialog = useRef(null);
  const trigger = useRef(null);
  const base = `/projects/${encodeURIComponent(projectKey)}/tracker`;
  useEffect(() => {
    const controller = new AbortController();
    const load = () => reviewRequest(`${base}?include_activity=false`, { token, signal: controller.signal })
      .then((result) => { if (!controller.signal.aborted) setStatus({ data: result }); })
      .catch((error) => {
        if (controller.signal.aborted) return;
        if (error.status === 401) onUnauthorized();
        else setStatus({ error: error.message });
      });
    load();
    const timer = window.setInterval(load, 30000);
    return () => {
      window.clearInterval(timer);
      controller.abort();
    };
  }, [base, token, onUnauthorized]);

  useEffect(() => {
    if (!open) return undefined;
    const controller = new AbortController();
    reviewRequest(base, { token, signal: controller.signal })
      .then((result) => { if (!controller.signal.aborted) setActivity({ events: result.recent_events }); })
      .catch((error) => {
        if (controller.signal.aborted) return;
        if (error.status === 401) onUnauthorized();
        else setActivity({ error: error.message });
      });
    return () => controller.abort();
  }, [open, base, token, onUnauthorized]);

  const sync = status?.data?.github_issue_sync;
  const close = () => dialog.current.close();
  let label = 'Checking';
  let health;
  if (status?.error) {
    label = 'Status unavailable';
    health = 'yellow';
  } else if (sync?.issues_with_errors > 0) {
    label = 'Needs attention';
    health = 'red';
  } else if (sync) {
    label = sync.last_poll_at ? 'Healthy' : 'Awaiting first check';
    if (sync.last_poll_at) health = 'green';
  } else if (status?.data) {
    label = status.data.configured ? 'Active' : 'Not connected';
    if (status.data.configured) health = 'green';
  }
  return <tr>
    <td><div className="project-health-summary">
      {sync ? <a href={`https://github.com/${sync.repository}/issues`}>GitHub Issues</a> : 'Issue tracker'}
      {sync && <small>Owner and priority for {sync.mapped_issues} linked tasks</small>}
      {(sync || status?.data?.configured) && <button className="button outlined" type="button"
        aria-haspopup="dialog" ref={trigger} onClick={() => {
          setActivity(null);
          setOpen(true);
          dialog.current.showModal();
        }}>Recent tracker activity</button>}
    </div>
      <dialog className="tracker-activity-modal" ref={dialog} aria-labelledby={heading}
        onClose={() => {
          setOpen(false);
          trigger.current?.focus({ preventScroll: true });
        }}>
        <header><h2 id={heading}>Recent tracker activity</h2>
          <button className="button outlined" type="button" autoFocus onClick={close}>Close</button>
        </header>
        <TrackerActivity activity={activity} navigate={navigate} close={close} />
      </dialog>
    </td>
    <td><div className="project-health-summary">
      <span className="project-health" data-health={health}><span aria-hidden="true" />{label}</span>
      {sync?.issues_with_errors > 0 && <small>{sync.issues_with_errors} sync errors</small>}
      {status?.error && <small>{status.error}</small>}
    </div></td>
    <td>{sync?.last_poll_at ? <EventTime value={sync.last_poll_at} /> : status?.data?.configured && !sync ? 'Event-driven' : '—'}</td>
    <td />
  </tr>;
}
