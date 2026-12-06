import test from 'node:test';
import assert from 'node:assert/strict';
import { timelineEvidence } from '../src/timelineEvidence.js';

test('timeline connections follow recorded links and repository-specific revisions', () => {
  const revision = { repository_key: 'repo-one', commit: 'a'.repeat(40) };
  const detail = {
    links: [
      { key: 'code', relationships: ['implemented_by'], code_location: { revision } },
      { key: 'unrelated-revision', relationships: ['related_to'],
        code_location: { revision: { ...revision, repository_key: 'repo-two' } } },
    ],
    task_completion: {
      outcome_key: 'outcome',
      commits: [{ repository_key: 'repo-three', sha: revision.commit, capture_key: 'commit' }],
      ci_runs: [{ run_id: '123:1' }],
      checks: [{ command: 'pytest', result: 'passed' }],
    },
  };
  const evidence = timelineEvidence(detail);
  assert.deepEqual([...evidence.links.keys()], ['code', 'unrelated-revision', 'outcome', 'commit']);
  assert.deepEqual([...evidence.revisions], [
    `repo-one:${revision.commit}`, `repo-three:${revision.commit}`,
  ]);
  assert.deepEqual([...evidence.runs], ['123:1']);
  assert.equal(evidence.checks[0].command, 'pytest');
});
