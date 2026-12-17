import { useEffect, useState } from 'react';
import { reviewRequest } from './api.js';
import { scopedEvidenceHref } from './evidenceLinks.js';

const dateTime = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });
const ciStatus = { passed: 'Passed', failed: 'Failed', cancelled: 'Cancelled' };
const deliveryCI = {
  verified: 'Passing CI', failed: 'CI failed', missing: 'CI evidence missing', conflicting: 'Conflicting CI evidence',
};

export function engineeringHref(project, tab = 'engineering', params = {}) {
  return scopedEvidenceHref(`/projects/${encodeURIComponent(project)}`, project, '', { tab, ...params });
}

function InternalLink({ href, navigate, children }) {
  return <a href={href} onClick={(event) => navigate(event, href)}>{children}</a>;
}

function Commit({ value }) {
  return value ? <code title={value}>{value.slice(0, 12)}</code> : 'Unknown';
}

function VerifiedTime({ value }) {
  return <time dateTime={value}>{dateTime.format(new Date(value))}</time>;
}

function CurrentTesting({ repositories, projectKey, navigate }) {
  return <section className="detail engineering-card" aria-labelledby="engineering-testing">
    <h3 id="engineering-testing">Current testing</h3>
    {repositories.length === 0 && <p>No source repositories are linked to this project.</p>}
    {repositories.map((repo) => <div className="engineering-repository" key={repo.key}>
      <h4>{repo.github ? <a href={`https://github.com/${repo.github}`}>{repo.name}</a> : repo.name}</h4>
      <p>Default branch revision <Commit value={repo.head_commit} /></p>
      <p><strong>{!repo.head_commit ? 'Branch revision unavailable'
        : !repo.ci ? 'No exact-commit CI result imported'
          : repo.ci.counts_reported ? ciStatus[repo.ci.status] : `Workflow ${repo.ci.status}`}</strong>
        {repo.ci && <> · <VerifiedTime value={repo.ci.finished_at} /></>}
      </p>
      {repo.ci?.counts_reported && <p>{repo.ci.passed} passed · {repo.ci.failed} failed · {repo.ci.skipped} skipped</p>}
      {repo.ci && !repo.ci.counts_reported && <p>Verified test results are unavailable for this workflow.</p>}
      <div className="engineering-links">
        {/^https?:\/\//i.test(repo.ci?.url ?? '') && <a href={repo.ci.url}>GitHub CI run</a>}
        {repo.head_commit && <InternalLink navigate={navigate} href={engineeringHref(projectKey, 'source-control', {
          review_repository: repo.key, review_commit: repo.head_commit,
        })}>Review current change</InternalLink>}
      </div>
    </div>)}
    <div className="engineering-links">
      <InternalLink navigate={navigate} href={engineeringHref(projectKey, 'testing')}>Test history and failures</InternalLink>
      <InternalLink navigate={navigate} href={engineeringHref(projectKey, 'source-control')}>Change Review history</InternalLink>
    </div>
  </section>;
}

function environmentRows({ environments, repositories, delivery }) {
  const components = new Map(delivery.components.map((item) => [item.key, item]));
  const targets = new Map(repositories.map((repo) => [repo.key, repo.head_commit]));
  const rows = new Map(environments.map((environment) => [environment.name, {
    ...environment, target: targets.get(environment.repository_key),
    components: new Map(environment.components.map((component) => [component.key, { ...component, expected: true }])),
  }]));
  for (const component of components.values()) {
    for (const evidence of component.receipts) {
      const name = evidence.deployment.environment;
      if (!rows.has(name)) rows.set(name, { name, components: new Map() });
      const entries = rows.get(name).components;
      entries.set(component.key, { ...entries.get(component.key), key: component.key, name: component.name, evidence });
    }
  }
  return [...rows.values()];
}

function revisionStatus(environment, evidence) {
  if (!environment.repository_key) return 'Deployment recorded';
  if (environment.repository_key !== evidence.deployment.revision.repository_key) return 'Different source repository';
  if (!environment.target) return 'Target revision unavailable';
  return environment.target === evidence.deployment.revision.commit ? 'Matches target' : 'Different revision';
}

function Environment({ environment, projectKey, navigate }) {
  const details = engineeringHref(projectKey, 'delivery-evidence', { environment: environment.name });
  return <div className="engineering-environment">
    <h4>{environment.name}</h4>
    <p>{environment.repository_key
      ? <>Target · Default branch <Commit value={environment.target} /></>
      : 'Recorded environment · No target configured'}</p>
    <div className="change-table-scroll">
      <table className="change-table" aria-label={`Components in ${environment.name}`}>
        <thead><tr><th scope="col">Component</th><th scope="col">Verified revision</th>
          <th scope="col">Status</th><th scope="col">Last verified</th></tr></thead>
        <tbody>{[...environment.components.values()].map(({ key, name, expected, evidence }) => (
          <tr key={key}>
            <th scope="row">{name}
              {environment.repository_key && !expected && <small className="muted"> · Outside declared target</small>}
              {evidence && <div><InternalLink navigate={navigate}
                href={engineeringHref(projectKey, 'runtime-impact', { runtime_component: key })}>Runtime impact</InternalLink></div>}
            </th>
            {evidence ? <>
              <td><InternalLink navigate={navigate} href={`/entities/${encodeURIComponent(evidence.deployment.key)}`}>
                <Commit value={evidence.deployment.revision.commit} />
              </InternalLink></td>
              <td><strong>{revisionStatus(environment, evidence)}</strong><div>{evidence.ci_status === 'verified' && evidence.ci_run?.revision_basis === 'workflow_head'
                ? 'Passing workflow · Test results unavailable' : deliveryCI[evidence.ci_status]}</div></td>
              <td><VerifiedTime value={evidence.deployment.verified_at} /></td>
            </> : <td colSpan={3}>No verified deployment receipt</td>}
          </tr>
        ))}</tbody>
      </table>
    </div>
    <InternalLink navigate={navigate} href={details}>Deployment evidence for {environment.name}</InternalLink>
  </div>;
}

export default function ProjectEngineering({ projectKey, token, navigate, onUnauthorized }) {
  const [state, setState] = useState(null);
  useEffect(() => {
    const controller = new AbortController();
    reviewRequest(`/projects/${encodeURIComponent(projectKey)}/engineering`, { token, signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) setState({ data }); })
      .catch((error) => {
        if (controller.signal.aborted) return;
        if (error.status === 401) onUnauthorized();
        else setState({ error: error.message });
      });
    return () => controller.abort();
  }, [projectKey, token, onUnauthorized]);

  const data = state?.data;
  return <section className="engineering-landing" aria-labelledby="engineering-heading">
    <h2 id="engineering-heading">Engineering</h2>
    {!state && <p role="status">Loading current engineering evidence…</p>}
    {state?.error && <p role="alert" className="status error">{state.error}</p>}
    {data && <>
      <CurrentTesting repositories={data.repositories} projectKey={projectKey} navigate={navigate} />
      <section className="detail engineering-card" aria-labelledby="engineering-environments">
        <h3 id="engineering-environments">Deployment environments</h3>
        <p className="muted">Deployment state as of each receipt’s verification time.</p>
        {!data.environments.length && <p>No deployment targets are configured for this project.</p>}
        {environmentRows(data).map((environment) => (
          <Environment key={environment.name} environment={environment} projectKey={projectKey} navigate={navigate} />
        ))}
        {data.delivery.unassigned_count > 0 && <p>{data.delivery.unassigned_count} deployment records without verified components.</p>}
        <div className="engineering-links">
          <InternalLink navigate={navigate} href={engineeringHref(projectKey, 'delivery-evidence')}>All deployment evidence and package exposure</InternalLink>
          <InternalLink navigate={navigate} href={engineeringHref(projectKey, 'saved-evidence-queries', {
            evidence_query: 'release',
          })}>Show release evidence gaps</InternalLink>
        </div>
      </section>
      <details className="detail">
        <summary>Architecture and project history</summary>
        <div className="engineering-links">
          <InternalLink navigate={navigate} href={engineeringHref(projectKey, 'code')}>Indexed code and dependencies</InternalLink>
          <InternalLink navigate={navigate} href={engineeringHref(projectKey, 'runtime-impact')}>Runtime impact by component</InternalLink>
          <InternalLink navigate={navigate} href={engineeringHref(projectKey, 'timeline')}>Project timeline</InternalLink>
        </div>
      </details>
    </>}
  </section>;
}
