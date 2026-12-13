import { useEffect, useRef, useState } from 'react';
import { reviewRequest } from './api.js';
import { scopedEvidenceHref } from './evidenceLinks.js';
import { PreviewLink } from './RecordInspector.jsx';

const dates = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });
const results = { passed: 'Passed', failed: 'Failed', cancelled: 'Cancelled' };

function Entities({ label, entities, navigate, revisionScope }) {
  return <section>
    <h4>{label}</h4>
    {entities.length ? <ul>{entities.map((entity) => {
      const href = revisionScope && scopedEvidenceHref(`/entities/${encodeURIComponent(entity.key)}`,
        revisionScope.projectKey, revisionScope.commit, { repository_key: revisionScope.repository });
      return <li key={entity.key}>
        {href ? <a href={href} onClick={(event) => navigate(event, href)}>{entity.name}</a>
          : <PreviewLink destination="entities" entityKey={entity.key} navigate={navigate}>{entity.name}</PreviewLink>}
        <span className="muted"> · {entity.entity_type}{entity.source_path && ` · ${entity.source_path}`}</span>
      </li>;
    })}</ul> : <p className="muted">No links found in the available index.</p>}
  </section>;
}

export default function ChangeReview({ projectKey, selection, token, navigate, onUnauthorized, onClose }) {
  const [state, setState] = useState(null);
  const panel = useRef(null);
  useEffect(() => panel.current?.focus(), []);
  const { repository, commit } = selection;
  useEffect(() => {
    const controller = new AbortController();
    const query = new URLSearchParams({ repository_key: repository, commit });
    reviewRequest(`/projects/${encodeURIComponent(projectKey)}/change-review?${query}`, {
      token, signal: controller.signal,
    }).then((data) => {
      if (!controller.signal.aborted) setState({ data });
    }).catch((error) => {
      if (controller.signal.aborted) return;
      if (error.status === 401) onUnauthorized();
      else setState({ error: error.message });
    });
    return () => controller.abort();
  }, [projectKey, repository, commit, token, onUnauthorized]);

  const data = state?.data;
  const ci = data?.exact_ci;
  const impact = data?.impact;
  const savedQueries = scopedEvidenceHref(`/projects/${encodeURIComponent(projectKey)}`, projectKey, commit, {
    tab: 'saved-evidence-queries',
  });
  return <section ref={panel} tabIndex={-1} className="detail change-review" aria-label="Change Review">
    <header className="change-toolbar">
      <h3>Change Review <code title={commit}>{commit.slice(0, 12)}</code></h3>
      <button type="button" className="button outlined" onClick={onClose}>Close change review</button>
    </header>
    {!state && <p role="status">Loading change evidence…</p>}
    {state?.error && <p role="alert" className="status error">{state.error}</p>}
    {data && <>
      <p>{data.repository.name} · Reviewed commit <code>{data.commit}</code></p>
      <p><a href={savedQueries} onClick={(event) => navigate(event, savedQueries)}>Open saved evidence queries for this commit</a></p>
      <section>
        <h4>Tests actually run for this exact commit</h4>
        {ci ? <>
          <p><strong>{results[ci.status]}</strong> · {/^https?:\/\//i.test(ci.url ?? '')
            ? <a href={ci.url} target="_blank" rel="noreferrer">CI run {ci.run_id}</a>
            : `CI run ${ci.run_id}`} · <time dateTime={ci.finished_at}>{dates.format(new Date(ci.finished_at))}</time></p>
          {ci.counts_reported
            ? <p>{ci.passed} passed · {ci.failed} failed · {ci.skipped} skipped</p>
            : <p className="muted">CI reported a workflow result. Individual tests and counts were not reported.</p>}
        </> : <p>No imported CI run verified for this exact commit.</p>}
      </section>
      <section>
        <h4>Changed files</h4>
        {data.file_source === 'unavailable' ? <p>Changed files are unavailable for this commit.</p>
          : <>
            <p className="muted">{data.file_source === 'capture' ? 'From captured commit evidence' : 'From GitHub commit history'}
              {data.files_truncated && ' · Partial file list'}</p>
            <ul className="change-review-files">{data.files.map((file) => <li key={file.path}>
              <code>{file.previous_path && `${file.previous_path} → `}{file.path}</code>
              {file.status && <> · {file.status}</>}
              {file.additions != null && <> · +{file.additions} / −{file.deletions}</>}
            </li>)}</ul>
          </>}
      </section>
      <section>
        <h4>Change impact from the source index</h4>
        <p>{impact.indexed_at ? `Source index refreshed ${dates.format(new Date(impact.indexed_at))}.`
          : 'Source index refresh time is unavailable.'}
          {impact.indexed_commits.length > 0 && <> Matched source revisions: {impact.indexed_commits.map(
            (revision, i) => <span key={revision}>{i > 0 && ', '}<code title={revision}>{revision.slice(0, 12)}</code></span>
          )}.</>}</p>
        {(impact.indexed_commits.length !== 1 || impact.indexed_commits[0] !== data.commit) &&
          <p className="muted">The available index does not establish impact at the exact reviewed revision.</p>}
        {data.files.length > 0 && <p>{impact.matched_paths.length} file paths matched the index.
          {impact.truncated && ' Impact results are limited to 30 per section.'}</p>}
        <Entities label="Potential callers and dependents" entities={impact.callers} navigate={navigate} />
        <Entities label="Potentially affected runtime components" entities={impact.components} navigate={navigate} />
        <Entities label="Linked ADRs and constraints" entities={impact.rules} navigate={navigate}
          revisionScope={{ projectKey, repository, commit }} />
        <Entities label="Linked test coverage" entities={impact.coverage} navigate={navigate} />
      </section>
    </>}
  </section>;
}
