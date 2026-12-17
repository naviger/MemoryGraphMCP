import { ContextHelp } from './ContextHelp.jsx';
import { Fragment, useEffect, useState } from 'react';
import { MetricChart, MetricSummary, count, shortDay } from './MetricCharts.jsx';
import { reviewRequest } from './api.js';
import { TASK_FILTER_STATES, visibleTaskState } from './taskStates.js';

const number = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });
const money = new Intl.NumberFormat(undefined, { style: 'currency', currency: 'USD', maximumFractionDigits: 6 });
const amount = (value, suffix = '') => value == null ? '—' : `${number.format(value)}${suffix}`;
const emptyScope = (project = '') => ({ project_key: project, repository_key: '', start: '', end: '' });

function ScopeFields({ title, scope, projects, change, token, onUnauthorized, pinned = false }) {
  const [repositories, setRepositories] = useState({});
  const [error, setError] = useState('');
  useEffect(() => {
    setRepositories({});
    setError('');
    if (!scope.project_key) return;
    const remote = new AbortController();
    const query = new URLSearchParams({ project_key: scope.project_key });
    reviewRequest(`/effectiveness/repositories?${query}`, { token, signal: remote.signal })
      .then((result) => { if (!remote.signal.aborted) setRepositories(result); })
      .catch((failure) => {
        if (remote.signal.aborted) return;
        if (failure.status === 401) onUnauthorized();
        else setError(failure.message);
      });
    return () => remote.abort();
  }, [scope.project_key, token, onUnauthorized]);

  const set = (field) => (event) => change({ ...scope, [field]: event.target.value });
  return <fieldset className="effectiveness-scope">
    <legend>{title}</legend>
    {!pinned && <label>Project <select required value={scope.project_key}
      onChange={(event) => change({ ...scope, project_key: event.target.value, repository_key: '' })}>
      <option value="">Choose a project</option>
      {projects.map((project) => <option key={project.key} value={project.key}>{project.name}</option>)}
    </select></label>}
    <label>Repository <select value={scope.repository_key} onChange={set('repository_key')}>
      <option value="">All repositories</option>
      {Object.entries(repositories).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
    </select></label>
    <label>From <input type="date" value={scope.start} max={scope.end || undefined} onChange={set('start')} /></label>
    <label>Through <input type="date" value={scope.end} min={scope.start || undefined} onChange={set('end')} /></label>
    {error && <p role="alert">{error}</p>}
  </fieldset>;
}

function ScopeHeading({ report, label }) {
  return <><strong>{label}</strong><p>{report.project_name}{report.repository_name && ` / ${report.repository_name}`}</p>
    <p className="muted">{report.start ?? 'All history'}{report.end ? ` through ${report.end}` : report.start ? ' onward' : ''}</p></>;
}

function HealthScore({ score }) {
  return <>
    <strong>{amount(score.percent, '%')}</strong>
    {score.percent != null && <meter aria-label="Score" min="0" max="100" value={score.percent} />}
    <span className="muted">{score.numerator} of {score.denominator}</span>
  </>;
}

function EstimateCell({ estimate, format }) {
  return <>
    <strong>{estimate.value == null ? '—' : format(estimate.value)}</strong>
    {estimate.baseline_coverage
      ? <p className="muted">{baselineCoverageText(estimate.baseline_coverage)}</p>
      : estimate.samples > 0 && <p className="muted">
        {estimate.confidence != null && `Reported confidence ${amount(estimate.confidence * 100, '%')} · `}
        {count(estimate.samples)} evidence items</p>}
  </>;
}

const INVENTORY = [
  ['ADRs', 'adrs'], ['Constraints', 'constraints'], ['Goals', 'goals'],
  ['Observations', 'observations'], ['Architecture entities', 'entities'], ['Architecture links', 'links'],
];
const DELIVERY = [
  ['Tasks completed', 'tasks_completed'], ['Tasks abandoned', 'tasks_abandoned'],
  ['Currently completed tasks', 'current_completed_tasks'], ['Currently abandoned tasks', 'current_abandoned_tasks'],
  ['Agent-generated changes', 'agent_changes'], ['Human-generated changes', 'human_changes'],
  ['Unattributed changes', 'unattributed_changes'],
  ['Agent first-pass success', 'first_pass_percent', '%', 'first_pass_samples'],
  ['Agent retry count', 'retries', '', 'retry_samples'],
  ['Agent retry rate', 'retry_percent', '%', 'retry_samples'],
  ['Average task completion', 'average_task_completion_hours', ' h', 'timed_tasks'],
];
const ARCHITECTURE = [
  ['ADRs linked to code', 'adrs_with_code'], ['ADRs linked to tests', 'adrs_with_tests'],
  ['ADR-to-code links', 'adr_code_links'], ['ADR-to-test links', 'adr_test_links'],
  ['ADR conflicts detected', 'adr_conflicts_detected'], ['Unresolved conflicts', 'unresolved_adr_conflicts'],
  ['ADR conflicts resolved', 'adr_conflicts_resolved'], ['Reported constraint violations', 'constraint_violations'],
  ['Active constraint coverage', 'constraint_coverage'], ['Services linked to ADRs', 'services_linked_to_adrs'],
  ['Tests linked to constraints', 'tests_linked_to_constraints'],
];
const CAPTURE = [
  ['Auto-generated observations', 'automatic_observations'], ['Manual observations', 'manual_observations'],
  ['Inferred links', 'inferred_links'], ['Pending link suggestions', 'pending_link_suggestions'],
  ['Explicit links', 'explicit_links'], ['Stale entities', 'stale_entities'], ['Revalidated records', 'revalidated_entities'],
];
const ECONOMICS = [
  ['Retrieved context difference (tokens)', 'token_savings', amount],
  ['Retrieved context reduction', 'context_reduction_percent', (value) => amount(value, '%')],
  ['Estimated cost difference for retrieved context', 'model_cost_avoided', (value) => money.format(value)],
  ...['Engineering', 'Rework', 'Review', 'Onboarding'].map((label) => [
    `${label} hours avoided`, `${label.toLowerCase()}_hours_avoided`, (value) => amount(value, ' h'),
  ]),
];

function percentagePointChange(baseline, assisted) {
  if (baseline?.percent == null || assisted?.percent == null) return 'No comparison';
  const difference = Math.round((assisted.percent - baseline.percent) * 10) / 10;
  if (!difference) return 'No difference';
  return `${difference > 0 ? '+' : '−'}${amount(Math.abs(difference))} percentage points`;
}

function tokenSavingsText(tokens, reduction, baseline) {
  if (tokens.value == null) return 'No comparable token measurements for this scope.';
  if (tokens.value === 0) return `Comparable requests used the same estimated context across ${count(tokens.samples)} measurements.`;
  const more = tokens.value < 0;
  const relative = reduction.value == null ? ''
    : ` (${amount(Math.abs(reduction.value), '%')} ${more ? 'more' : 'fewer'} than ${baseline})`;
  return `Retrieved context was about ${count(Math.abs(tokens.value))} tokens ${more ? 'larger' : 'smaller'}${relative} across ${count(tokens.samples)} comparable requests.`;
}

function baselineCoverageText(coverage) {
  const percent = coverage.percent == null ? '' : ` (${amount(coverage.percent, '%')})`;
  return `Baseline coverage is ${count(coverage.numerator)} of ${count(coverage.denominator)} retrievals${percent}`;
}

function observedReduction(value) {
  if (value === 0) return 'same estimated context';
  return `${amount(Math.abs(value), '%')} ${value < 0 ? 'more' : 'less'} context`;
}

function RetrievalComparison({ title, tokens, reduction, baseline }) {
  const { baseline_coverage: coverage, observed_range: range } = reduction;
  return <>
    <h3>{title}</h3>
    <p>{tokenSavingsText(tokens, reduction, baseline)}</p>
    {coverage && <p>{baselineCoverageText(coverage)}.</p>}
    {range && <p>{range[0] === range[1]
      ? `Measured requests used ${observedReduction(range[0])}.`
      : `Measured requests ranged from ${observedReduction(range[0])} to ${observedReduction(range[1])}.`}</p>}
  </>;
}

function RetrievalEfficiency({ report }) {
  const estimates = report.economics;
  return <section className="detail effectiveness-metrics">
    <h2>Retrieved context reduction</h2>
    <p>Compares the context returned by a lookup with its source baseline. Task effort and model tokens are measured in Matched task comparisons.</p>
    <RetrievalComparison title="Document excerpts" tokens={estimates.token_savings}
      reduction={estimates.context_reduction_percent} baseline="the same full documents" />
    <RetrievalComparison title="Graph-only requests" tokens={estimates.graph_token_savings}
      reduction={estimates.graph_context_reduction_percent} baseline="the same graph paths with shared nodes and links stored once" />
    <p className="muted">Coverage uses all recorded retrievals. Older receipts without a comparable baseline count toward coverage only.</p>
  </section>;
}

function TraceabilityDetails({ report, kind, label }) {
  const items = (report.traceability_items ?? []).filter((item) => item.kind === kind);
  if (!items.length) return null;
  const gaps = items.filter((item) => !item.covered);
  const displayed = gaps.length ? gaps : items;
  return <details className="traceability-details">
    <summary>{gaps.length ? `See ${label} missing evidence` : `See ${label} with evidence`}</summary>
    <ul className="metric-insights">{displayed.map((item) => (
      <li key={item.key}>
        <a href={`/${item.destination === 'records' ? 'records' : 'entities'}/${encodeURIComponent(item.key)}?project=${encodeURIComponent(report.project_key)}`}>{item.name}</a>
        {' · '}{item.covered ? 'Link recorded' : kind === 'ADR' ? 'Missing implementation link' : 'Missing validating test suite'}
      </li>
    ))}</ul>
  </details>;
}

function FindingTask({ taskKey, task, issue, recordLink }) {
  const hasBlockers = task && (task.blockers.length > 0 || task.unavailable_blockers);
  return <div>
    <p>
      <a href={recordLink(taskKey)}>{task?.name ?? 'View task'}</a>
      {issue && <> · <a href={issue.url}>GitHub issue #{issue.number}</a></>}
    </p>
    {task && <>
      <p>{TASK_FILTER_STATES[visibleTaskState(task.status, hasBlockers)]} · {task.owner ?? 'Unassigned'}
        {task.priority && <> · {task.priority}</>}
      </p>
      {hasBlockers ? <>
        <p>Outstanding prerequisites</p>
        <ul>
          {task.blockers.map((item) => <li key={item.key}><a href={recordLink(item.key)}>{item.name}</a>
            {' · '}{TASK_FILTER_STATES[item.status]}
          </li>)}
          {task.unavailable_blockers && <li>Some linked prerequisites are unavailable.</li>}
        </ul>
      </> : <p>No outstanding prerequisites</p>}
    </>}
  </div>;
}

function ProjectFindings({ projectKey, token, onUnauthorized }) {
  const [findings, setFindings] = useState(null);
  const [groups, setGroups] = useState(null);
  const [pending, setPending] = useState(null);
  const [error, setError] = useState('');
  const path = `/projects/${encodeURIComponent(projectKey)}/findings`;

  useEffect(() => {
    const remote = new AbortController();
    reviewRequest(path, { token, signal: remote.signal }).then(setFindings).catch((failure) => {
      if (remote.signal.aborted) return;
      if (failure.status === 401) onUnauthorized();
      else setError(failure.message);
    });
    return () => remote.abort();
  }, [path, token, onUnauthorized]);

  async function createTask(keys, title) {
    setPending(keys[0]);
    setError('');
    try {
      const task = await reviewRequest(title ? `${path}/group-task` : `${path}/${encodeURIComponent(keys[0])}/task`, {
        token, body: title ? { title, finding_keys: keys } : {},
      });
      setFindings((previous) => ({
        ...previous, items: previous.items.map((item) => keys.includes(item.key) ? { ...item, task_key: task.key } : item),
      }));
      setGroups((previous) => previous?.filter((group) => !group.finding_keys.some((key) => keys.includes(key))) ?? null);
      setFindings(await reviewRequest(path, { token }));
    } catch (failure) {
      if (failure.status === 401) onUnauthorized();
      else setError(failure.message);
    } finally {
      setPending(null);
    }
  }

  async function suggestGroups() {
    setPending('suggestions');
    setGroups(null);
    setError('');
    try {
      const result = await reviewRequest(`${path}/suggestions`, { token, body: {} });
      setGroups(result.groups);
    } catch (failure) {
      if (failure.status === 401) onUnauthorized();
      else setError(failure.message);
    } finally {
      setPending(null);
    }
  }

  const recordLink = (key) => `/entities/${encodeURIComponent(key)}?project=${encodeURIComponent(projectKey)}`;
  const byKey = new Map(findings?.items.map((item) => [item.key, item]));
  const unassigned = findings?.items.filter((item) => !item.task_key).length ?? 0;
  return <section className="detail effectiveness-metrics">
    <h2>Project findings</h2>
    {findings?.can_write && unassigned >= 2 && <button type="button" className="button outlined"
      disabled={pending !== null} onClick={suggestGroups}>
      {pending === 'suggestions' ? 'Reviewing findings…' : 'Suggest task groups with AI'}
    </button>}
    {error && <p className="status error" role="alert">{error}</p>}
    {!findings && !error && <p role="status">Loading findings…</p>}
    {findings?.items.length === 0 && <p>No findings recorded for this project.</p>}
    {groups?.length === 0 && <p role="status">No groups suggested. Review the findings individually.</p>}
    {groups?.length > 0 && <section aria-label="Suggested task groups">
      <h3>Suggested task groups</h3>
      <ul className="metric-insights">{groups.map((group) => <li key={group.finding_keys[0]}>
        <strong>{group.title}</strong>
        <p>{group.rationale}</p>
        <ul>{group.finding_keys.map((key) => <li key={key}>
          <a href={recordLink(key)}>{byKey.get(key)?.name ?? key}</a>
        </li>)}</ul>
        <button type="button" className="button outlined" disabled={pending !== null}
          onClick={() => createTask(group.finding_keys, group.title)}>Create grouped task</button>
      </li>)}</ul>
    </section>}
    {findings && [['adr', 'ADR conformance findings'], ['project', 'Other project findings']].map(([category, label]) => {
      const items = findings.items.filter((item) => item.category === category);
      return items.length > 0 && <section key={category}>
      <h3>{label}</h3>
      <ul className="metric-insights">{items.map((finding) => <li key={finding.key}>
        <h3><a href={recordLink(finding.key)}>{finding.name}</a></h3>
        <p>{finding.summary}</p>
        <p>{finding.adr_key && <a href={recordLink(finding.adr_key)}>ADR · {finding.adr_name}</a>}
          {finding.evidence.filter((value) => /^https?:\/\/\S+$/.test(value)).map((value, index) => (
            <Fragment key={value}>{(finding.adr_key || index > 0) && ' · '}<a href={value}>Source evidence{index ? ` ${index + 1}` : ''}</a></Fragment>
          ))}
        </p>
        {finding.task_key ? <FindingTask taskKey={finding.task_key} task={findings.tasks?.[finding.task_key]}
          issue={findings.task_issue_links?.[finding.task_key]} recordLink={recordLink} />
          : findings.can_write && <button type="button" className="button outlined" disabled={pending !== null}
            onClick={() => createTask([finding.key])}>{pending === finding.key ? 'Creating task…' : 'Create task'}</button>}
      </li>)}</ul>
      </section>;
    })}
  </section>;
}

function MemoryQuality({ report }) {
  const quality = report.memory_quality;
  const rows = [
    ['Applicable decision found', 'decision_accuracy'],
    ['Correct revision cited', 'revision_accuracy'],
    ['Task completed', 'completed'],
    ['Claims with verified evidence', 'verified_citations'],
  ];
  return <details className="detail table-scroll effectiveness-metrics">
    <summary>Matched task comparisons</summary>
    {quality?.matched_pairs > 0 ? <>
      <p>Matched trials compare the same task using repository files alone or with project memory. Higher percentages are better. Fewer corrections are better.</p>
      <table className="confidence-history">
        <thead><tr><th scope="col">Outcome</th><th scope="col">Repository only</th><th scope="col">Memory-assisted</th><th scope="col">Change with memory</th></tr></thead>
        <tbody>{rows.map(([label, key]) => <tr key={key}>
          <th scope="row">{label}</th>
          <td>{quality.repository[key] ? <HealthScore score={quality.repository[key]} /> : 'No data'}</td>
          <td>{quality.memorygraph[key] ? <HealthScore score={quality.memorygraph[key]} /> : 'No data'}</td>
          <td>{percentagePointChange(quality.repository[key], quality.memorygraph[key])}</td>
        </tr>)}
        <tr><th scope="row">Total model tokens</th>
          <td>{amount(quality.repository.total_model_tokens)}</td>
          <td>{amount(quality.memorygraph.total_model_tokens)}</td>
          <td>{quality.token_pairs ? `${quality.token_pairs} measured pairs` : 'No measured pairs'}</td>
        </tr>
        <tr><th scope="row">Average corrections per completed task</th>
          <td>{amount(quality.repository.average_corrections)}</td>
          <td>{amount(quality.memorygraph.average_corrections)}</td></tr>
        </tbody>
      </table>
      <p>{quality.matched_pairs} matched task comparisons.
        {' '}{quality.correction_pairs > 0
          ? `Memory-assisted runs needed ${amount(Math.abs(quality.corrections_per_task_saved))}
            ${quality.corrections_per_task_saved < 0 ? 'more' : 'fewer'} corrections per task across ${quality.correction_pairs} pairs.`
          : 'No completed pair has correction counts for both runs.'}
      </p>
    </> : <p>No matched trials are recorded for this scope. A matched trial compares the same task with repository files alone and with project memory.</p>}
    {quality?.unmatched_trials > 0 && <p>{quality.unmatched_trials} trial records excluded because their pair was missing, duplicated, or did not match the controls.</p>}
  </details>;
}

function MetricsTable({ title, reports, rows, render }) {
  return <section className="detail table-scroll effectiveness-metrics">
    <h2>{title}</h2>
    <table className="confidence-history">
      <thead><tr><th scope="col">Metric</th>{reports.map((report, index) =>
        <th scope="col" key={index}><ScopeHeading report={report} label={index ? 'Comparison' : 'Primary'} /></th>)}</tr></thead>
      <tbody>{rows.map(([label, key, ...settings]) => <tr key={key}>
        <th scope="row">{label}</th>
        {reports.map((report, index) => <td key={index}>{render(report, key, ...settings)}</td>)}
      </tr>)}</tbody>
    </table>
  </section>;
}

export function EffectivenessPage({ projectKey, projects, token, onUnauthorized, embedded = false, section }) {
  const [primary, setPrimary] = useState(() => emptyScope(projectKey || projects[0]?.key));
  const [comparison, setComparison] = useState(null);
  const [price, setPrice] = useState('');
  const [trendMetric, setTrendMetric] = useState('tasks_completed');
  const [submitted, setSubmitted] = useState(() => ({ primary }));
  const [reports, setReports] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!submitted.primary.project_key) return;
    const remote = new AbortController();
    setReports(null);
    setError('');
    const scopes = [submitted.primary, submitted.comparison].filter(Boolean);
    Promise.all(scopes.map((scope) => {
      const entries = Object.entries({ ...scope, input_price_per_million: submitted.price })
        .filter(([, value]) => value != null && value !== '');
      return reviewRequest(`/effectiveness?${new URLSearchParams(entries)}`, { token, signal: remote.signal });
    })).then((values) => { if (!remote.signal.aborted) setReports(values); }).catch((failure) => {
      if (remote.signal.aborted) return;
      if (failure.status === 401) onUnauthorized();
      else setError(failure.message);
    });
    return () => remote.abort();
  }, [submitted, token, onUnauthorized]);

  const showDelivery = !section || section === 'effectiveness';
  const showCosts = !section || section === 'costs';
  const showKnowledge = !section || section === 'knowledge';
  const heading = section === 'costs' ? 'Costs' : section === 'knowledge' ? 'Knowledge health' : 'Engineering effectiveness';
  const report = reports?.[0];
  const trace = report?.health.traceability_score;
  const constraintTests = report?.health.constraint_test_coverage;
  const insights = report && [
    report.delivery.first_pass_samples
      ? `${count(report.delivery.first_pass_percent, '%')} of measured agent changes succeeded on their first recorded attempt.`
      : report.delivery.agent_changes
        ? 'Agent changes were recorded, but none has the outcome evidence required to measure first-pass success in this scope.'
        : 'No changes were explicitly attributed to an agent in this scope, so first-pass success cannot be measured.',
  ];
  const scopeLabel = (scope, index) => reports[0].project_key === reports[1]?.project_key
    ? (scope.repository_name || (index ? 'Comparison period' : 'Primary period')) : scope.project_name;

  return <>
    <header className="page-heading"><div><div className="heading-with-help">
      {embedded ? <h2>{heading}</h2> : <h1>{heading}</h1>}
      <ContextHelp topic="effectiveness" /></div>
      </div></header>
    <form className="detail effectiveness-filters" onSubmit={(event) => {
      event.preventDefault();
      setSubmitted({ primary, comparison, price });
    }}>
      <ScopeFields title={embedded ? "This project" : "Primary"} pinned={embedded} scope={primary} change={setPrimary} {...{ projects, token, onUnauthorized }} />
      {comparison && <ScopeFields title="Comparison" pinned={embedded} scope={comparison} change={setComparison}
        {...{ projects, token, onUnauthorized }} />}
      <div className="toolbar">
        {showCosts && <label>Input price (USD per million tokens)
          <input type="number" min="0" max="10000" step="any" value={price} placeholder="Optional"
            onChange={(event) => setPrice(event.target.value)} />
        </label>}
        <button type="button" className="button outlined"
          onClick={() => setComparison(comparison ? null : { ...primary })}>
          {comparison ? 'Remove comparison' : 'Add comparison'}
        </button>
        <button type="submit" className="button primary" disabled={!primary.project_key}>Apply filters</button>
      </div>
    </form>
    {error ? <p role="alert" className="status error">{error}</p> : !reports ? (
      <p role="status">{submitted.primary.project_key ? 'Loading engineering evidence…' : 'Choose a project to view its metrics.'}</p>
    ) : <>
      {showDelivery && <>
      <p className="muted effectiveness-summary-scope">{report.project_name} · {report.repository_name ?? 'All repositories'}
        {' · '}{report.start ?? 'All history'}{report.end ? ` through ${report.end}` : report.start ? ' onward' : ''}
        {(report.start || report.end) && ' (UTC)'}</p>
      <MetricSummary metrics={[
        ['Tasks completed in period', count(report.delivery.tasks_completed),
          `${count(report.delivery.current_completed_tasks)} currently completed across all dates`, 'neutral'],
        ['Agent first-pass success', report.delivery.first_pass_samples ? count(report.delivery.first_pass_percent, '%') : 'No data',
          `${count(report.delivery.first_pass_samples)} of ${count(report.delivery.first_pass_eligible_changes)} agent outcome records measured`, 'neutral'],
        ['ADR implementation coverage', trace.denominator ? count(trace.percent, '%') : 'No data',
          trace.denominator ? `${trace.numerator} of ${trace.denominator} required ADRs linked to code` : 'No accepted ADRs marked as requiring implementation evidence',
          trace.denominator ? trace.numerator < trace.denominator ? 'gap' : 'covered' : 'neutral'],
        ['Constraint test coverage', constraintTests.denominator ? count(constraintTests.percent, '%') : 'No data',
          constraintTests.denominator ? `${constraintTests.numerator} of ${constraintTests.denominator} active constraints linked to tests` : 'No active constraints',
          constraintTests.denominator ? constraintTests.numerator < constraintTests.denominator ? 'gap' : 'covered' : 'neutral'],
      ]} insights={insights} />
      <TraceabilityDetails report={report} kind="ADR" label="ADRs" />
      <TraceabilityDetails report={report} kind="Constraint" label="constraints" />
      <ProjectFindings key={report.project_key} projectKey={report.project_key} {...{ token, onUnauthorized }} />
      <RetrievalEfficiency report={report} />
      <MemoryQuality report={report} />
      <div className="metric-grid">
        <section className="detail metric-section">
          <label className="metric-control">Weekly measure <select value={trendMetric} onChange={(event) => setTrendMetric(event.target.value)}>
            <option value="tasks_completed">Completed tasks</option>
            <option value="agent_changes">Agent changes</option>
            <option value="human_changes">Human changes</option>
            <option value="unattributed_changes">Unattributed changes</option>
          </select></label>
          <MetricChart compact title="Weekly delivery" description="Weeks start Monday, UTC. Changes include reported outcomes and task-linked commits. When a commit has no reported date, it counts in the week the task completed."
            rows={(report.delivery_trend ?? []).map((week) => ({ label: shortDay(week.week_start), value: week[trendMetric] }))} />
        </section>
      </div>
      {reports.length > 1 && <div className="metric-grid">
        <MetricChart title="First-pass success by scope" unit="%" limit={100}
          rows={reports.map((scope, index) => ({ key: index, label: scopeLabel(scope, index), value: scope.delivery.first_pass_percent }))} />
        <MetricChart title="Completed tasks by scope"
          rows={reports.map((scope, index) => ({ key: index, label: scopeLabel(scope, index), value: scope.delivery.tasks_completed }))} />
      </div>}
      <MetricsTable title="Agent effectiveness and delivery" reports={reports} rows={DELIVERY}
        render={(report, key, suffix, samples) => <>
          <strong>{amount(report.delivery[key], suffix)}</strong>
          {samples && <p className="muted">{report.delivery[samples]} reported outcomes</p>}
        </>} /></>}
      {showCosts && <MetricsTable title="Cost avoidance estimates" reports={reports} rows={ECONOMICS}
        render={(report, key, format) => <EstimateCell estimate={report.economics[key]} format={format} />} />}
      {showKnowledge && <>
      <MetricsTable title="Health" reports={reports}
        rows={[[ 'Memory score', 'memory_score' ], [ 'ADR implementation coverage', 'traceability_score' ],
          [ 'Constraint test coverage', 'constraint_test_coverage' ], [ 'Validation score', 'validation_score' ]]}
        render={(report, key) => <HealthScore score={report.health[key]} />} />
      <MetricsTable title="Memory usage" reports={reports} rows={INVENTORY} render={(report, key) => amount(report.inventory[key])} />
      <MetricsTable title="Architecture evidence" reports={reports} rows={ARCHITECTURE}
        render={(report, key) => {
          const value = report.architecture[key];
          if (key === 'constraint_coverage' && value?.denominator === 0) return 'No active constraints recorded';
          return typeof value === 'object' && value ? <HealthScore score={value} /> : amount(value);
        }} />
      <MetricsTable title="Knowledge capture" reports={reports} rows={CAPTURE} render={(report, key) => amount(report.capture[key])} /></>}
      <details className="detail effectiveness-metrics">
        <summary>Methodology and evidence limits</summary>
        <dl className="effectiveness-methodology">
          {Object.entries(reports[0].methodology).map(([name, text]) =>
            <div key={name}><dt>{name}</dt><dd>{text}</dd></div>)}
          {ECONOMICS.map(([label, key]) => <div key={key}><dt>{label}</dt><dd>{reports[0].economics[key].methodology}</dd></div>)}
        </dl>
      </details>

    </>}
  </>;
}
