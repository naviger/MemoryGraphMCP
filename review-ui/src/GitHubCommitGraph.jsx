import { GitCommitHorizontal, GitMerge } from 'lucide-react';
import { useState } from 'react';
import { TimelineItemPreview } from './TimelineItemPreview.jsx';

const COLORS = ['#087071', '#6f449d', '#255da5', '#9a4d22'];

export function commitLanes(commits) {
  const bySha = new Map(commits.map((commit) => [commit.sha, commit]));
  const lanes = new Map();
  let next = 0;
  for (const commit of commits) {
    if (lanes.has(commit.sha)) continue;
    const lane = next++;
    let branch = commit;
    while (branch && !lanes.has(branch.sha)) {
      lanes.set(branch.sha, lane);
      branch = bySha.get(branch.parents[0]);
    }
  }
  return lanes;
}

export function GitHubCommitGraph({ commits, layout, branch, activeChange, selectChange }) {
  const [preview, setPreview] = useState(null);
  const lanes = commitLanes(commits);
  const points = new Map(commits.map((commit) => [commit.sha, {
    commit, lane: lanes.get(commit.sha), x: layout.position(Date.parse(commit.timestamp)),
  }]));
  const height = Math.max(42, 14 + (Math.max(0, ...lanes.values()) + 1) * 31);
  const y = (point) => 21 + point.lane * 31;
  const selected = points.get(preview?.sha)?.commit;
  const changeKey = (commit) => commit.pull_number ? `pull:${commit.pull_number}` : `commit:${commit.sha}`;
  return <div className="timeline-commit-graph" style={{ height }} aria-label={`Git commit graph for ${branch}`}>
    <svg width={layout.width} height={height} aria-hidden="true">
      {[...points.values()].flatMap((child) => child.commit.parents.flatMap((sha) => {
        const parent = points.get(sha);
        if (!parent) return [];
        const bend = (parent.x + child.x) / 2;
        return <path key={child.commit.sha + sha}
          d={`M ${parent.x} ${y(parent)} C ${bend} ${y(parent)}, ${bend} ${y(child)}, ${child.x} ${y(child)}`}
          stroke={COLORS[Math.max(parent.lane, child.lane) % COLORS.length]} />;
      }))}
    </svg>
    {[...points.values()].map(({ commit, ...point }) => {
      const Icon = commit.parents.length > 1 ? GitMerge : GitCommitHorizontal;
      const title = `${commit.sha.slice(0, 7)} ${commit.title}`;
      return <button type="button" className="timeline-point" key={commit.sha}
        style={{ left: point.x, top: y(point) - 12, '--timeline-color': COLORS[point.lane % COLORS.length] }}
        aria-label={title} title={title} data-related={activeChange === changeKey(commit) || undefined}
        onClick={(event) => {
          setPreview({ sha: commit.sha, trigger: event.currentTarget });
          selectChange(changeKey(commit));
        }}><Icon size={15} aria-hidden="true" /></button>;
    })}
    {selected && <TimelineItemPreview title={selected.title} trigger={preview.trigger} onClose={() => setPreview(null)}
      summary={<p>{selected.sha.slice(0, 7)} · {selected.parents.length > 1 ? 'Merge commit' : 'Commit'}
        {selected.pull_number ? ` · PR #${selected.pull_number}` : ''}</p>}>
      <p><a href={selected.url} target="_blank" rel="noreferrer">Open commit on GitHub</a></p>
      <p>{new Date(selected.timestamp).toLocaleString()}</p>
      <h3>Parent commits</h3>
      {selected.parents.length ? <ul>{selected.parents.map((sha) => <li key={sha}>
        <code>{sha.slice(0, 12)}</code>{points.get(sha) && ` · ${points.get(sha).commit.title}`}
      </li>)}</ul> : <p>Root commit</p>}
    </TimelineItemPreview>}
  </div>;
}
