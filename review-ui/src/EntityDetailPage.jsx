import { TaskCompletionReview } from './TaskCompletionReview.jsx';
import { TaskActivity, TaskBlockers, TaskState, TaskStateActions } from './TaskDetailSections.jsx';
import RuleEvidence from './RuleEvidence.jsx';
import { ContextHelp } from './ContextHelp.jsx';
import { MarkdownEditor } from './MarkdownEditor.jsx';
import { SimilarRecords } from './SimilarRecords.jsx';
import { CircleAlert, FileCode2, FileText, FlaskConical, Link2, Waypoints } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { reviewRequest } from './api.js';
import { CodeEvidenceLink, DetailLink, ValidationEvidence, ValidityDates, formatScore } from './Details.jsx';

const LINK_GROUPS = [
  ['ADR', 'ADRs', FileText],
  ['Service', 'Services', Waypoints],
  ['SourceFile', 'Source files', FileCode2],
  ['TestSuite', 'Tests', FlaskConical],
];

const ENTITY_NAMES = Object.fromEntries(LINK_GROUPS.map(([type, title]) => [type, title]));
const dateTime = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });

function ConfidenceHistory({ history }) {
  if (!history.length) return <p className="muted">No validations recorded.</p>;
  return (
    <div className="table-scroll">
      <table className="confidence-history">
        <thead><tr><th scope="col">Validated</th><th scope="col">Reviewer</th>
          <th scope="col">Previous</th><th scope="col">Resulting</th></tr></thead>
        <tbody>
          {history.slice().reverse().map((entry, index) => (
            <tr key={`${entry.checked_at}-${index}`}>
              <td><time dateTime={entry.checked_at}>{dateTime.format(new Date(entry.checked_at))}</time></td>
              <td>{entry.reviewer}</td>
              <td>{formatScore(entry.previous_confidence)}</td>
              <td>{formatScore(entry.new_confidence)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const EMBEDDING_STATES = {
  matches: 'Matches active search profile',
  mismatch: 'Does not match active search profile',
  missing: 'No stored embedding',
  unknown: 'Active search profile unavailable',
};

function EmbeddingDiagnostics({ embedding }) {
  const facts = [
    ['Provider', embedding.provider],
    ['Model', embedding.model],
    ['Version', embedding.version],
    ['Dimensions', embedding.dimension],
    ['Compatibility', EMBEDDING_STATES[embedding.state]],
  ];
  return (
    <details className="record-section embedding-diagnostics">
      <summary>Embedding diagnostics</summary>
      <dl className="facts">{facts.map(([label, value]) => (
        <div key={label}><dt>{label}</dt><dd>{value ?? 'Unrecorded'}</dd></div>
      ))}</dl>
    </details>
  );
}

function RecordDetails({ record, embedding }) {
  return (
    <>
      <ValidationEvidence record={record} />
      <ValidityDates record={record} />
      {record.decision ? (
        <dl className="record-text">
          {Object.entries({ Decision: record.decision, Rationale: record.rationale, Consequences: record.consequences })
            .filter(([, value]) => value).map(([label, value]) => (
              <div key={label}><dt>{label}</dt><dd>{value}</dd></div>
          ))}
        </dl>
      ) : <p className="record-content">{record.content}</p>}
      <section className="record-section">
        <h2>Confidence history</h2>
        <ConfidenceHistory history={record.validation_history} />
      </section>
      {embedding && <EmbeddingDiagnostics key={record.key} embedding={embedding} />}
    </>
  );
}

function RelatedEntities({ links, navigate, direct = false }) {
  const groups = direct ? LINK_GROUPS.filter(([type]) => links.some((link) => link.entity_type === type)) : LINK_GROUPS;
  return (
    <section className="links-panel" aria-labelledby="links-heading">
      <h2 id="links-heading"><Link2 size={18} aria-hidden="true" /> {direct ? 'Direct evidence links' : 'Linked entities'}</h2>
      {!groups.length && <p className="muted">No directly linked decisions, code, services, or tests.</p>}
      {groups.map(([type, label, Icon]) => {
        const group = links.filter((link) => link.entity_type === type);
        return (
          <div className="link-group" key={type}>
            <h3><Icon size={16} aria-hidden="true" /> {label} <span>{group.length}</span></h3>
            {group.length ? (
              <ul>
                {group.map((link) => (
                  <li key={`${link.destination}/${link.key}`}>
                    <DetailLink destination={link.destination} entityKey={link.key} navigate={navigate}>{link.name}</DetailLink>
                    {link.source_path && <code>{link.source_path}</code>}
                    <CodeEvidenceLink location={link.code_location} label="Indexed source at" />
                    {(link.cited_code || []).filter((location) =>
                      location.revision.commit !== link.code_location?.revision.commit
                      || location.path !== link.code_location?.path
                      || location.line !== link.code_location?.line
                    ).map((location, index) => <CodeEvidenceLink
                      key={index} location={location} label="Linked evidence at" />)}
                    <span>{link.relationships.map((kind) => kind.replaceAll('_', ' ')).join(' · ')}
                      {link.index_state === 'stale' ? ' · Stale index' : ''}</span>
                  </li>
                ))}
              </ul>
            ) : <p className="muted">No links recorded.</p>}
          </div>
        );
      })}
    </section>
  );
}

const CAPTURE_STATE = {
  linked: 'Linked to captured commit',
  awaiting_capture: 'Awaiting capture',
  unlinked: 'Captured commit is not linked',
};

function TaskCompletionEvidence({ evidence, navigate }) {
  return <section className="detail task-completion-evidence" aria-label="Completion evidence">
    <h2>Completion evidence</h2>
    {evidence.outcome && <p className="record-content">{evidence.outcome}</p>}
    {evidence.missing.length > 0 && <>
      <h3>Missing evidence</h3>
      <ul>{evidence.missing.map((item) => <li key={item}>{item}</li>)}</ul>
    </>}
    {evidence.evidence_gap && <p><strong>Reason recorded:</strong> {evidence.evidence_gap}</p>}
    <h3>Implementation commits</h3>
    {evidence.commits.length ? <ul>{evidence.commits.map((commit) => {
      const link = `/entities/${encodeURIComponent(commit.capture_key)}`;
      return <li key={`${commit.repository_key}:${commit.sha}`}>
        <strong>{commit.repository_name}</strong>{commit.branch && ` · ${commit.branch}`}
        {' · '}{commit.delivery_url
          ? <a href={commit.delivery_url} target="_blank" rel="noreferrer">{commit.delivery}</a>
          : commit.delivery}
        <div>{commit.capture_key
          ? <a href={link} onClick={(event) => navigate(event, link)}><code>{commit.sha}</code></a>
          : <code>{commit.sha}</code>}</div>
        <div>{CAPTURE_STATE[commit.capture_status]}</div>
        {Object.entries(commit.implementation_adr_names ?? {}).length > 0 && <ul aria-label="Implemented decisions">
          {Object.entries(commit.implementation_adr_names).map(([key, name]) => (
            <li key={key}><DetailLink destination="entities" entityKey={key} navigate={navigate}>{name}</DetailLink></li>
          ))}
        </ul>}
      </li>;
    })}</ul> : <p>None recorded.</p>}
    <h3>Reported checks</h3>
    {evidence.checks.length ? <ul>{evidence.checks.map((check, index) => <li key={index}>
      <code>{check.command}</code> · <strong>{check.result}</strong>
      {check.tested_commit && <div>Tested commit <code>{check.tested_commit}</code></div>}
      {check.details && <div>{check.details}</div>}
      {check.evidence_url && <a href={check.evidence_url} target="_blank" rel="noreferrer">Check evidence</a>}
    </li>)}</ul> : <p>None reported.</p>}
    <h3>Imported CI</h3>
    {evidence.ci_runs.length ? <ul>{evidence.ci_runs.map((run) => <li key={`${run.repository_key}:${run.run_id}`}>
      <strong>{run.source === 'github-actions' ? 'GitHub Actions' : run.source}</strong>
      {' · '}{run.run_id} · {run.status}
      <div>{run.counts_reported === false ? "Individual test counts unavailable" : `${run.passed} passed, ${run.failed} failed, ${run.skipped} skipped`}</div>
      <div>Tested commit <code>{run.commit}</code></div>
    </li>)}</ul> : <p>No matching CI run imported.</p>}
  </section>;
}

function OpenTaskFields({ task, save }) {
  const [name, setName] = useState(task.name);
  const [description, setDescription] = useState(task.description ?? '');
  const [saving, setSaving] = useState(false);
  const [status, setStatus] = useState(null);
  const changed = name !== task.name || description !== (task.description ?? '');

  async function submit(event) {
    event.preventDefault();
    if (!changed || saving) return;
    setSaving(true);
    setStatus(null);
    try {
      const updated = await save({ name, description });
      setName(updated.name);
      setDescription(updated.description);
      setStatus({ text: 'Task saved.' });
    } catch (error) {
      setStatus({ text: error.message, error: true });
    } finally {
      setSaving(false);
    }
  }

  return <form className="workspace-form" onSubmit={submit}>
    <label>Title<input value={name} onChange={(event) => { setStatus(null); setName(event.target.value); }}
      maxLength={500} required disabled={saving} /></label>
    <MarkdownEditor label="Description" value={description} onChange={(value) => {
      setStatus(null);
      setDescription(value);
    }} maxLength={8000} disabled={saving} />
    <div className="workspace-actions">
      <button type="submit" className="button primary" disabled={saving || !changed || !name.trim()}>
        {saving ? 'Saving…' : 'Save task'}
      </button>
    </div>
    {status && <p className={status.error ? 'status error' : undefined}
      role={status.error ? 'alert' : 'status'}>{status.text}</p>}
  </form>;
}

export function EntityDetailPage({ route, projectKey, token, navigate, onUnauthorized, returnTo }) {
  const [detail, setDetail] = useState(null);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    reviewRequest(`/${route.destination}/${encodeURIComponent(route.key)}`, { token, signal: controller.signal })
      .then(setDetail)
      .catch((err) => {
        if (err.name === 'AbortError') return;
        if (err.status === 401) onUnauthorized();
        else setError(err.message);
      });
    return () => controller.abort();
  }, [route.destination, route.key, token, attempt, onUnauthorized]);

  const { record, entity, task_edit_project_key: editProject, task_project_key: taskProject } = detail ?? {};
  const isTask = entity?.entity_type === 'Task';
  const [activity, setActivity] = useState(null);
  const [showCompletion, setShowCompletion] = useState(false);
  const taskPath = isTask && taskProject
    ? `/projects/${encodeURIComponent(taskProject)}/workspace/tasks/${encodeURIComponent(entity.key)}` : null;
  const send = useCallback((suffix, body) => reviewRequest(
    `/projects/${encodeURIComponent(taskProject)}${suffix}`, { token, body },
  ), [taskProject, token]);
  useEffect(() => {
    if (!taskPath) return;
    const controller = new AbortController();
    reviewRequest(`${taskPath}/details`, { token, signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) setActivity({ path: taskPath, data }); })
      .catch((error) => {
        if (controller.signal.aborted) return;
        if (error.status === 401) onUnauthorized();
        else setActivity({ path: taskPath, error: error.message });
      });
    return () => controller.abort();
  }, [taskPath, token, attempt, onUnauthorized]);
  const workspace = activity?.path === taskPath ? activity?.data : null;
  const taskDetailError = activity?.path === taskPath ? activity?.error : null;

  function refreshTask() {
    setAttempt((current) => current + 1);
  }

  async function saveState(status) {
    try {
      await reviewRequest(taskPath, { token, body: { status } });
      refreshTask();
    } catch (error) {
      if (error.status === 401) onUnauthorized();
      throw error;
    }
  }
  async function saveTask(body) {
    try {
      const updated = await reviewRequest(
        `/projects/${encodeURIComponent(editProject)}/workspace/tasks/${encodeURIComponent(entity.key)}/edit`,
        { token, body },
      );
      setDetail((current) => ({ ...current, entity: updated }));
      refreshTask();
      return updated;
    } catch (error) {
      if (error.status === 401) onUnauthorized();
      throw error;
    }
  }
  return (
    <>
      <nav className="record-navigation" aria-label="Record navigation">
        {returnTo ? <a href={returnTo} onClick={(event) => {
          if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.shiftKey
            || event.altKey || event.button !== 0) return;
          event.preventDefault();
          window.history.back();
        }}>Back to previous view</a> : <a href="/" onClick={(event) => navigate(event, '/')}>Back to Home</a>}
      </nav>
      {error ? (
        <div>
          <p className="status error" role="alert"><CircleAlert size={18} aria-hidden="true" />{error}</p>
          <button type="button" className="button outlined" onClick={() => { setError(''); setAttempt(attempt + 1); }}>Retry</button>
        </div>
      ) : !detail ? <p className="initial-status" role="status">Loading record details…</p> : (
        <>
          <header className="page-heading record-heading">
            <div>
              {!isTask && <p className="item-key">{record?.key ?? entity.key}</p>}
              <div className="heading-with-help"><h1>{record?.title ?? entity.name}</h1><ContextHelp topic="records" /></div>
              <p>{record?.kind === 'adr' ? 'ADR' : record?.kind ?? ENTITY_NAMES[entity?.entity_type] ?? entity?.entity_type}
                {record?.status && ` · ${record.status}`}{entity?.index_state === 'stale' && ' · Stale index'}</p>
              {isTask && <TaskState task={entity} workspace={workspace} />}
            </div>
          </header>
          <div className="record-layout">
            <article className="detail record-body">
              {record ? <RecordDetails record={record} embedding={detail.embedding} /> : (
                <>
                  {entity.entity_type === 'Constraint' && entity.rule && <p className="record-content">{entity.rule}</p>}
                  {entity.source_path && <dl className="facts"><div><dt>Source path</dt><dd><code>{entity.source_path}</code></dd></div></dl>}
                  {detail.code_location && <dl className="facts">
                    <div><dt>Repository key</dt><dd><code>{detail.code_location.revision.repository_key}</code></dd></div>
                    <div><dt>Indexed revision</dt><dd><CodeEvidenceLink location={detail.code_location} /></dd></div>
                  </dl>}
                  {entity.index_state && !detail.code_location && <p className="muted">Indexed revision unavailable.</p>}
                  {entity.description && <p className="record-content">{entity.description}</p>}
                  {editProject && <details className="task-detail-section">
                    <summary>Edit task</summary>
                    <OpenTaskFields task={entity} save={saveTask} />
                  </details>}
                  {detail.task_completion && <TaskCompletionEvidence evidence={detail.task_completion} navigate={navigate} />}
                  {isTask && taskPath && !workspace && !taskDetailError && <p role="status">Loading task details…</p>}
                  {isTask && taskDetailError && <p role="alert" className="status error">{taskDetailError}</p>}
                  {isTask && workspace && <>
                    <TaskBlockers workspace={workspace} projectKey={taskProject} navigate={navigate} />
                    {workspace.can_change_state && <TaskStateActions task={entity} save={saveState} />}
                    {['open', 'in_progress'].includes(entity.status) && <details className="task-detail-section"
                      onToggle={(event) => setShowCompletion(event.currentTarget.open)}>
                      <summary>Completion review</summary>
                      {showCompletion && <TaskCompletionReview task={entity} projectKey={taskProject}
                        token={token} navigate={navigate} onUnauthorized={onUnauthorized}
                        onCompleted={(updated) => {
                          setDetail((current) => ({ ...current, entity: updated, task_edit_project_key: null }));
                          refreshTask();
                        }} />}
                    </details>}
                    <TaskActivity task={entity} workspace={workspace} send={send} navigate={navigate} />
                  </>}
                  {entity.evidence?.length > 0 && <section>
                    <h3>Evidence</h3>
                    <ul>{entity.evidence.map((citation, index) => <li key={index}>{citation}</li>)}</ul>
                  </section>}
                  {!editProject && !entity.source_path && !entity.description && !detail.code_location && <p className="muted">No additional details recorded.</p>}
                </>
              )}
              {projectKey && (record?.kind === 'adr' || ['ADR', 'Constraint'].includes(entity?.entity_type)) && <RuleEvidence
                entity={entity} project={projectKey} route={route} token={token} navigate={navigate}
                onUnauthorized={onUnauthorized} />}
            </article>
            <div className="record-related">
              <RelatedEntities links={detail.links} navigate={navigate} direct={isTask} />
              {record && <div className="detail"><SimilarRecords key={record.key} recordKey={record.key}
                token={token} navigate={navigate} onUnauthorized={onUnauthorized} /></div>}
            </div>
          </div>
        </>
      )}
    </>
  );
}
