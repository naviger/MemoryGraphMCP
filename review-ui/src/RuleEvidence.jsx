import { useEffect, useState } from 'react';
import { reviewRequest } from './api.js';
import { CodeEvidenceLink } from './Details.jsx';
import { isRevision, scopedEvidenceHref } from './evidenceLinks.js';

function LocalLink({ href, navigate, children }) {
  return <a href={href} onClick={(event) => navigate(event, href)}>{children}</a>;
}

function ExternalLink({ href, children }) {
  return /^https?:\/\//i.test(href ?? '') ? <a href={href}>{children}</a> : null;
}

function ScopedNode({ node, context, navigate }) {
  const href = scopedEvidenceHref(`/entities/${encodeURIComponent(node.key)}`, context.project, context.commit,
    context.repository ? { repository_key: context.repository } : {});
  return <LocalLink href={href} navigate={navigate}>{node.name}</LocalLink>;
}

function LinkFacts({ entry, context }) {
  const location = entry.location;
  const revision = entry.revision ?? location?.revision;
  return <>
    {location && <div><CodeEvidenceLink location={location} /></div>}
    {!location && entry.node.source_path && <div><code>{entry.node.source_path}</code></div>}
    <small className="muted">{entry.source.startsWith('reviewed-evidence:') ? 'Reviewed evidence' : entry.source}
      {revision && <> · Cited commit <code title={revision.commit}>{revision.commit.slice(0, 12)}</code></>}
      {context.commit && revision && (revision.commit !== context.commit || revision.repository_key !== context.repository)
        && ' · Different revision'}</small>
  </>;
}

function TestsRun({ evidence, context, navigate }) {
  const { run, coverage } = evidence;
  const reports = coverage.filter((item) => item.result || item.reported_failures);
  const uniqueReports = [...new Map(reports.map((item) => [item.node.key, item])).values()];
  return <section aria-labelledby="rule-tests-run">
    <h4 id="rule-tests-run">Tests actually run for the selected commit</h4>
    {!context.commit ? <p>Select a full commit SHA to check imported CI.</p> : !run ? <p>No imported CI run verified for this exact commit.</p> : <>
      <p><strong>{{ passed: 'Passed', failed: 'Failed', cancelled: 'Cancelled' }[run.status]}</strong>
        {' · '}<ExternalLink href={run.evidence_url}>CI run {run.run_id}</ExternalLink>
        {!run.evidence_url && <>CI run {run.run_id}</>}</p>
      {run.counts_reported ? <p>Entire run · {run.passed} passed · {run.failed} failed · {run.skipped} skipped</p>
        : <p>CI reported the workflow outcome without individual test counts.</p>}
      {uniqueReports.length > 0 ? <ul>{uniqueReports.map((entry) => <li key={entry.node.key}>
        <ScopedNode node={entry.node} context={context} navigate={navigate} />
        {entry.result ? <> · Reported for <code>{entry.result.source_path}</code>
          {' · '}{entry.result.passed} passed · {entry.result.failed} failed · {entry.result.skipped} skipped</>
          : <> · {entry.reported_failures} reported {entry.reported_failures === 1 ? 'failure' : 'failures'} at the linked file path</>}
      </li>)}</ul> : <p>The imported run does not identify results for any linked suite.</p>}
    </>}
  </section>;
}

function AttachEvidence({ path, context, token, onUnauthorized, onAttached }) {
  const [search, setSearch] = useState('');
  const [candidates, setCandidates] = useState(null);
  const [selected, setSelected] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(null);
  const params = { repository_key: context.repository, commit: context.commit };

  async function request(url, options = {}) {
    setBusy(true);
    setMessage(null);
    try {
      return await reviewRequest(url, { token, ...options });
    } catch (error) {
      if (error.status === 401) onUnauthorized();
      else setMessage({ error: error.message });
      return null;
    } finally {
      setBusy(false);
    }
  }

  async function find(event) {
    event.preventDefault();
    setSelected('');
    setCandidates(null);
    const found = await request(`${path}/candidates?${new URLSearchParams({ ...params, query: search.trim() })}`);
    if (found) setCandidates(found);
  }

  async function attach(event) {
    event.preventDefault();
    const updated = await request(`${path}/links`, { body: { ...params, entity_key: selected } });
    if (updated) {
      onAttached(updated);
      setSelected('');
      setMessage({ text: 'Evidence linked.' });
    }
  }

  return <details className="detail">
    <summary>Attach verified code or test coverage</summary>
    <p>Choose code or a test suite indexed at this commit. Linking a suite records coverage.</p>
    <form className="change-toolbar" onSubmit={find}>
      <label>Find indexed evidence <input type="search" value={search} maxLength={120}
        onChange={(event) => setSearch(event.target.value)} /></label>
      <button className="button outlined" disabled={busy}>Find evidence</button>
    </form>
    {candidates?.length > 0 ? <form className="change-toolbar" onSubmit={attach}>
      <label>Matching evidence <select value={selected} onChange={(event) => setSelected(event.target.value)}>
        <option value="">Choose evidence</option>
        {candidates.map((item) => <option key={item.key} value={item.key}>
          {item.name} · {item.entity_type === 'TestSuite' ? 'Test suite' : item.entity_type}{item.source_path ? ` · ${item.source_path}` : ''}
        </option>)}
      </select></label>
      <button className="button primary" disabled={!selected || busy}>Attach evidence</button>
    </form> : candidates && <p>No matching evidence indexed at the selected commit.</p>}
    {message && <p role={message.error ? 'alert' : 'status'}>{message.error ?? message.text}</p>}
  </details>;
}

export default function RuleEvidence({ entity, project, route, token, navigate, onUnauthorized }) {
  const [repository, setRepository] = useState(route.repositoryKey ?? '');
  const [commit, setCommit] = useState(route.revision ?? '');
  const [revision, setRevision] = useState(isRevision(route.revision) ? route.revision : '');
  const [state, setState] = useState(null);
  const [validation, setValidation] = useState('');
  const path = `/projects/${encodeURIComponent(project)}/rule-evidence/${encodeURIComponent(route.key)}`;
  const context = { project, repository: repository || state?.data?.repository_key, commit: revision };
  const scopeKey = `${repository}/${revision}`;

  useEffect(() => {
    const controller = new AbortController();
    const params = new URLSearchParams();
    if (route.destination === 'records') params.set('record', 'true');
    if (repository) params.set('repository_key', repository);
    if (revision) params.set('commit', revision);
    reviewRequest(`${path}?${params}`, { token, signal: controller.signal }).then((data) => {
      if (!controller.signal.aborted) setState({ data, scopeKey });
    }).catch((error) => {
      if (controller.signal.aborted) return;
      if (error.status === 401) onUnauthorized();
      else setState((previous) => ({ data: previous?.data, error: error.message, scopeKey }));
    });
    return () => controller.abort();
  }, [path, repository, revision, scopeKey, token, onUnauthorized, route.destination]);

  const data = state?.scopeKey === scopeKey && !state.error ? state.data : null;
  const repositories = state?.data?.repositories ?? [];
  function apply(event) {
    event.preventDefault();
    const value = commit.trim().toLowerCase();
    const selected = new FormData(event.currentTarget).get('repository') || '';
    if (value && !isRevision(value)) {
      setValidation('Enter a full Git commit SHA.');
      return;
    }
    if (value && !selected) {
      setValidation('Choose the source repository for this commit.');
      return;
    }
    setValidation('');
    setRepository(selected);
    setRevision(value);
    const url = new URL(window.location.href);
    if (selected) url.searchParams.set('repository_key', selected);
    else url.searchParams.delete('repository_key');
    if (value) url.searchParams.set('revision', value);
    else url.searchParams.delete('revision');
    window.history.replaceState(window.history.state, '', url);
  }

  return <section className="rule-evidence" aria-labelledby="rule-evidence-title">
    <h3 id="rule-evidence-title">Implementation and test evidence</h3>
    <form className="change-toolbar" onSubmit={apply}>
      <label>Source repository <select name="repository" defaultValue={context.repository ?? ''}
        key={JSON.stringify([repositories.map((item) => item.key), repository])}>
        <option value="">Choose repository</option>
        {repositories.map((item) => <option key={item.key} value={item.key}>{item.name}</option>)}
      </select></label>
      <label>Commit revision <input value={commit} maxLength={64} spellCheck={false}
        onChange={(event) => setCommit(event.target.value)} placeholder="Full Git commit SHA" /></label>
      <button className="button outlined">Apply revision</button>
    </form>
    {validation && <p role="alert">{validation}</p>}
    {state?.scopeKey === scopeKey && state.error ? <p role="alert">{state.error}</p>
      : !data ? <p role="status">Loading implementation and test evidence…</p> : <>
        {data.applicability === 'confirmed' && <p>ADR implementation confirmed for the selected commit.</p>}
        {data.applicability === 'unconfirmed' && <p>ADR applicability is unconfirmed for the selected commit.</p>}
        {data.applicability === 'constraint' && <p>Recorded enforcement status · {entity?.enforcement_status?.replaceAll('_', ' ') ?? 'Unrecorded'}</p>}
        <section aria-labelledby="rule-implementation">
          <h4 id="rule-implementation">{data.rule.entity_type === 'Constraint' ? 'Linked code and constraint scope' : 'Linked implementation'}</h4>
          {data.confirmed_implementation.length > 0 && <ul>{data.confirmed_implementation.map((item) =>
            <li key={`${item.entity_key}/${item.source}`}>
              <ScopedNode node={{ key: item.entity_key, name: item.name }} context={context} navigate={navigate} />
              {item.url && <> · <ExternalLink href={item.url}>Commit evidence</ExternalLink></>}
            </li>)}</ul>}
          {data.implementation.length > 0 ? <ul>{data.implementation.map((entry) =>
            <li key={`${entry.node.key}/${entry.relationship}/${entry.source}`}>
              <ScopedNode node={entry.node} context={context} navigate={navigate} />
              {entry.relationship === 'constrains' && ' · Constrained code'}
              <LinkFacts entry={entry} context={context} />
            </li>)}</ul> : data.confirmed_implementation.length === 0 && <p>No implementation links recorded.</p>}
        </section>
        <section aria-labelledby="rule-coverage">
          <h4 id="rule-coverage">Linked test coverage</h4>
          {data.coverage.length > 0 ? <ul>{data.coverage.map((entry) =>
            <li key={`${entry.node.key}/${entry.source}`}>
              <ScopedNode node={entry.node} context={context} navigate={navigate} />
              <LinkFacts entry={entry} context={context} />
            </li>)}</ul> : <p>No test suites linked.</p>}
        </section>
        <TestsRun evidence={data} context={context} navigate={navigate} />
        {data.can_attach && revision && context.repository && <AttachEvidence key={scopeKey} path={`/projects/${encodeURIComponent(project)}/rule-evidence/${encodeURIComponent(data.rule.key)}`} context={context}
          token={token} onUnauthorized={onUnauthorized} onAttached={(updated) => setState({ data: updated, scopeKey })} />}
      </>}
  </section>;
}
