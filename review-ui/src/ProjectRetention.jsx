import { useEffect, useState } from 'react';
import { reviewRequest } from './api.js';

const PAGE_SIZE = 50;
const CATEGORIES = {
  aged: 'Would expire',
  protected: 'Protected',
  unknown_age: 'Unknown age',
};
const REASONS = {
  explicit_hold: 'Explicit retention hold',
  linked_record: 'Linked to another record',
};

export default function ProjectRetention({ projectKey, token, navigate, onUnauthorized }) {
  const [selection, setSelection] = useState({ status: 'aged', offset: 0 });
  const [report, setReport] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const { status, offset } = selection;

  useEffect(() => {
    const controller = new AbortController();
    const query = new URLSearchParams({ status, offset, limit: PAGE_SIZE });
    reviewRequest(`/projects/${encodeURIComponent(projectKey)}/retention-report?${query}`,
      { token, signal: controller.signal })
      .then(setReport)
      .catch((err) => {
        if (controller.signal.aborted) return;
        if (err.status === 401) onUnauthorized();
        else setError(err.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [projectKey, token, onUnauthorized, status, offset]);

  function select(nextStatus, nextOffset) {
    setError('');
    setLoading(true);
    setSelection({ status: nextStatus, offset: nextOffset });
  }

  const counts = (category) => (report?.observations[category] ?? 0) +
    (report?.retrieval_usage[category] ?? 0);
  const total = counts(status);

  return <section aria-label="Retention preview" className="project-section">
    <h2>Retention preview</h2>
    <p>Report only. This preview does not delete any records.</p>
    {report && <p>Preview windows are {report.windows_days.observations} days for observations and{' '}
      {report.windows_days.retrieval_usage} days for retrieval usage receipts.</p>}
    <label>Show records{' '}
      <select value={status} onChange={(event) => select(event.target.value, 0)}>
        {Object.entries(CATEGORIES).map(([value, label]) =>
          <option key={value} value={value}>{label}{report ? ` (${counts(value)})` : ''}</option>)}
      </select>
    </label>
    {loading && <p role="status">Loading retention preview…</p>}
    {error && <p role="alert" className="status error">{error}</p>}
    {!loading && !error && report && <>
      <p>{report.observations[status]} observations · {report.retrieval_usage[status]} retrieval usage receipts</p>
      {report.records.length > 0 ? <div className="change-table-scroll">
        <table className="change-table">
          <thead><tr><th scope="col">Record</th><th scope="col">Type</th>
            <th scope="col">Recorded at</th><th scope="col">Reason</th></tr></thead>
          <tbody>{report.records.map((record) => {
            const observation = record.kind === 'observation';
            const href = `/entities/${encodeURIComponent(record.key)}`;
            return <tr key={`${record.kind}:${record.key}`}>
              <td>{observation ? <a href={href} onClick={(event) => navigate(event, href)}>
                {record.name || record.key}</a> : record.key}</td>
              <td>{observation ? 'Observation' : 'Retrieval usage receipt'}</td>
              <td>{record.timestamp ? new Date(record.timestamp).toLocaleString() : 'Unknown'}</td>
              <td>{record.reasons.length ? record.reasons.map((reason) => REASONS[reason] ?? reason).join(', ')
                : status === 'unknown_age' ? 'Missing or invalid timestamp' : 'Past the preview window'}</td>
            </tr>;
          })}</tbody>
        </table>
      </div> : <p>No records on this page.</p>}
      {(offset > 0 || total > PAGE_SIZE) && <div className="toolbar">
        <button type="button" className="button outlined" disabled={offset === 0}
          onClick={() => select(status, Math.max(0, offset - PAGE_SIZE))}>Previous</button>
        <button type="button" className="button outlined" disabled={offset + PAGE_SIZE >= total}
          onClick={() => select(status, offset + PAGE_SIZE)}>Next</button>
        <span>Page {Math.floor(offset / PAGE_SIZE) + 1}</span>
      </div>}
    </>}
  </section>;
}
