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

export function GitHubCommitGraph({ commits, pullConnections, layout, branch, activeChange, selectChange }) {
  const [preview, setPreview] = useState(null);
  const lanes = commitLanes(commits);
  const points = new Map(commits.map((commit) => [commit.sha, {
    commit, lane: lanes.get(commit.sha), x: layout.position(Date.parse(commit.timestamp)),
  }]));
  const height = Math.max(42, 14 + (Math.max(0, ...lanes.values()) + 1) * 31);
  const y = (point) => 21 + point.lane * 31;
  const selected = points.get(preview?.sha)?.commit;
  const pullNumber = (commit) => commit.pull_number ?? commit.pull_numbers?.[0];
  const changeKey = (commit) => pullNumber(commit) ? `pull:${pullNumber(commit)}` : `commit:${commit.sha}`;
  const links = (pullConnections ?? []).filter(({ head, result }) =>
    points.has(head) && points.has(result) && !points.get(result).commit.parents.includes(head));
  const path = (from, to) => {
    const bend = (from.x + to.x) / 2;
    return `M ${from.x} ${y(from)} C ${bend} ${y(from)}, ${bend} ${y(to)}, ${to.x} ${y(to)}`;
  };
  return <div className="timeline-commit-graph" style={{ height }} aria-label={`Git commit graph for ${branch}`}>
    <svg width={layout.width} height={height} aria-hidden="true">
      {[...points.values()].flatMap((child) => child.commit.parents.flatMap((sha) => {
        const parent = points.get(sha);
        if (!parent) return [];
        return <path key={child.commit.sha + sha} d={path(parent, child)}
          stroke={COLORS[Math.max(parent.lane, child.lane) % COLORS.length]} />;
      }))}
      {links.map(({ number, head, result }) => <path key={number} className="timeline-pr-result-edge"
        d={path(points.get(head), points.get(result))} stroke={COLORS[points.get(head).lane % COLORS.length]} />)}
    </svg>
    {[...points.values()].map(({ commit, ...point }) => {
      const Icon = commit.parents.length > 1 ? GitMerge : GitCommitHorizontal;
      const title = `${commit.sha.slice(0, 7)} ${commit.title}${pullNumber(commit) ? ` · PR #${pullNumber(commit)}` : ''}`;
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
        {pullNumber(selected) ? ` · PR #${pullNumber(selected)}` : ''}</p>}>
      <p><a href={selected.url} target="_blank" rel="noreferrer">Open commit on GitHub</a></p>
      <p>{new Date(selected.timestamp).toLocaleString()}</p>
      {!!selected.branches?.length && <p>Branch tips · {selected.branches.join(', ')}</p>}
      {!!selected.pull_numbers?.length && <p>Appears in {selected.pull_numbers.map((number) => `#${number}`).join(', ')}</p>}
      {selected.pull_number && <p>Result of PR #{selected.pull_number}</p>}
      <h3>Parent commits</h3>
      {selected.parents.length ? <ul>{selected.parents.map((sha) => <li key={sha}>
        <code>{sha.slice(0, 12)}</code>{points.get(sha) && ` · ${points.get(sha).commit.title}`}
      </li>)}</ul> : <p>Root commit</p>}
    </TimelineItemPreview>}
  </div>;
}
