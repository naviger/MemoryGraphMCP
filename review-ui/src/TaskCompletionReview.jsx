import { useEffect, useId, useState } from 'react';
import { reviewRequest } from './api.js';
import { scopedEvidenceHref } from './evidenceLinks.js';

const STATES = { open: 'Open', in_progress: 'In progress', done: 'Completed', cancelled: 'Cancelled' };
const ISSUE_TYPES = [['missing', 'Missing evidence'], ['failed', 'Failed evidence'], ['conflicting', 'Conflicting evidence']];
const EMPTY_COMMIT = { repository_key: '', sha: '', delivery: 'local', delivery_url: '' };
const EMPTY_CHECK = { command: '', result: 'passed', tested_commit: '', evidence_url: '' };
const dates = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });

function EntityLink({ entityKey, projectKey, navigate, children }) {
  const href = scopedEvidenceHref(`/entities/${encodeURIComponent(entityKey)}`, projectKey);
  return <a href={href} onClick={(event) => navigate(event, href)}>{children}</a>;
}

function EvidenceLink({ href, children }) {
  return /^https?:\/\//i.test(href ?? '') ? <a href={href}>{children}</a> : children;
}

function EvidenceSummary({ data, projectKey, navigate, title }) {
  return <section className="task-review-summary" aria-label={title}>
    <h3>{title}</h3>
    <section>
      <h4>Explicit prerequisites</h4>
      {data.prerequisites.length > 0 && <ul>{data.prerequisites.map((item) => <li key={item.key}>
        <EntityLink entityKey={item.key} projectKey={projectKey} navigate={navigate}>{item.name}</EntityLink>
        {' · '}<strong>{STATES[item.status]}</strong>{item.status !== 'done' && ' · Prerequisite incomplete'}
        {item.source === 'task_record' && <span className="muted"> · Declared in task record</span>}
      </li>)}</ul>}
      {data.unavailable_prerequisites && <p>Some prerequisite details are unavailable in this project.</p>}
      {data.prerequisites.length === 0 && !data.unavailable_prerequisites && <p>No explicit prerequisites recorded.</p>}
    </section>
    <section>
      <h4>Outcome and execution</h4>
      {data.proposed_outcome && <p className="record-content">{data.proposed_outcome}</p>}
      {data.recorded_outcome && <p><EntityLink entityKey={data.recorded_outcome.key}
        projectKey={projectKey} navigate={navigate}>Recorded task outcome</EntityLink>{' · '}{data.recorded_outcome.summary}</p>}
      {data.latest_execution && <p><EntityLink entityKey={data.latest_execution.key} projectKey={projectKey}
        navigate={navigate}>Latest execution</EntityLink>{' · '}{data.latest_execution.state.toLowerCase().replaceAll('_', ' ')}
        {data.latest_execution.summary && <> · {data.latest_execution.summary}</>}</p>}
    </section>
    {ISSUE_TYPES.map(([kind, label]) => {
      const messages = [...new Set(data.issues.filter((item) => item.kind === kind).map((item) => item.message))];
      return messages.length > 0 && <section className="task-review-issues" data-kind={kind} key={kind}>
        <h4>{label}</h4>
        <ul>{messages.map((message) => <li key={message}>{message}</li>)}</ul>
      </section>;
    })}
    {data.evidence_gap && <p><strong>Evidence note</strong> · {data.evidence_gap}</p>}
    <section>
      <h4>Implementation commits</h4>
      {data.commits.length > 0 ? <ul>{data.commits.map((item) => {
        const repo = data.repositories.find((entry) => entry.key === item.repository_key);
        const href = repo?.github_repository ? `https://github.com/${repo.github_repository}/commit/${item.sha}` : null;
        return <li key={`${item.repository_key}/${item.sha}`}>
          {item.repository_name} · <EvidenceLink href={href}><code>{item.sha}</code></EvidenceLink>
          {' · '}<EvidenceLink href={item.delivery_url}>{item.delivery}</EvidenceLink>
          {item.capture_key && <> · <EntityLink entityKey={item.capture_key} projectKey={projectKey} navigate={navigate}>Captured commit</EntityLink></>}
        </li>;
      })}</ul> : <p>No implementation commits supplied.</p>}
    </section>
    <section>
      <h4>Reported checks</h4>
      {data.checks.length > 0 ? <ul>{data.checks.map((item, index) => <li key={index}>
        <EvidenceLink href={item.evidence_url}><code>{item.command}</code></EvidenceLink>
        {' · '}<strong>{item.result}</strong>{item.tested_commit && <> · <code>{item.tested_commit}</code></>}
      </li>)}</ul> : <p>No checks supplied.</p>}
    </section>
    <section>
      <h4>CI for implementation commits</h4>
      {data.ci_runs.length > 0 ? <ul>{data.ci_runs.map((item) => <li key={`${item.repository_key}/${item.run_id}`}>
        <EvidenceLink href={item.evidence_url}>CI run {item.run_id}</EvidenceLink>
        {' · '}<strong>{item.status}</strong> · <code>{item.commit}</code>
        {item.counts_reported ? <div>{item.passed} passed · {item.failed} failed · {item.skipped} skipped</div>
          : <div>Workflow outcome only. Individual test counts unavailable.</div>}
      </li>)}</ul> : <p>No matching exact-commit CI run imported.</p>}
    </section>
    <section>
      <h4>Deployment evidence</h4>
      {data.deployments.length > 0 ? <ul>{data.deployments.map((item) => <li key={item.key}>
        <EntityLink entityKey={item.key} projectKey={projectKey} navigate={navigate}>{item.name}</EntityLink>
        {' · '}{item.environment ?? 'Environment unrecorded'} · <code>{item.commit}</code>
        <div>{item.component_count ? `${item.component_count} verified component${item.component_count === 1 ? '' : 's'}`
          : 'Deployment record without component receipts'} · {dates.format(new Date(item.verified_at))}</div>
        {item.evidence_url && <EvidenceLink href={item.evidence_url}>Deployment source</EvidenceLink>}
      </li>)}</ul> : <p>No deployment receipt recorded for this task or the supplied commits.</p>}
    </section>
  </section>;
}

function CommitFields({ rows, setRows, repositories, disabled }) {
  return <>
    {rows.map((row, index) => {
      const set = (key) => (event) => setRows(rows.map((item) =>
        item.id === row.id ? { ...item, [key]: event.target.value } : item));
      return <fieldset key={row.id} className="task-evidence-inputs" disabled={disabled}>
        <legend>Implementation commit {index + 1}</legend>
        <label>Repository <select required value={row.repository_key} onChange={set('repository_key')}>
          <option value="">Choose repository</option>
          {repositories.map(({ key, name }) => <option key={key} value={key}>{name}</option>)}
        </select></label>
        <label>Commit SHA <input required pattern="([a-fA-F0-9]{40}|[a-fA-F0-9]{64})" maxLength={64}
          value={row.sha} onChange={set('sha')} spellCheck={false} /></label>
        <label>Delivery <select value={row.delivery} onChange={set('delivery')}>
          <option value="local">Local</option><option value="merged">Merged</option><option value="deployed">Deployed</option>
        </select></label>
        <label>Delivery evidence URL <input type="url" required={row.delivery !== 'local'}
          value={row.delivery_url} onChange={set('delivery_url')} /></label>
        <button type="button" className="button outlined" onClick={() => setRows(rows.filter((item) => item.id !== row.id))}>
          Remove commit
        </button>
      </fieldset>;
    })}
  </>;
}

function CheckFields({ rows, setRows, disabled }) {
  return rows.map((row, index) => {
    const set = (key) => (event) => setRows(rows.map((item) =>
      item.id === row.id ? { ...item, [key]: event.target.value } : item));
    return <fieldset key={row.id} className="task-evidence-inputs" disabled={disabled}>
      <legend>Reported check {index + 1}</legend>
      <label>Check command <input required maxLength={500} value={row.command} onChange={set('command')} /></label>
      <label>Check result <select value={row.result} onChange={set('result')}>
        <option value="passed">Passed</option><option value="failed">Failed</option>
        <option value="skipped">Skipped</option><option value="blocked">Blocked</option>
      </select></label>
      <label>Tested commit SHA <input pattern="([a-fA-F0-9]{40}|[a-fA-F0-9]{64})" maxLength={64}
        value={row.tested_commit} onChange={set('tested_commit')} spellCheck={false} /></label>
      <label>Check evidence URL <input type="url" value={row.evidence_url} onChange={set('evidence_url')} /></label>
      <button type="button" className="button outlined" onClick={() => setRows(rows.filter((item) => item.id !== row.id))}>
        Remove check
      </button>
    </fieldset>;
  });
}

export function TaskCompletionReview({ task, projectKey, token, navigate, onUnauthorized, onCompleted, startEditing = false, close }) {
  const formId = useId();
  const [baseline, setBaseline] = useState(null);
  const [outcome, setOutcome] = useState('');
  const [evidenceGap, setEvidenceGap] = useState('');
  const [commits, setCommits] = useState([]);
  const [checks, setChecks] = useState([]);
  const [editing, setEditing] = useState(startEditing);
  const [reviewed, setReviewed] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const taskPath = `/projects/${encodeURIComponent(projectKey)}/workspace/tasks/${encodeURIComponent(task.key)}`;
  const reviewPath = `${taskPath}/completion-review`;

  useEffect(() => {
    const controller = new AbortController();
    reviewRequest(reviewPath, { token, signal: controller.signal }).then((data) => {
      if (!controller.signal.aborted) setBaseline(data);
    }).catch((err) => {
      if (controller.signal.aborted) return;
      if (err.status === 401) onUnauthorized();
      else setError(err.message);
    });
    return () => controller.abort();
  }, [reviewPath, token, onUnauthorized]);

  const body = {
    status: 'done', outcome: outcome.trim() || null, evidence_gap: evidenceGap.trim() || null,
    commits: commits.map(({ id, ...item }) => ({
      ...item, sha: item.sha.trim().toLowerCase(), delivery_url: item.delivery_url || null,
    })),
    checks: checks.map(({ id, ...item }) => ({
      ...item, command: item.command.trim(), tested_commit: item.tested_commit.trim().toLowerCase() || null,
      evidence_url: item.evidence_url || null,
    })),
  };
  const snapshot = JSON.stringify(body);
  const currentReview = reviewed?.snapshot === snapshot ? reviewed.data : null;
  const data = currentReview ?? baseline;

  async function submit(event) {
    event.preventDefault();
    const completing = event.nativeEvent.submitter?.value === 'complete';
    if (completing && (!currentReview?.can_complete || !body.outcome)) return;
    setBusy(true);
    setError('');
    try {
      const result = await reviewRequest(completing ? taskPath : reviewPath, { token, body });
      if (completing) onCompleted(result);
      else setReviewed({ data: result, snapshot });
    } catch (err) {
      if (err.status === 401) onUnauthorized();
      else setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  const form = editing && data?.can_complete;
  return <section className={startEditing ? 'detail task-precompletion' : 'task-precompletion'} aria-label="Completion review">
    {startEditing && <h3>Complete {task.name}</h3>}
    {!data && !error && <p role="status">Loading prerequisites and evidence…</p>}
    {data?.active_execution && <p>A task execution is active. Completion is available when it ends.</p>}
    {form && <form id={formId} className="workspace-form" onSubmit={submit}>
      <label>Outcome <textarea value={outcome} maxLength={8000} rows={3} disabled={busy}
        onChange={(event) => setOutcome(event.target.value)} /></label>
      <CommitFields rows={commits} setRows={setCommits} repositories={data.repositories} disabled={busy} />
      <CheckFields rows={checks} setRows={setChecks} disabled={busy} />
      <div className="workspace-actions">
        <button type="button" className="button outlined" disabled={busy || commits.length >= 20 || !data.repositories.length}
          onClick={() => setCommits([...commits, { ...EMPTY_COMMIT, repository_key: data.repositories.length === 1
            ? data.repositories[0].key : '', id: crypto.randomUUID() }])}>Add commit</button>
        <button type="button" className="button outlined" disabled={busy || checks.length >= 30}
          onClick={() => setChecks([...checks, { ...EMPTY_CHECK, id: crypto.randomUUID() }])}>Add check</button>
      </div>
      <label>Evidence note <input value={evidenceGap} maxLength={500} disabled={busy}
        onChange={(event) => setEvidenceGap(event.target.value)} placeholder="Optional reason for a gap" /></label>
      <div className="workspace-actions">
        <button className="button outlined" value="review" disabled={busy}>Review completion evidence</button>
        {close ? <button type="button" className="button outlined" onClick={close}>Close</button>
          : <button type="button" className="button outlined" onClick={() => setEditing(false)}>Hide editor</button>}
      </div>
      {reviewed && !currentReview && <p role="status">Evidence changed. Review it again before completing.</p>}
      {currentReview && <p role="status">{body.outcome ? 'Evidence reviewed. Check any findings before completing.' : 'Supply an outcome before completing.'}</p>}
    </form>}
    {!form && baseline?.can_complete && <button type="button" className="button outlined" onClick={() => setEditing(true)}>
      Prepare completion
    </button>}
    {!form && close && <button type="button" className="button outlined" onClick={close}>Close</button>}
    {error && <p role="alert" className="status error">{error}</p>}
    {data && <EvidenceSummary data={data} projectKey={projectKey} navigate={navigate}
      title={currentReview ? 'Reviewed completion evidence' : 'Evidence and prerequisites before completion'} />}
    {form && currentReview && <button form={formId} className="button primary" value="complete"
      disabled={busy || !body.outcome}>Complete task</button>}
  </section>;
}
