import { useEffect, useState } from 'react';
import { reviewRequest } from './api.js';
import PackageExposure from './PackageExposure.jsx';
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

function EvidenceCells({ item, componentKey, navigate, testingUrl }) {
  if (!item) return <td colSpan={4}>No verified deployment recorded</td>;
  const { deployment, ci_status: ciStatus, ci_run: run } = item;
  const receipt = deployment.component_receipts?.find((entry) => entry.component_key === componentKey);
  return <>
    <td>{deployment.environment ?? "Environment unrecorded"}</td>
    <td>
      <PreviewLink destination="entities" entityKey={deployment.key} navigate={navigate}>
        <code title={deployment.revision.commit}>{deployment.revision.commit.slice(0, 12)}</code>
      </PreviewLink>
      {deployment.evidence_url && <div><EvidenceSource url={deployment.evidence_url}>Deployment evidence</EvidenceSource></div>}
      {receipt && <details>
        <summary>Component receipt</summary>
        <p>Image <code title={receipt.image_id}>{receipt.image_id.slice(0, 19)}</code></p>
        <p>Container <code title={receipt.container_id}>{receipt.container_id.slice(0, 12)}</code></p>
        <EvidenceSource url={receipt.health_url}>Health endpoint</EvidenceSource>
      </details>}
    </td>
    <td><time dateTime={deployment.verified_at}>{dates.format(new Date(deployment.verified_at))}</time></td>
    <td>
      <strong>{ciStatus === 'verified' && run?.revision_basis === 'workflow_head'
        ? 'Passing workflow · Test results unavailable' : status[ciStatus]}</strong>
      {ciStatus === "missing" && <div><a href={testingUrl} onClick={(event) => navigate(event, testingUrl)}>Open project Testing</a></div>}
      {run && <div>
        <PreviewLink destination="entities" entityKey={run.key} navigate={navigate}>{run.name}</PreviewLink>
        {run.evidence_url && <> · <EvidenceSource url={run.evidence_url}>CI source</EvidenceSource></>}
      </div>}
    </td>
  </>;
}

function EvidenceTable({ entries, firstColumn, navigate, testingUrl }) {
  return <div className="change-table-scroll">
    <table className="change-table">
      <thead><tr>
        <th scope="col">{firstColumn}</th>
        <th scope="col">Environment</th>
        <th scope="col">Recorded commit</th>
        <th scope="col">Verified at</th>
        <th scope="col">CI evidence</th>
      </tr></thead>
      <tbody>{entries.map(({ key, name, evidence }) => (
        <tr key={`${key}/${evidence?.deployment.environment ?? ""}`}>
          <th scope="row"><PreviewLink destination="entities" entityKey={key} navigate={navigate}>{name}</PreviewLink></th>
          <EvidenceCells item={evidence} componentKey={key} navigate={navigate} testingUrl={testingUrl} />
        </tr>
      ))}</tbody>
    </table>
  </div>;
}

export default function ProjectDeliveryEvidence({ projectKey, projects, token, navigate, onUnauthorized, environment }) {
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
  const rows = components.flatMap((component) => {
    const receipts = environment ? component.receipts.filter((item) => item.deployment.environment === environment)
      : component.receipts;
    return receipts.length ? receipts.map((evidence) => ({ ...component, evidence })) : environment ? [] : [component];
  });
  const testingUrl = `/projects/${encodeURIComponent(projectKey)}?tab=testing`;
  return <section aria-labelledby="delivery-evidence-heading">
    <h2 id="delivery-evidence-heading">Delivery Evidence</h2>
    <p className="muted">Latest verified deployment for each component and recorded environment.</p>
    {environment && <h3>{environment}</h3>}
    <details className="detail">
      <summary>Record or refresh a deployment receipt</summary>
      <p>Deploy revision-labeled images, then run the receipt collector against the running containers
        and their health endpoints. Record each stack under its own environment name.</p>
      <EvidenceSource url="https://github.com/naviger/MemoryGraphMCP/blob/main/README.md#deployment-receipts">
        Open the deployment receipt guide
      </EvidenceSource>
    </details>
    {!hasDeployment && <p role="status">This project has no verified deployment record. Its running revision is unknown.</p>}
    {rows.length > 0
      ? <EvidenceTable entries={rows} firstColumn="Runtime component" navigate={navigate} testingUrl={testingUrl} />
      : <p>{environment ? 'No verified receipts for this environment.' : 'No runtime components recorded.'}</p>}
    {!environment && unassigned.length > 0 && <>
      <h3>Deployments without verified components</h3>
      {unassignedCount > unassigned.length && <p>Showing {unassigned.length} of {unassignedCount} recorded deployments.</p>}
      <EvidenceTable firstColumn="Deployment" navigate={navigate} testingUrl={testingUrl} entries={unassigned.map((evidence) => ({
        key: evidence.deployment.key, name: evidence.deployment.name, evidence,
      }))} />
    </>}
    <PackageExposure key={projectKey} projectKey={projectKey} projects={projects} token={token} navigate={navigate} onUnauthorized={onUnauthorized} />
  </section>;
}
