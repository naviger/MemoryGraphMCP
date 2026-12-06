import { GitCommitHorizontal, GitPullRequest } from 'lucide-react';
import { useEffect, useState } from 'react';
import { reviewRequest } from './api.js';
import { githubChangeKey } from './githubFileTimeline.js';
import { TimelineItemPreview } from './TimelineItemPreview.jsx';

const dateLabel = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC' });
const label = (event) => event.number ? `#${event.number} ${event.title}` : `${event.ref.slice(0, 7)} ${event.title}`;
const changeTime = (event) => `${event.number ? 'Merged' : 'Committed'} · ${dateLabel.format(new Date(event.timestamp))} UTC`;

export function useGitHubFiles(events, endpoint, token, onUnauthorized) {
  const [details, setDetails] = useState({});
  useEffect(() => { setDetails({}); }, [endpoint, token]);
  useEffect(() => {
    const pending = events.filter((event) => !details[githubChangeKey(event)]);
    if (!pending.length) return;
    const controller = new AbortController();
    let index = 0;
    async function load() {
      while (index < pending.length && !controller.signal.aborted) {
        const event = pending[index++];
        let detail;
        try {
          const data = await reviewRequest(`${endpoint}/${event.kind}/${encodeURIComponent(event.ref)}/files`,
            { token, signal: controller.signal });
          detail = data;
        } catch (error) {
          if (controller.signal.aborted) return;
          if (error.status === 401) onUnauthorized();
          detail = { error: error.message };
        }
        if (!controller.signal.aborted) setDetails((current) => ({ ...current, [githubChangeKey(event)]: detail }));
      }
    }
    for (let worker = 0; worker < 4; worker++) load();
    return () => controller.abort();
  // Keep the same batch active while incremental results arrive.
  }, [endpoint, events, onUnauthorized, token]);
  return details;
}

function ChangeEvidence({ event, paths, endpoint, token }) {
  const [state, setState] = useState(null);
  const params = new URLSearchParams();
  (event.revisions ?? []).forEach((sha) => params.append('shas', sha));
  paths.slice(0, 20).forEach((path) => params.append('paths', path.slice(0, 240)));
  const query = params.toString();
  const evidencePath = `${endpoint.replace(/github-history$/, 'github-change-evidence')}?${query}`;
  useEffect(() => {
    const controller = new AbortController();
    reviewRequest(evidencePath, { token, signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) setState({ evidencePath, data }); })
      .catch((error) => { if (!controller.signal.aborted) setState({ evidencePath, error: error.message }); });
    return () => controller.abort();
  }, [evidencePath, token]);
  const stateForChange = state?.evidencePath === evidencePath ? state : null;
  const evidence = stateForChange?.data;
  if (!stateForChange) return <p role="status">Loading linked evidence…</p>;
  if (stateForChange.error) return <p role="alert">{stateForChange.error}</p>;
  return <section aria-label="Why this changed">
    <h3>Why this changed</h3>
    <strong>Tasks linked to these revisions</strong>
    {evidence.tasks.length ? <ul>{evidence.tasks.map((task) => <li key={task.key}>
      <a href={`/entities/${encodeURIComponent(task.key)}`}>{task.name}</a>
    </li>)}</ul> : <p>No task links to these exact revisions.</p>}
    <strong>ADRs linked to affected code</strong>
    {evidence.decisions.length ? <ul>{evidence.decisions.map((decision) => <li key={decision.key}>
      <a href={`/entities/${encodeURIComponent(decision.key)}`}>{decision.name}</a>
    </li>)}</ul> : <p>No ADR links recorded for these paths.</p>}
    {paths.length > 20 && <p>ADR lookup covers the first 20 files. Open a file for its direct evidence.</p>}
    <strong>Commit capture</strong>
    {evidence.captures.length ? <ul>{evidence.captures.map((item) => <li key={item.key}>
      <a href={`/entities/${encodeURIComponent(item.key)}`}>{item.sha.slice(0, 12)}</a>
    </li>)}</ul> : <p>No stored capture for these revisions.</p>}
    <strong>Imported GitHub Actions</strong>
    {evidence.runs.length ? <ul>{evidence.runs.map((run) => {
      const href = endpoint.replace(/\/github-history$/, '')
        + `?tab=Testing&run=${encodeURIComponent(run.run_id)}`;
      return <li key={run.run_id}><a href={href}>Attempt {run.run_id}</a> · {run.status}
        {' · '}<code>{run.commit.slice(0, 12)}</code>
        {run.revision_basis === 'pr_head' && ' · PR head association'}
        {run.counts_reported === false && ' · Individual test counts unavailable'}
      </li>;
    })}</ul> : <p>No imported CI result matches these revisions.</p>}
  </section>;
}

function ChangeDetails({ event, detail, endpoint, token }) {
  return <>
    <p>{changeTime(event)} · <a href={event.url} target="_blank" rel="noreferrer">Open on GitHub</a></p>
    {detail?.error && <p role="alert">{detail.error}</p>}
    {!detail && <p role="status">Loading changed files…</p>}
    <ChangeEvidence event={event} paths={detail?.files?.map((file) => file.path) ?? []} endpoint={endpoint} token={token} />
    {detail?.files && <>
      <h3>{detail.files.length} changed files</h3>
      {detail.truncated && <p className="muted">More files are available on GitHub.</p>}
      <ul>{detail.files.map((file) => <li key={file.path}>
        <code>{file.previous_path && `${file.previous_path} → `}{file.path}</code>
        <span className="muted"> · {file.status} · +{file.additions} / −{file.deletions}</span>
      </li>)}</ul>
    </>}
  </>;
}

export function GitHubHistoryTrack({ events, kind, layout, details, activeChange, selectChange, endpoint, token }) {
  const [preview, setPreview] = useState(null);
  const groups = [];
  for (const event of events) {
    if (event.kind !== kind) continue;
    const left = layout.position(Date.parse(event.timestamp));
    if (groups.length && left - groups.at(-1).left < 44) groups.at(-1).events.push(event);
    else groups.push({ left, events: [event] });
  }
  const visibleGroup = groups.find((group) => group.events.some((event) => event.ref === preview?.ref));
  const item = visibleGroup?.events.find((event) => event.ref === preview.ref);
  const detail = item && details[githubChangeKey(item)];
  const Icon = kind === 'pull' ? GitPullRequest : GitCommitHorizontal;
  return <div className="timeline-github-track" aria-label={kind === 'pull' ? 'Merged pull requests' : 'Other branch commits'}>
    <div className="timeline-group-track" style={{ height: 42 }}>
      {groups.map((group) => {
        const event = group.events[0];
        const expanded = group === visibleGroup;
        const title = group.events.length === 1 ? label(event)
          : `${group.events.length} ${kind === 'pull' ? 'merged pull requests' : 'commits'}`;
        return <button type="button" className="timeline-point timeline-color-engineering" key={event.ref}
          style={{ left: group.left, top: 7 }} aria-label={title} title={title} aria-expanded={expanded}
          data-related={group.events.some((entry) => githubChangeKey(entry) === activeChange) || undefined}
          onClick={(click) => {
            setPreview(expanded ? null : { ref: event.ref, trigger: click.currentTarget });
            if (!expanded) selectChange(githubChangeKey(event));
          }}>
          <Icon size={16} aria-hidden="true" />
          {group.events.length > 1 && <span aria-hidden="true">{group.events.length}</span>}
        </button>;
      })}
    </div>
    {item && <TimelineItemPreview title={label(item)} trigger={preview.trigger} onClose={() => setPreview(null)}
      summary={<>
        <p>{changeTime(item)}{detail?.files && ` · ${detail.files.length} changed files`}</p>
        {visibleGroup.events.length > 1 && <label>Change
          <select value={item.ref} onChange={(event) => {
            const ref = event.target.value;
            setPreview({ ...preview, ref });
            selectChange(githubChangeKey({ kind, ref }));
          }}>
            {visibleGroup.events.map((event) => <option key={event.ref} value={event.ref}>{label(event)}</option>)}
          </select>
        </label>}
      </>}>
      <ChangeDetails event={item} detail={detail} endpoint={endpoint} token={token} />
    </TimelineItemPreview>}
  </div>;
}

function ArchitectureLinks({ entity, token, navigate }) {
  const [result, setResult] = useState(null);
  useEffect(() => {
    if (!entity) return;
    const controller = new AbortController();
    reviewRequest(`/entities/${encodeURIComponent(entity.key)}?direct_links=true`, { token, signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) setResult({ key: entity.key, data }); })
      .catch((error) => { if (!controller.signal.aborted) setResult({ key: entity.key, error: error.message }); });
    return () => controller.abort();
  }, [entity, token]);
  if (!entity) return <p className="muted">No indexed architecture object matches this file.</p>;
  const detail = result?.key === entity.key ? result : null;
  return <>
    {!detail && <p role="status">Loading architecture links…</p>}
    {detail?.error && <p role="alert">{detail.error}</p>}
    {detail?.data && (detail.data.links.length > 0 ? <ul>{detail.data.links.map((link) => {
      const route = `/${link.destination}/${encodeURIComponent(link.key)}`;
      return <li key={link.key}><a href={route} onClick={(event) => navigate(event, route)}>{link.name}</a>
        <span className="muted"> · {link.relationships.map((relation) => relation.replaceAll('_', ' ')).join(' → ')}</span>
      </li>;
    })}</ul> : <p className="muted">This file has no recorded direct architecture links.</p>)}
  </>;
}

export function GitHubFileWorkTrack({ track, layout, activeChange, selectChange, entities, token, navigate, endpoint }) {
  const [preview, setPreview] = useState(null);
  const x = (event) => layout.position(Date.parse(event.change.timestamp));
  const groups = [];
  for (const event of track.events) {
    if (groups.length && x(event) - x(groups.at(-1)[0]) < 24) groups.at(-1).push(event);
    else groups.push([event]);
  }
  const openGroup = groups.find((group) => group.some((event) => githubChangeKey(event.change) === preview?.ref));
  const item = openGroup?.find((event) => githubChangeKey(event.change) === preview.ref);
  const peers = item?.changedFiles.filter((file) => file.path !== item.file.path) ?? [];
  const matching = entities.filter((entity) => entity.entity_type === 'SourceFile'
    && (entity.source_path === track.path || track.aliases.includes(entity.source_path)));
  const entity = matching.length === 1 ? matching[0] : null;
  const first = x(track.events[0]);
  const last = x(track.events.at(-1));
  return <div className="timeline-file-work" aria-label={track.path}>
    {last > first && <div className="timeline-file-work-line" style={{ left: first, width: last - first }} />}
    {groups.map((group) => {
      const event = group[0];
      const ref = githubChangeKey(event.change);
      const title = group.length > 1 ? `${group.length} changes to ${track.path}`
        : `${event.file.status} ${event.file.path} · ${label(event.change)}`;
      return <button type="button" key={ref} className="timeline-code-point"
        style={{ left: x(event) }} aria-expanded={group === openGroup} aria-label={title} title={title}
        data-related={group.some((entry) => githubChangeKey(entry.change) === activeChange) || undefined}
        data-action={{ added: 'created', removed: 'deleted' }[event.file.status] ?? 'changed'}
        onClick={(click) => {
          setPreview(group === openGroup ? null : { ref, trigger: click.currentTarget });
          selectChange(ref);
        }}>
        {group.length > 1 ? group.length : <span aria-hidden="true" />}
      </button>;
    })}
    {item && <TimelineItemPreview title={item.file.path} trigger={preview.trigger} onClose={() => setPreview(null)}
      summary={<>
        <p>{item.file.status} · +{item.file.additions} / −{item.file.deletions} · {label(item.change)}</p>
        <p>{dateLabel.format(new Date(item.change.timestamp))} UTC · {peers.length} files changed with it</p>
        {openGroup.length > 1 && <label>Change
          <select value={preview.ref} onChange={(event) => {
            const ref = event.target.value;
            setPreview({ ...preview, ref });
            selectChange(ref);
          }}>
            {openGroup.map(({ change }) => <option key={githubChangeKey(change)} value={githubChangeKey(change)}>{label(change)}</option>)}
          </select>
        </label>}
      </>}>
      <p><a href={item.change.url} target="_blank" rel="noreferrer">{label(item.change)}</a> · {changeTime(item.change)}</p>
      <ChangeEvidence event={item.change} paths={[item.file.path]} endpoint={endpoint} token={token} />
      <h3>Work on this file</h3>
      <ul>{track.events.map(({ change, file }) => <li key={githubChangeKey(change)}>
        <a href={change.url} target="_blank" rel="noreferrer">{label(change)}</a>
        {' · '}{file.status}{file.previous_path && ` · ${file.previous_path} → ${file.path}`}
        {' · '}+{file.additions} / −{file.deletions} · {dateLabel.format(new Date(change.timestamp))}
      </li>)}</ul>
      <h3>Changed together in this GitHub change</h3>
      {peers.length ? <ul>{peers.map((file) => <li key={file.path}><code>{file.path}</code> · {file.status}</li>)}</ul>
        : <p className="muted">No other files changed.</p>}
      <h3>Recorded architecture links</h3>
      <ArchitectureLinks entity={entity} token={token} navigate={navigate} />
    </TimelineItemPreview>}
  </div>;
}
