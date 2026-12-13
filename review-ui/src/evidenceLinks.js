export function scopedEvidenceHref(path, project, revision, params = {}) {
  const query = new URLSearchParams({ ...params, project });
  if (revision) query.set('revision', revision);
  return `${path}?${query}`;
}

export function relationshipHref({ source, target, kind, provenance, project, revision }) {
  const params = { relationship: kind, target };
  if (provenance) params.provenance = provenance;
  return scopedEvidenceHref(`/graph/${encodeURIComponent(source)}`, project, revision, params);
}

export function isRevision(value) {
  return /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(value);
}
