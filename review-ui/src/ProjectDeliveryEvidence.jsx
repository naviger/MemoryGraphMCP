import { useEffect, useState } from 'react';
import { reviewRequest } from './api.js';
import { PreviewLink } from './RecordInspector.jsx';

const status = {
  verified: 'Validated by passing CI',
  failed: 'Exact-commit CI failed',
  missing: 'Passing exact-commit CI evidence missing',
  conflicting: 'Conflicting CI evidence',
};
const dates = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });

function EvidenceSource({ url, children }) {
  if (!/^https?:\/\//i.test(url ?? '')) return null;
  return <a href={url} target="_blank" rel="noreferrer">{children}</a>;
}

function EvidenceCells({ item, navigate }) {
  if (!item) return <><td colSpan={3}>No verified deployment recorded</td></>;
  const { deployment, ci_status: ciStatus, ci_run: run } = item;
  return <>
    <td>
      <PreviewLink destination="entities" entityKey={deployment.key} navigate={navigate}>
        <code title={deployment.revision.commit}>{deployment.revision.commit.slice(0, 12)}</code>
      </PreviewLink>
      <div><EvidenceSource url={deployment.evidence_url}>Deployment evidence</EvidenceSource></div>
    </td>
    <td><time dateTime={deployment.verified_at}>{dates.format(new Date(deployment.verified_at))}</time></td>
    <td>
      <strong>{status[ciStatus]}</strong>
      {run && <div>
        <PreviewLink destination="entities" entityKey={run.key} navigate={navigate}>{run.name}</PreviewLink>
        {run.evidence_url && <> · <EvidenceSource url={run.evidence_url}>CI source</EvidenceSource></>}
      </div>}
    </td>
  </>;
}

function EvidenceTable({ entries, firstColumn, navigate }) {
  return <div className="change-table-scroll">
    <table className="change-table">
      <thead><tr>
        <th scope="col">{firstColumn}</th>
        <th scope="col">Recorded commit</th>
        <th scope="col">Verified at</th>
        <th scope="col">CI evidence</th>
      </tr></thead>
      <tbody>{entries.map(({ key, name, evidence }) => (
        <tr key={key}>
          <th scope="row"><PreviewLink destination="entities" entityKey={key} navigate={navigate}>{name}</PreviewLink></th>
          <EvidenceCells item={evidence} navigate={navigate} />
        </tr>
      ))}</tbody>
    </table>
  </div>;
}

export default function ProjectDeliveryEvidence({ projectKey, token, navigate, onUnauthorized }) {
  const [result, setResult] = useState(null);
  useEffect(() => {
    const controller = new AbortController();
    reviewRequest(`/projects/${encodeURIComponent(projectKey)}/delivery-evidence`, {
      token, signal: controller.signal,
    }).then((data) => {
      if (!controller.signal.aborted) setResult({ data });
    }).catch((error) => {
      if (controller.signal.aborted) return;
      if (error.status === 401) onUnauthorized();
      else setResult({ error: error.message });
    });
    return () => controller.abort();
  }, [projectKey, token, onUnauthorized]);

  if (!result) return <p role="status">Loading delivery evidence…</p>;
  if (result.error) return <p role="alert" className="status error">{result.error}</p>;

  const { components, unassigned, unassigned_count: unassignedCount } = result.data;
  const hasDeployment = unassignedCount > 0 || components.some((component) => component.evidence);
  return <section aria-labelledby="delivery-evidence-heading">
    <h2 id="delivery-evidence-heading">Delivery Evidence</h2>
    <p className="muted">Latest verified deployment recorded for each component.</p>
    {!hasDeployment && <p role="status">This project has no verified deployment record. Its running revision is unknown.</p>}
    {components.length > 0
      ? <EvidenceTable entries={components} firstColumn="Runtime component" navigate={navigate} />
      : <p>No runtime components recorded.</p>}
    {unassigned.length > 0 && <>
      <h3>Deployments without verified components</h3>
      {unassignedCount > unassigned.length && <p>Showing {unassigned.length} of {unassignedCount} recorded deployments.</p>}
      <EvidenceTable firstColumn="Deployment" navigate={navigate} entries={unassigned.map((evidence) => ({
        key: evidence.deployment.key, name: evidence.deployment.name, evidence,
      }))} />
    </>}
  </section>;
}
