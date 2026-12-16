import { useEffect, useState } from 'react';
import { reviewRequest } from './api.js';
import { PreviewLink } from './RecordInspector.jsx';

const dates = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });

const statusLabels = {
  present: 'Listed in SBOM',
  not_listed: 'No matching package listed',
  incomplete: 'Unknown · SBOM has unidentified components',
  missing_inventory: 'Unknown · SBOM not recorded',
  missing_receipt: 'Unknown · Image receipt not recorded',
};

export default function PackageExposure({ projectKey, projects, token, navigate, onUnauthorized }) {
  const [value, setValue] = useState('');
  const [scope, setScope] = useState('project');
  const [search, setSearch] = useState(null);
  const [result, setResult] = useState(null);

  useEffect(() => {
    if (!search) return undefined;
    const controller = new AbortController();
    const query = new URLSearchParams({ package: search.package });
    const keys = search.scope === 'all' && projects?.length ? projects.map((item) => item.key) : [projectKey];
    Promise.all(keys.map((key) => reviewRequest(
      `/projects/${encodeURIComponent(key)}/package-exposure?${query}`, { token, signal: controller.signal },
    ))).then((data) => {
      if (!controller.signal.aborted) setResult({ data: data.flat() });
    }).catch((error) => {
      if (controller.signal.aborted) return;
      if (error.status === 401) onUnauthorized();
      else setResult({ error: error.message });
    });
    return () => controller.abort();
  }, [projectKey, projects, token, onUnauthorized, search]);

  const names = new Map((projects ?? []).map((item) => [item.key, item.name]));
  const showProject = search?.scope === 'all';
  return <section aria-label="Deployed package exposure">
    <h3>Deployed package exposure</h3>
    <p>Search the software bills of materials (SBOMs) attached to the latest recorded deployment in each environment.</p>
    <form className="toolbar" onSubmit={(event) => {
      event.preventDefault();
      setResult(null);
      setSearch({ package: value.trim(), scope });
    }}>
      <label>Package URL <input type="search" required maxLength={500} value={value}
        placeholder="pkg:pypi/fastapi" onChange={(event) => setValue(event.target.value)} /></label>
      {projects?.length > 1 && <label>Projects <select value={scope} onChange={(event) => setScope(event.target.value)}>
        <option value="project">This project</option>
        <option value="all">All accessible projects</option>
      </select></label>}
      <button type="submit" className="button outlined">Find deployed packages</button>
    </form>
    {search && !result && <p role="status">Searching deployments…</p>}
    {result?.error && <p role="alert" className="status error">{result.error}</p>}
    {result?.data?.length === 0 && <p>No component deployment receipts are available for the search scope.</p>}
    {result?.data?.length > 0 && <div className="change-table-scroll">
      <table className="change-table">
        <caption>Exposure for <code>{search.package}</code></caption>
        <thead><tr>{showProject && <th scope="col">Project</th>}<th scope="col">Component</th><th scope="col">Environment</th>
          <th scope="col">Recorded deployment</th><th scope="col">Package evidence</th></tr></thead>
        <tbody>{result.data.map((item) => <tr key={`${item.project_key}/${item.component_key}/${item.environment ?? ''}`}>
          {showProject && <td>{names.get(item.project_key) ?? item.project_key}</td>}
          <th scope="row">{item.component}</th><td>{item.environment ?? 'Unrecorded'}</td>
          <td>{item.deployment_key && <PreviewLink destination="entities" entityKey={item.deployment_key}
            navigate={navigate}><code title={item.revision}>{item.revision.slice(0, 12)}</code></PreviewLink>}
            {item.observed_at && <div><time dateTime={item.observed_at}>{dates.format(new Date(item.observed_at))}</time></div>}</td>
          <td>{statusLabels[item.status]}
            {item.matches.length > 0 && <ul>{item.matches.map((match) => <li key={match}><code>{match}</code></li>)}</ul>}
            {item.sbom_url && <div><a href={item.sbom_url} target="_blank" rel="noreferrer">SBOM source</a></div>}
            {item.image_id && <details><summary>Image evidence</summary>
              <div>Image ID · <code>{item.image_id}</code></div>
              {item.sbom_sha256 && <div>SBOM hash · <code>{item.sbom_sha256}</code></div>}
            </details>}
          </td>
        </tr>)}</tbody>
      </table>
    </div>}
    {result?.data?.some((item) => item.status === 'not_listed') &&
      <p className="muted">“No matching package listed” describes the imported SBOM catalog.</p>}
  </section>;
}
