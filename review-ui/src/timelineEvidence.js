import { reviewRequest } from './api.js';

export function timelineEvidence(detail) {
  const completion = detail.task_completion;
  const links = new Map((detail.links ?? []).map((link) => [link.key, link]));
  if (completion?.outcome_key) links.set(completion.outcome_key, {
    key: completion.outcome_key, destination: 'entities', name: 'Task completion outcome',
    relationships: ['produced'],
  });
  const revisions = new Set();
  for (const link of links.values()) {
    const locations = [...(link.cited_code ?? [])];
    if (link.code_location && link.relationships.some((kind) =>
      ['implemented_by', 'implements', 'validated_by', 'validates'].includes(kind))) locations.push(link.code_location);
    for (const location of locations) {
      revisions.add(`${location.revision.repository_key}:${location.revision.commit}`);
    }
  }
  for (const commit of completion?.commits ?? []) {
    revisions.add(`${commit.repository_key}:${commit.sha}`);
    if (commit.capture_key) links.set(commit.capture_key, {
      key: commit.capture_key, destination: 'entities', name: `Commit ${commit.sha.slice(0, 12)}`,
      relationships: ['implementation commit'],
    });
  }
  return {
    links, revisions, runs: new Set((completion?.ci_runs ?? []).map((run) => run.run_id)),
    checks: completion?.checks ?? [],
  };
}

export async function fetchRelatedTimeline({ base, anchor, dates, token, signal }) {
  const options = { token, signal };
  const detail = await reviewRequest(`/${anchor.destination}/${encodeURIComponent(anchor.key)}?direct_links=true`, options);
  const evidence = timelineEvidence(detail);
  const lookups = [
    ...Array.from(evidence.links.keys(), (key) => ['related_keys', key]),
    ...Array.from(evidence.runs, (id) => ['related_runs', id]),
    ...Array.from(evidence.revisions, (revision) => ['related_revisions', revision]),
  ];
  const entries = new Map();
  // Keep bounded URLs while retrieving all pages matching the evidence.
  for (let i = 0; i < lookups.length; i += 20) {
    const params = new URLSearchParams(dates);
    lookups.slice(i, i + 20).forEach(([name, value]) => params.append(name, value));
    params.set('limit', '100');
    let offset = 0;
    while (offset !== null) {
      params.set('offset', offset);
      const page = await reviewRequest(`${base}?${params}`, options);
      for (const entry of page.entries) {
        entries.set(entry.id, { ...entry, revision_match: entries.get(entry.id)?.revision_match || entry.revision_match });
      }
      offset = page.next_offset;
    }
  }
  return { ...evidence, entries: [...entries.values()] };
}
