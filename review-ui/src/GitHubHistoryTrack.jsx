import { GitCommitHorizontal, GitPullRequest } from 'lucide-react';
import { useEffect, useState } from 'react';
import { reviewRequest } from './api.js';

const dateLabel = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC' });

export function GitHubHistoryTrack({ events, kind, layout, endpoint, token, onUnauthorized }) {
  const [open, setOpen] = useState(null);
  const [selected, setSelected] = useState(null);
  const [result, setResult] = useState(null);
  const groups = [];
  for (const event of events) {
    if (event.kind !== kind) continue;
    const left = layout.position(Date.parse(event.timestamp));
    if (groups.length && left - groups.at(-1).left < 44) {
      groups.at(-1).events.push(event);
    } else {
      groups.push({ left, events: [event] });
    }
  }
  const visibleGroup = groups.find((group) => group.events.some((event) => event.ref === open));
  const item = visibleGroup?.events.find((event) => event.ref === selected);
  const ref = item?.ref;
  const detail = result?.ref === ref ? result : null;

  useEffect(() => {
    if (!ref) return;
    const controller = new AbortController();
    reviewRequest(`${endpoint}/${kind}/${encodeURIComponent(ref)}/files`, { token, signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) setResult({ ref, data }); })
      .catch((error) => {
        if (controller.signal.aborted) return;
        if (error.status === 401) onUnauthorized();
        else setResult({ ref, error: error.message });
      });
    return () => controller.abort();
  }, [endpoint, kind, onUnauthorized, ref, token]);

  const Icon = kind === 'pull' ? GitPullRequest : GitCommitHorizontal;
  const label = (event) => event.number ? `#${event.number} ${event.title}` : `${event.ref.slice(0, 7)} ${event.title}`;
  return <div className="timeline-github-track" aria-label={kind === 'pull' ? 'Merged pull requests' : 'Other branch commits'}>
    <div className="timeline-group-track" style={{ height: 42 }}>
      {groups.map((group) => {
        const event = group.events[0];
        const expanded = group === visibleGroup;
        const title = group.events.length === 1 ? label(event)
          : `${group.events.length} ${kind === 'pull' ? 'merged pull requests' : 'commits'}`;
        return <button type="button" className="timeline-point timeline-color-engineering" key={event.ref}
          style={{ left: group.left, top: 7 }} aria-label={title} title={title} aria-expanded={expanded}
          onClick={() => {
            setOpen(expanded ? null : event.ref);
            setSelected(expanded ? null : event.ref);
          }}>
          <Icon size={16} aria-hidden="true" />
          {group.events.length > 1 && <span aria-hidden="true">{group.events.length}</span>}
        </button>;
      })}
    </div>
    {item && <section className="timeline-github-detail" aria-label="GitHub change details">
      {visibleGroup.events.length > 1 && <label>Change
        <select value={selected} onChange={(event) => setSelected(event.target.value)}>
          {visibleGroup.events.map((event) => <option key={event.ref} value={event.ref}>{label(event)}</option>)}
        </select>
      </label>}
      <a href={item.url} target="_blank" rel="noreferrer">{label(item)}</a>
      <div className="muted">{item.number ? 'Merged' : 'Committed'} · {dateLabel.format(new Date(item.timestamp))} UTC</div>
      {detail?.error && <p role="alert">{detail.error}</p>}
      {!detail && <p role="status">Loading changed files…</p>}
      {detail?.data && <>
        <strong>{detail.data.files.length} changed files</strong>
        {detail.data.truncated && <p className="muted">More files are available on GitHub.</p>}
        <ul>{detail.data.files.map((file) => <li key={file.path}>
          <code>{file.previous_path && `${file.previous_path} → `}{file.path}</code>
          <span className="muted"> · {file.status} · +{file.additions} / −{file.deletions}</span>
        </li>)}</ul>
      </>}
    </section>}
  </div>;
}
