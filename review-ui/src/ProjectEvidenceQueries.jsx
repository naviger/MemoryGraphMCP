import { useEffect, useState } from 'react';
import { reviewRequest } from './api.js';
import { isRevision, relationshipHref, scopedEvidenceHref } from './evidenceLinks.js';
import { formatDate } from './Details.jsx';
import ProjectRuntimeImpact from './ProjectRuntimeImpact.jsx';

const QUERIES = [
  ['release', 'Release evidence gaps', 'delivery-evidence'],
  ['runtime', 'Runtime dependency impact', null],
  ['observations', 'Observation subjects', 'observation-subjects'],
];
const RELEASE_GAP = {
  missing: 'Passing exact-commit CI evidence missing',
  failed: 'Exact-commit CI failed',
  conflicting: 'Conflicting CI evidence',
};

function LocalLink({ href, navigate, children }) {
  return <a href={href} onClick={(event) => navigate(event, href)}>{children}</a>;
}

function OriginalEvidence({ href, children }) {
  return /^https?:\/\//i.test(href ?? '') ? <a href={href}>{children}</a> : null;
}

function ReleaseGaps({ data, project, revision, navigate }) {
  const rows = data.components.flatMap((component) => {
    const recorded = component.receipts.length ? component.receipts : component.evidence ? [component.evidence] : [];
    return recorded.length ? recorded.filter((item) => item.ci_status !== 'verified')
      .map((item) => ({ component, item })) : [{ component }];
  });
  rows.push(...data.unassigned.map((item) => ({ item })));
  const entityHref = (key) => scopedEvidenceHref(`/entities/${encodeURIComponent(key)}`, project, revision);
  return <section aria-labelledby="release-gap-title">
    <h3 id="release-gap-title">Release evidence gaps</h3>
    <p className="muted">{revision ? 'Deployment records for the exact selected commit.' : 'Latest verified deployment for each recorded component and environment.'}</p>
    {rows.length ? <div className="change-table-scroll"><table className="change-table">
      <thead><tr><th scope="col">Component or deployment</th><th scope="col">Evidence gap</th><th scope="col">Evidence</th></tr></thead>
      <tbody>{rows.map(({ component, item }) => {
        const deployment = item?.deployment;
        const run = item?.ci_run;
        return <tr key={`${component?.key ?? ''}/${deployment?.key ?? ''}`}>
          <th scope="row"><LocalLink href={entityHref(component?.key ?? deployment.key)} navigate={navigate}>
            {component?.name ?? deployment.name}
          </LocalLink>{deployment?.environment && <div className="muted">{deployment.environment}</div>}</th>
          <td>{!deployment ? 'No verified deployment recorded' : !component ? 'No verified component linked' : RELEASE_GAP[item.ci_status]}
            {!component && RELEASE_GAP[item.ci_status] && <div>{RELEASE_GAP[item.ci_status]}</div>}</td>
          <td>{deployment && <>
            <LocalLink href={entityHref(deployment.key)} navigate={navigate}>Deployment record</LocalLink>
            {' · '}<code title={deployment.revision.commit}>{deployment.revision.commit.slice(0, 12)}</code>
            {deployment.evidence_url && <div><OriginalEvidence href={deployment.evidence_url}>Deployment source</OriginalEvidence></div>}
            {component && <div><LocalLink href={relationshipHref({
              source: deployment.key, target: component.key, kind: 'deploys', project, revision,
            })} navigate={navigate}>Open deployment relationship in Graph</LocalLink></div>}
            {run && <div>
              <LocalLink href={entityHref(run.key)} navigate={navigate}>{run.name}</LocalLink>
              {run.evidence_url && <> · <OriginalEvidence href={run.evidence_url}>CI source</OriginalEvidence></>}
            </div>}
          </>}</td>
        </tr>;
      })}</tbody>
    </table></div> : <p>{data.components.length ? 'No release evidence gaps in the recorded deployments.' : 'No components or deployment evidence recorded.'}</p>}
    {data.unassigned_count > data.unassigned.length && <p>Showing {data.unassigned.length} of {data.unassigned_count} deployments without linked components.</p>}
  </section>;
}

function ObservationSubjects({ data, project, revision, navigate }) {
  return <section aria-labelledby="observation-subject-title">
    <h3 id="observation-subject-title">Observation subjects</h3>
    <p className="muted">Observations with an explicit subject relationship{revision ? ' at the selected commit' : ''}.</p>
    {data.observations.length ? <ul className="project-inventory-list">{data.observations.map((item) => (
      <li className="detail" key={item.key}>
        <h4><LocalLink href={scopedEvidenceHref(`/entities/${encodeURIComponent(item.key)}`, project, revision)} navigate={navigate}>{item.name}</LocalLink></h4>
        <p className="muted">{item.source} · {formatDate(item.timestamp)}</p>
        <p>{item.summary}</p>
        <ul>{item.subjects.map((subject) => <li key={subject.key}><LocalLink href={relationshipHref({
          source: item.key, target: subject.key, kind: 'about', project, revision,
        })} navigate={navigate}>Open subject relationship for {subject.name} in Graph</LocalLink></li>)}</ul>
        {item.source_revision?.github_repository && <p><a href={`https://github.com/${item.source_revision.github_repository}/commit/${item.source_revision.commit}`}>Source commit</a></p>}
        {item.evidence.length > 0 && <ul>{item.evidence.map((reference, index) => <li key={index}>
          {/^https?:\/\//i.test(reference) ? <OriginalEvidence href={reference}>{reference}</OriginalEvidence> : reference}
        </li>)}</ul>}
      </li>
    ))}</ul> : <p>No observations with recorded subject relationships{revision ? ' at this commit' : ''}.</p>}
    {data.truncated && <p>Showing the 50 most recent matching observations.</p>}
  </section>;
}

export default function ProjectEvidenceQueries({ projectKey, query, revision, token, navigate, onUnauthorized, onScope }) {
  const selected = QUERIES.find(([id]) => id === query) ?? QUERIES[0];
  const [id, label, endpoint] = selected;
  const [draft, setDraft] = useState(revision);
  const [error, setError] = useState('');
  const [result, setResult] = useState(null);
  const requestKey = `${id}/${revision}`;
  const current = result?.key === requestKey ? result : null;

  useEffect(() => { setDraft(revision); setError(''); }, [revision]);

  useEffect(() => {
    if (!endpoint || (revision && !isRevision(revision))) return;
    const controller = new AbortController();
    const params = revision ? `?revision=${encodeURIComponent(revision)}` : '';
    reviewRequest(`/projects/${encodeURIComponent(projectKey)}/${endpoint}${params}`, {
      token, signal: controller.signal,
    }).then((data) => {
      if (!controller.signal.aborted) setResult({ key: requestKey, data });
    }).catch((err) => {
      if (controller.signal.aborted) return;
      if (err.status === 401) onUnauthorized();
      else setResult({ key: requestKey, error: err.message });
    });
    return () => controller.abort();
  }, [endpoint, projectKey, revision, requestKey, token, onUnauthorized]);

  function apply(event) {
    event.preventDefault();
    const value = draft.trim().toLowerCase();
    if (value && !isRevision(value)) {
      setError('Enter a full Git commit SHA or clear the revision.');
      return;
    }
    setError('');
    onScope(id, value);
  }

  return <section aria-labelledby="saved-evidence-title">
    <h2 id="saved-evidence-title">Saved Evidence Queries</h2>
    <div className="change-toolbar">
      <label>Saved query <select value={id} onChange={(event) => onScope(event.target.value, revision)}>
        {QUERIES.map(([value, name]) => <option key={value} value={value}>{name}</option>)}
      </select></label>
      <form className="change-toolbar" onSubmit={apply}>
        <label>Commit revision <input value={draft} onChange={(event) => setDraft(event.target.value)} placeholder="Any recorded revision"
          maxLength={64} spellCheck={false} /></label>
        <button className="button outlined" type="submit">Apply revision</button>
      </form>
    </div>
    {error && <p role="alert">{error}</p>}
    {revision && !isRevision(revision) ? <p role="alert">Enter a full Git commit SHA or clear the revision.</p>
      : id === 'runtime' ? <>
        {revision && <p className="muted">The current runtime graph is shown. It does not contain dependency snapshots for individual commits.</p>}
        <ProjectRuntimeImpact projectKey={projectKey} projectRevision={revision} drilldowns token={token}
          navigate={navigate} onUnauthorized={onUnauthorized} />
      </> : current?.error ? <p role="alert">{current.error}</p>
        : !current ? <p role="status">Loading {label.toLowerCase()}…</p>
          : id === 'release' ? <ReleaseGaps data={current.data} project={projectKey} revision={revision} navigate={navigate} />
            : <ObservationSubjects data={current.data} project={projectKey} revision={revision} navigate={navigate} />}
  </section>;
}
