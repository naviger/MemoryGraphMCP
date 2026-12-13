import { useEffect, useState } from 'react';
import { reviewRequest } from './api.js';
import { PreviewLink } from './RecordInspector.jsx';
import { DetailLink } from './Details.jsx';

const dates = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });

function DateText({ value, fallback = 'Unrecorded' }) {
  return value ? <time dateTime={value}>{dates.format(new Date(value))}</time> : fallback;
}

function DependencyEvidence({ edges, names }) {
  return <ul>{edges.map((edge) => (
    <li key={`${edge.source_key}/${edge.target_key}/${edge.source}`}>
      {names.get(edge.source_key)} → {names.get(edge.target_key)}
      <span className="muted"> · {edge.source} · Confidence {edge.confidence} · Updated </span>
      <DateText value={edge.updated_at} />
    </li>
  ))}</ul>;
}

export default function ProjectRuntimeImpact({ projectKey, token, navigate, onUnauthorized }) {
  const [selection, setSelection] = useState(() => new URLSearchParams(window.location.search).get('runtime_component') ?? '');
  const [result, setResult] = useState(null);

  function choose(key) {
    const url = new URL(window.location.href);
    if (key) url.searchParams.set('runtime_component', key);
    else url.searchParams.delete('runtime_component');
    window.history.replaceState(window.history.state, '', url);
    setSelection(key);
  }

  useEffect(() => {
    const controller = new AbortController();
    const path = `/projects/${encodeURIComponent(projectKey)}/runtime-impact`;
    const params = selection ? `?component_key=${encodeURIComponent(selection)}` : '';
    reviewRequest(path + params, { token, signal: controller.signal }).then((data) => {
      if (!controller.signal.aborted) setResult({ data, selection });
    }).catch((error) => {
      if (controller.signal.aborted) return;
      if (error.status === 401) onUnauthorized();
      else setResult({ error: error.message, selection });
    });
    return () => controller.abort();
  }, [projectKey, selection, token, onUnauthorized]);

  const current = result?.selection === selection ? result : null;
  const data = current?.data;
  const components = data?.components ?? result?.data?.components ?? [];
  const names = new Map(components.map((component) => [component.key, component.name]));
  const displayed = selection || data?.selected || components[0]?.key;

  return <section aria-labelledby="runtime-impact-heading">
    <h2 id="runtime-impact-heading">Runtime Impact</h2>
    {components.length > 0 && <div className="change-toolbar">
      <label>Runtime component
        <select value={displayed} onChange={(event) => choose(event.target.value)}>
          {components.map((component) => <option key={component.key} value={component.key}>{component.name}</option>)}
        </select>
      </label>
      {data?.selected && <DetailLink destination="graph" navigate={navigate} entityKey={data.selected}>Open component in Graph</DetailLink>}
    </div>}
    {!current && <p role="status">Loading runtime impact…</p>}
    {current?.error && <>
      <p role="alert" className="status error">{current.error}</p>
      {selection && <button type="button" className="button outlined" onClick={() => choose('')}>Choose the default component</button>}
    </>}
    {data && !data.selected && <p>No runtime components recorded for this project.</p>}
    {data?.selected && <>
      <section className="detail" aria-labelledby="runtime-potential-heading">
        <h3 id="runtime-potential-heading">Potential outage impact</h3>
        <p>These paths follow recorded dependencies within this project. Actual impact depends on fallbacks and runtime behavior.</p>
        {data.dependent_paths.length ? <div className="change-table-scroll">
          <table className="change-table">
            <thead><tr><th scope="col">Dependent component</th><th scope="col">Dependency path</th><th scope="col">Evidence</th></tr></thead>
            <tbody>{data.dependent_paths.map((path) => (
              <tr key={path[0].source_key}>
                <th scope="row"><button type="button" className="button outlined" onClick={() => choose(path[0].source_key)}>
                  {names.get(path[0].source_key)}
                </button></th>
                <td>{path.length === 1 ? 'Direct' : `Downstream · ${path.length} links`}
                  <div>{[names.get(path[0].source_key), ...path.map((edge) => names.get(edge.target_key))].join(' → ')}</div>
                </td>
                <td><details><summary>Dependency evidence</summary><DependencyEvidence edges={path} names={names} /></details></td>
              </tr>
            ))}</tbody>
          </table>
        </div> : <p>No dependent components are recorded.</p>}
        <h4>What {names.get(data.selected)} depends on</h4>
        {data.dependencies.length ? <DependencyEvidence edges={data.dependencies} names={names} />
          : <p>No direct dependencies are recorded.</p>}
      </section>
      <section className="detail" aria-labelledby="runtime-observed-heading">
        <h3 id="runtime-observed-heading">Recorded outages and drills</h3>
        {data.outages.length ? <ul>{data.outages.map((item) => (
          <li key={item.key}>
            <p><strong>{item.runtime_outage.classification === 'drill' ? 'Controlled drill' : 'Observed incident'}</strong>
              {' · '}{item.runtime_outage.environment} · Recorded <DateText value={item.timestamp} /></p>
            <p>{item.summary}</p>
            {(item.runtime_outage.started_at || item.runtime_outage.recovered_at) && <p>
              Started <DateText value={item.runtime_outage.started_at} /> · Recovery <DateText value={item.runtime_outage.recovered_at} />
            </p>}
            <p>Source: {item.source} · <PreviewLink destination="entities" navigate={navigate} entityKey={item.key}>Open observation</PreviewLink></p>
            <ul>{item.evidence.map((reference, i) => <li key={i}>
              {/^(https?:\/\/)/i.test(reference) ? <a href={reference} target="_blank" rel="noreferrer">{reference}</a> : reference}
            </li>)}</ul>
          </li>
        ))}</ul> : <p>No outage or drill evidence is recorded for this component. Check current health separately.</p>}
        {data.outages_truncated && <p>Showing the 25 most recent records.</p>}
      </section>
    </>}
  </section>;
}
