const testStatuses = {
  passed: 'Passed on this commit',
  failed: 'Failed on this commit',
  skipped: 'Skipped on this commit',
  ambiguous: 'Multiple tests matched',
  reported_failure: 'CI reported a failure on this commit',
  not_reported: 'No named result reported',
  no_exact_run: 'No verified CI run for this commit',
};
const decisionStatuses = { active: 'Active', expired: 'Expired', upcoming: 'Upcoming' };

export default function ChangeSecurityEvidence({ evidence }) {
  if (!evidence) return null;
  return <section aria-label="Security guidance">
    <h4>Security guidance</h4>
    {evidence.source_url && <a href={evidence.source_url} target="_blank" rel="noreferrer">
      View policy at the reviewed commit
    </a>}
    {evidence.policy_changed && <p>Security policy is part of this change. Compare it with the trusted base revision.</p>}
    {evidence.status === 'unavailable' && <p>No security policy could be read for this commit.</p>}
    {evidence.status === 'invalid' && <p>The security policy could not be validated.</p>}
    {evidence.status === 'available' && <>
      {!evidence.files_complete && <p>Some changed files may be missing. Guidance applies to the available paths.</p>}
      {evidence.rules.length === 0 && evidence.decisions.length === 0 && <p>No guidance matched the available paths.</p>}
      {evidence.rules.map((rule) => <details key={rule.id} open>
        <summary>{rule.rule}</summary>
        <p>{rule.rationale}</p>
        <p>Matched files · {rule.matched_paths.join(', ')}</p>
        {rule.test_evidence.length > 0 && <ul>{rule.test_evidence.map((test) => <li key={test.name}>
          {test.url?.match(/^https?:\/\//i) ? <a href={test.url} target="_blank" rel="noreferrer">
            <code>{test.name}</code>
          </a> : <code>{test.name}</code>} · {testStatuses[test.status]}
        </li>)}</ul>}
      </details>)}
      {evidence.decisions.length > 0 && <h5>Security decisions and exceptions</h5>}
      {evidence.decisions.map((decision) => <details key={decision.id} open>
        <summary>{decisionStatuses[decision.status]} · {decision.decision}</summary>
        <p>{decision.rationale}</p>
        <p>Owner · {decision.owner} · Effective {decision.effective_on}
          {decision.expires_on && ` · Expires ${decision.expires_on}`}</p>
        {decision.package && <p>Package · <code>{decision.package}</code></p>}
        <p>Matched files · {decision.matched_paths.join(', ')}</p>
        <a href={decision.approval_url} target="_blank" rel="noreferrer">Decision approval</a>
      </details>)}
    </>}
  </section>;
}
