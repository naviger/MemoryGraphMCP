import {
  Archive, BookOpen, Box, Braces, ChevronRight, ClipboardList, Code, Compass, Database, Eye, FileCode,
  FlaskConical, Folder, Gauge, GitCommitHorizontal, HardDrive, Route, Server, Shapes,
  GitPullRequest, Rocket, Shield, Target, TriangleAlert,
} from 'lucide-react';
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { reviewRequest } from './api.js';
import { PreviewLink } from './RecordInspector.jsx';
import { GitHubCommitGraph } from './GitHubCommitGraph.jsx';
import { GitHubFileWorkTrack, GitHubHistoryTrack, useGitHubFiles } from './GitHubHistoryTrack.jsx';
import { buildFileTimeline, githubChangeKey } from './githubFileTimeline.js';
import { TimelineItemPreview } from './TimelineItemPreview.jsx';
import { fetchRelatedTimeline } from './timelineEvidence.js';
import { codeLifetimes, layoutTimeline, preservedScrollLeft, timelineCenter } from './timelineLayout.js';

const TYPES = {
  task: ['Tasks', ClipboardList],
  goal: ['Goals', Target],
  risk: ['Risks', TriangleAlert],
  adr: ['ADRs', BookOpen],
  guidance: ['Guidance', Compass],
  constraint: ['Constraints', Shield],
  observation: ['Observations', Eye],
  commit: ['Commits', GitCommitHorizontal],
  pull_request: ['Pull requests', GitPullRequest],
  index: ['Index updates', Archive],
  deployment: ['Deployments', Rocket],
  test_run: ['Test runs', FlaskConical],
  test_check: ['Reported checks', ClipboardList],
  evaluation: ['Evaluations', Gauge],
  repository: ['Repositories', HardDrive],
  domain_concept: ['Domain concepts', Shapes],
  service: ['Services', Server],
  module: ['Modules', Folder],
  class: ['Classes', Box],
  function: ['Functions', Braces],
  source_file: ['Source files', FileCode],
  api_endpoint: ['API endpoints', Route],
  database_collection: ['Database collections', Database],
  test_suite: ['Test suites', Code],
};
const NO_ENTRIES = [];
const GROUPS = {
  Work: ['task', 'goal', 'risk'],
  Knowledge: ['guidance', 'observation'],
  Architecture: ['adr', 'constraint', 'repository', 'domain_concept', 'service', 'module',
    'class', 'function', 'source_file', 'api_endpoint', 'database_collection', 'test_suite'],
  Engineering: ['commit', 'pull_request', 'index', 'deployment'],
  Verification: ['test_run', 'test_check', 'evaluation'],
};
const ALL_TYPES = Object.keys(TYPES);
const GROUP_BY_KIND = Object.fromEntries(Object.entries(GROUPS).flatMap(([group, kinds]) =>
  kinds.map((kind) => [kind, group])));
const TYPE_COLORS = Object.fromEntries(Object.entries(GROUPS).flatMap(([group, kinds]) =>
  kinds.map((kind) => [kind, `timeline-color-${group.toLowerCase()}`])));
const tickFormat = new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric', timeZone: 'UTC' });
const monthFormat = new Intl.DateTimeFormat(undefined, { month: 'short', year: 'numeric', timeZone: 'UTC' });
const ZOOM_LEVELS = ['day', 'week', 'month'];
const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC' });

function TypePicker({ selected, setSelected }) {
  function toggle(kinds, checked) {
    setSelected((current) => checked
      ? [...new Set([...current, ...kinds])]
      : current.filter((kind) => !kinds.includes(kind)));
  }
  return <details className="timeline-type-picker">
    <summary className="button outlined">Object types <span>{selected.length}/{ALL_TYPES.length}</span></summary>
    <div className="timeline-type-options">
      {Object.entries(GROUPS).map(([group, kinds]) => {
        const count = kinds.filter((kind) => selected.includes(kind)).length;
        return <fieldset key={group}>
          <legend><label>
            <input type="checkbox" checked={count === kinds.length}
              ref={(node) => { if (node) node.indeterminate = count > 0 && count < kinds.length; }}
              onChange={(event) => toggle(kinds, event.target.checked)} />
            {group}
          </label></legend>
          {kinds.map((kind) => {
            const [label, Icon] = TYPES[kind];
            return <label key={kind}>
              <input type="checkbox" checked={selected.includes(kind)}
                onChange={(event) => toggle([kind], event.target.checked)} />
              <Icon size={15} className={TYPE_COLORS[kind]} aria-hidden="true" /> {label}
            </label>;
          })}
        </fieldset>;
      })}
    </div>
  </details>;
}

function TimelineKey({ counts, selected }) {
  return <details className="timeline-key" aria-label="Timeline key">
    <summary><strong>Key</strong> <span className="muted">Events in selected dates</span></summary>
    <div className="timeline-key-groups">{Object.entries(GROUPS).map(([group, kinds]) => (
      <section key={group} aria-label={group} className={TYPE_COLORS[kinds[0]]}>
        <h3>{group}</h3>
        <ul>{kinds.map((kind) => {
          const [label, Icon] = TYPES[kind];
          return <li key={kind} data-filtered={!selected.includes(kind) || undefined}>
            <span className="timeline-key-icon"><Icon size={14} aria-hidden="true" /></span>
            {label} <strong>{counts ? counts[kind] ?? 0 : '—'}</strong>
          </li>;
        })}</ul>
      </section>
    ))}</div>
  </details>;
}

const CODE_ACTIONS = { created: 'Created', changed: 'Changed', deleted: 'Deleted' };
const CODE_SOURCES = { github: 'GitHub', local: 'Local only', all: 'All' };
const AXIS_HEIGHT = 36;

function TimelineColumns({ rows, axis, layout, connections, scroller, onScroll, footer, testing, legend }) {
  const id = useId();
  const [heights, setHeights] = useState({});
  const dateRail = useRef(null);
  const testingRail = useRef(null);
  const dock = useRef(null);
  const verticalViewport = useRef(null);
  const [horizontalOffset, setHorizontalOffset] = useState(0);
  const [railWidth, setRailWidth] = useState(0);
  const rowIds = JSON.stringify(rows.map((row) => row.id));

  useLayoutEffect(() => {
    const content = scroller.current.firstElementChild;
    function measure(elements) {
      const sizes = Object.fromEntries(elements.map((row) => [row.dataset.timelineRow, row.getBoundingClientRect().height]));
      setHeights((current) => Object.keys(sizes).every((key) => current[key] === sizes[key])
        ? current : { ...current, ...sizes });
    }
    const elements = [...content.querySelectorAll('[data-timeline-row]')];
    measure(elements);
    const observer = new ResizeObserver((entries) => measure(entries.map((entry) => entry.target)));
    elements.forEach((row) => observer.observe(row));
    return () => observer.disconnect();
  }, [rowIds, scroller]);

  useLayoutEffect(() => {
    const element = scroller.current;
    const syncWidth = () => setRailWidth(element.clientWidth);
    syncWidth();
    const observer = new ResizeObserver(syncWidth);
    observer.observe(element);
    return () => observer.disconnect();
  }, [scroller]);

  useLayoutEffect(() => {
    dateRail.current.scrollLeft = scroller.current.scrollLeft;
    testingRail.current.scrollLeft = scroller.current.scrollLeft;
    setHorizontalOffset(scroller.current.scrollLeft);
  }, [layout.width, railWidth, scroller]);

  function syncScroll(event) {
    const left = event.currentTarget.scrollLeft;
    dateRail.current.scrollLeft = left;
    testingRail.current.scrollLeft = left;
    setHorizontalOffset(left);
    onScroll(event);
  }

  useLayoutEffect(() => {
    const viewport = verticalViewport.current;
    function fitViewport() {
      viewport.style.maxHeight = `${Math.max(94, window.innerHeight - viewport.getBoundingClientRect().top - dock.current.offsetHeight - 16)}px`;
    }
    fitViewport();
    const observer = new ResizeObserver(fitViewport);
    observer.observe(viewport.closest('.project-timeline'));
    observer.observe(dock.current);
    window.addEventListener('resize', fitViewport);
    return () => {
      observer.disconnect();
      window.removeEventListener('resize', fitViewport);
    };
  }, []);

  const maxOffset = Math.max(0, layout.width - railWidth);
  return <div className="timeline-columns">
    <div className="timeline-ruler-shell">
      <div className="timeline-ruler">
        <div className="timeline-row-header"><strong>Activity</strong></div>
        <div ref={dateRail} className="timeline-date-rail" style={{ width: railWidth }} aria-label="Timeline dates">
          <div style={{ width: layout.width }}>{axis}</div>
        </div>
      </div>
    </div>
    <div ref={verticalViewport} className="timeline-viewport" tabIndex={0} aria-label="Vertically scrollable timeline rows">
      <div className="timeline-rows">
        <div className="timeline-row-headers" aria-label="Timeline row headers">
          {rows.map((row, index) => <div key={row.id} className="timeline-row-header"
            data-header-row={row.id} data-related={row.related || undefined} style={{ height: heights[row.id] }}>
            {row.toggle ? <button type="button" className={row.className} onClick={row.toggle}
              aria-expanded={!row.collapsed} aria-controls={`${id}-${index}`}>
              {row.label}<ChevronRight size={15} aria-hidden="true" />
            </button> : row.label}
          </div>)}
        </div>
        <div ref={scroller} className="timeline-scroll" tabIndex={0} aria-label="Scrollable timeline" onScroll={syncScroll}>
          <div className="timeline-content" style={{ width: layout.width }}>
            {rows.map((row, index) => <div key={row.id} id={`${id}-${index}`} data-timeline-row={row.id} className="timeline-row">
              {row.content}
            </div>)}
            {connections}
          </div>
        </div>
      </div>
      {footer && <div className="timeline-footer">{footer}</div>}
    </div>
    <div ref={dock} className="timeline-bottom">
      <div className="timeline-scrollbar-row">
        <div className="timeline-row-header"><strong>Testing by day</strong></div>
        <div>
          <div ref={testingRail} className="timeline-date-rail timeline-testing-rail" style={{ width: railWidth }}>
            {testing}
          </div>
        <div className="timeline-scrollbar" style={{ width: railWidth }}>
          <input type="range" aria-label="Scroll timeline horizontally" disabled={maxOffset === 0}
            min="0" max={Math.ceil(maxOffset)} value={Math.min(Math.round(horizontalOffset), Math.ceil(maxOffset))}
            onChange={(event) => { scroller.current.scrollLeft = Number(event.target.value); }} />
        </div>
        </div>
      </div>
      {legend}
    </div>
  </div>;
}

function CodeFileTrack({ file, layout, navigate }) {
  const [selection, setSelection] = useState(null);
  const x = (event) => layout.position(Date.parse(event.timestamp));
  const markerGroups = new Map();
  for (const event of file.events) {
    const slot = Math.round(x(event) / 22);
    if (!markerGroups.has(slot)) markerGroups.set(slot, []);
    markerGroups.get(slot).push(event);
  }
  const groups = [...markerGroups.values()];
  const detail = groups.find((events) => events[0].key === selection?.key);
  return <div className="timeline-code timeline-code-file" aria-label={file.path}>
    {codeLifetimes(file.events).map(([first, last]) => <div key={first.key}
      className="timeline-code-line" style={{ left: x(first), width: x(last) - x(first) }} />)}
    {groups.map((events) => {
      const active = events === detail;
      const title = events.length > 1 ? `${events.length} events for ${file.path}`
        : `${CODE_ACTIONS[events[0].action]} ${file.path} on ${dateFormat.format(new Date(events[0].timestamp))}`;
      return <button type="button" key={events[0].key} className="timeline-code-point"
        style={{ left: x(events[0]) }} data-action={events.at(-1).action}
        aria-label={title} title={title} aria-pressed={active}
        onClick={(click) => setSelection(active ? null : { key: events[0].key, trigger: click.currentTarget })}>
        {events.length > 1 ? events.length : <span aria-hidden="true" />}
      </button>;
    })}
    {detail && <TimelineItemPreview title={file.path} trigger={selection.trigger} onClose={() => setSelection(null)}
      summary={<p>{CODE_ACTIONS[detail[0].action]} · {dateFormat.format(new Date(detail[0].timestamp))}
        {detail.length > 1 && ` · ${detail.length} changes`}</p>}>
      <ul>
      {detail.map((event) => <li key={event.key}>
        <a href={`/entities/${encodeURIComponent(event.key)}`}
          onClick={(click) => navigate(click, `/entities/${encodeURIComponent(event.key)}`)}>{CODE_ACTIONS[event.action]}</a>
        {' · '}{dateFormat.format(new Date(event.timestamp))}
        {event.source_url ? <> · <a href={event.source_url} target="_blank" rel="noreferrer">
          {event.revision?.slice(0, 12) ?? 'GitHub commit'}
        </a></> : event.revision && ` · ${event.revision.slice(0, 12)}`}
        {event.branch && ` · ${event.branch}`}
      </li>)}
      </ul>
    </TimelineItemPreview>}
  </div>;
}

function testingRoute(projectKey, runId) {
  const query = new URLSearchParams({ tab: 'Testing', run: runId });
  return `/projects/${encodeURIComponent(projectKey)}?${query}`;
}

const HEALTH_PRIORITY = { unknown: 0, green: 1, yellow: 2, red: 3 };
const HEALTH_LABELS = { green: 'Healthy', yellow: 'Warnings', red: 'Failing', unknown: 'Health unknown' };

function DailyTesting({ days, layout, projectKey, navigate, showCI, showChecks }) {
  const [selectedDay, setSelectedDay] = useState(null);
  const columns = [];
  const results = days.flatMap((day) => {
    const run = showCI ? day.latest_run : null;
    const reports = showChecks ? day.reports : [];
    if (!run && !reports.length) return [];
    const counts = reports.flatMap((report) => report.checks).reduce((result, check) => {
      result[check.result] = (result[check.result] ?? 0) + 1;
      return result;
    }, {});
    const checkHealth = counts.failed ? 'red' : counts.blocked || counts.skipped
      ? 'yellow' : counts.passed ? 'green' : 'unknown';
    const left = layout.position(Date.parse(day.day + 'T12:00:00Z'));
    const available = columns.findIndex((last) => left - last >= 156);
    const lane = available === -1 ? columns.length : available;
    columns[lane] = left;
    const health = run && (!reports.length || HEALTH_PRIORITY[day.health] >= HEALTH_PRIORITY[checkHealth])
      ? day.health : checkHealth;
    const source = run ? (reports.length ? 'CI + checks' : 'CI') : 'Checks';
    return [{ ...day, run, reports, counts, left, lane, ciHealth: day.health, health, checkHealth, source }];
  });
  const detail = results.find((day) => day.day === selectedDay?.day);
  const path = detail?.run ? testingRoute(projectKey, detail.run.run_id) : null;
  const status = (counts) => counts.counts_reported === false ? counts.status : `${counts.passed ?? 0} passed / ${counts.failed ?? 0} failed`;

  return <section className="timeline-testing" style={{ width: layout.width }} aria-label="Daily testing timeline">
    {!results.length && <header><span className="muted">No test results match these dates and filters.</span></header>}
    <div className="timeline-test-track" style={{ height: columns.length * 36 }}>
      {results.map((day) => <button type="button" className="timeline-health-status timeline-test-day"
        key={day.day} style={{ left: day.left, top: day.lane * 36 }} data-health={day.health}
        aria-pressed={detail?.day === day.day}
        aria-label={`${day.day} · ${day.source} · ${HEALTH_LABELS[day.health]} · ${status(day.run ?? day.counts)}`}
        onClick={(event) => setSelectedDay(detail?.day === day.day ? null : { day: day.day, trigger: event.currentTarget })}>
        {day.source} · {status(day.run ?? day.counts)}
      </button>)}
    </div>
    {detail && <TimelineItemPreview title={`Testing · ${detail.day}`} trigger={selectedDay.trigger}
      onClose={() => setSelectedDay(null)} summary={<p>{HEALTH_LABELS[detail.health]} · {status(detail.run ?? detail.counts)}</p>}>
      <div className="timeline-test-detail">
      {detail.run && <div>
        <a href={path} onClick={(event) => navigate(event, path)}>Latest CI run</a>
        {' · '}{HEALTH_LABELS[detail.ciHealth]}
        {' · '}{detail.ci_runs} {detail.ci_runs === 1 ? 'run' : 'runs'} that day
        {detail.run.counts_reported === false ? <p>Individual test counts unavailable</p> : <dl>
          <div title="Tests reported by this run, including skipped tests"><dt>Available</dt><dd>{detail.run.passed + detail.run.failed + detail.run.skipped}</dd></div>
          <div><dt>Run</dt><dd>{detail.run.passed + detail.run.failed}</dd></div>
          <div><dt>Passed</dt><dd>{detail.run.passed}</dd></div>
          <div><dt>Failed</dt><dd>{detail.run.failed}</dd></div>
        </dl>}
      </div>}
      {detail.reports.length > 0 && <div>
        <strong>Task-reported checks</strong> · {HEALTH_LABELS[detail.checkHealth]} · {status(detail.counts)}
        {!!detail.counts.skipped && ` · ${detail.counts.skipped} skipped`}
        {!!detail.counts.blocked && ` · ${detail.counts.blocked} blocked`}
        <ul>{detail.reports.map((report) => <li key={report.key}>
          <a href={`/entities/${encodeURIComponent(report.key)}`}
            onClick={(event) => navigate(event, `/entities/${encodeURIComponent(report.key)}`)}>
            {dateFormat.format(new Date(report.timestamp))}
          </a>
          {' · '}{report.checks.length} {report.checks.length === 1 ? 'check' : 'checks'}
        </li>)}</ul>
      </div>}
      </div>
    </TimelineItemPreview>}
  </section>;
}

function EntryDetails({ marker, projectKey, navigate, anchor, trace }) {
  const [label, Icon] = TYPES[marker.kind];
  return <section className="timeline-entry-detail" aria-label="Timeline event details">
    <div className="timeline-detail-header">
      <h3><Icon size={18} className={TYPE_COLORS[marker.kind]} aria-hidden="true" /> {label}</h3>
    </div>
    <ul>{marker.entries.map((entry) => {
      const route = entry.key ? `/${entry.destination}/${encodeURIComponent(entry.key)}`
        : entry.run_id ? testingRoute(projectKey, entry.run_id)
        : entry.destination ? `/projects/${encodeURIComponent(projectKey)}?tab=${encodeURIComponent(entry.destination)}` : null;
      return <li key={entry.id}>
        {route ? <a href={route} onClick={(event) => navigate(event, route)}>{entry.title}</a> : <strong>{entry.title}</strong>}
        {entry.key && ['adr', 'task'].includes(entry.kind) && <button type="button" className="button outlined"
          aria-pressed={anchor?.key === entry.key} onClick={() => trace(entry)}>Show connections</button>}
        <div className="muted">{entry.action} · <time dateTime={entry.timestamp}>
          {entry.kind === 'adr' ? tickFormat.format(new Date(entry.timestamp)) : dateFormat.format(new Date(entry.timestamp))}
        </time> · {entry.basis}{entry.source && ` · ${entry.source}`}</div>
      </li>;
    })}</ul>
  </section>;
}

function ArchitectureInventory({ entities, selected, navigate }) {
  const [open, setOpen] = useState(false);
  const [limit, setLimit] = useState(40);
  const objects = entities.flatMap((entity) => {
    const kind = entity.entity_type === 'ADR' ? 'adr'
      : entity.entity_type.replace(/([a-z])([A-Z])/g, '$1_$2').toLowerCase();
    return GROUPS.Architecture.includes(kind) && selected.includes(kind) ? [{ ...entity, kind }] : [];
  });
  if (!objects.length) return null;
  return <details className="timeline-entry-detail" onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>Architecture objects ({objects.length})</summary>
    {open && <>
      <p className="muted">Project inventory, including objects without a dated event.</p>
      <ul>{objects.slice(0, limit).map((entity) => <li key={entity.key}>
        <PreviewLink destination="entities" entityKey={entity.key} navigate={navigate}>{entity.name}</PreviewLink>
        <span className="muted"> · {TYPES[entity.kind][0]}</span>
      </li>)}</ul>
      {limit < objects.length && <button type="button" className="button outlined" onClick={() => setLimit(limit + 40)}>
        Show more objects
      </button>}
    </>}
  </details>;
}

export function ProjectTimeline({ projectKey, entities, token, navigate, onUnauthorized }) {
  const [selected, setSelected] = useState(ALL_TYPES);
  const [start, setStart] = useState('');
  const [end, setEnd] = useState('');
  const [zoom, setZoom] = useState({ scale: 'day', anchor: null });
  const [viewport, setViewport] = useState(0);
  const [page, setPage] = useState({ entries: [], next_offset: null, filter: '', loading: true });
  const [selectedMarker, setSelectedMarker] = useState(null);
  const [collapsed, setCollapsed] = useState({});
  const [codeSource, setCodeSource] = useState('github');
  const [codeCollapsed, setCodeCollapsed] = useState(false);
  const [activityCollapsed, setActivityCollapsed] = useState(false);
  const [codeLimit, setCodeLimit] = useState(8);
  const [githubHistory, setGitHubHistory] = useState(null);
  const [githubLimit, setGitHubLimit] = useState(12);
  const [fileLimit, setFileLimit] = useState(12);
  const [fileQuery, setFileQuery] = useState('');
  const [activeChange, setActiveChange] = useState(null);
  const [onlyTouched, setOnlyTouched] = useState(false);
  const [anchor, setAnchor] = useState(null);
  const [connections, setConnections] = useState(null);
  const scroller = useRef(null);
  const scrollPosition = useRef(0);
  const previousLayout = useRef(null);
  const request = useRef(null);
  const fetching = useRef(false);
  const invalidDates = Boolean(start && end && start > end);
  const filter = JSON.stringify([selected, start, end]);
  const base = `/projects/${encodeURIComponent(projectKey)}/timeline`;
  const githubEndpoint = `/projects/${encodeURIComponent(projectKey)}/github-history`;
  const githubFilter = JSON.stringify([projectKey, start, end]);
  const showGitHub = codeSource !== 'local';
  const history = showGitHub && githubHistory?.filter === githubFilter ? githubHistory : null;
  const historyEvents = history?.data?.events ?? NO_ENTRIES;
  const graphCommits = history?.data?.graph ?? NO_ENTRIES;
  const historyDates = useMemo(() => [...historyEvents, ...graphCommits], [historyEvents, graphCommits]);
  const changesToRead = useMemo(() => {
    const recent = historyEvents.slice(-githubLimit);
    const focused = historyEvents.find((event) => githubChangeKey(event) === activeChange);
    return focused && !recent.includes(focused) ? [focused, ...recent] : recent;
  }, [activeChange, githubLimit, historyEvents]);
  const githubFiles = useGitHubFiles(changesToRead, githubEndpoint, token, onUnauthorized);
  const fileTracks = useMemo(() => buildFileTimeline(historyEvents, githubFiles), [githubFiles, historyEvents]);
  const highlightedChange = historyEvents.find((event) => githubChangeKey(event) === activeChange);
  const shownFiles = fileTracks.filter((track) =>
    (!onlyTouched || !highlightedChange || track.events.some((event) => githubChangeKey(event.change) === activeChange))
    && [track.path, ...track.aliases].some((path) => path.toLowerCase().includes(fileQuery.trim().toLowerCase())));
  const loadedChanges = historyEvents.filter((event) => githubFiles[githubChangeKey(event)]?.files).length;
  const visibleConnections = connections?.anchor === anchor && connections?.filter === filter ? connections : null;
  const entries = useMemo(() => {
    const combined = new Map(page.entries.map((entry) => [entry.id, entry]));
    for (const entry of visibleConnections?.entries ?? []) {
      if (selected.includes(entry.kind)) combined.set(entry.id, entry);
    }
    return [...combined.values()];
  }, [page.entries, selected, visibleConnections]);
  const zoomAnchor = zoom.filter === filter ? zoom.anchor : null;
  const allCode = page.filter === filter ? page.code ?? NO_ENTRIES : NO_ENTRIES;
  const code = useMemo(() => allCode.flatMap((file) => {
    const events = file.events.filter((event) => CODE_ACTIONS[event.action] &&
      (codeSource === 'all' ? event.source !== 'github' : codeSource === 'local' && event.source === 'local'));
    return events.length ? [{ ...file, events }] : [];
  }), [allCode, codeSource]);
  const testDays = page.filter === filter ? page.testDays ?? NO_ENTRIES : NO_ENTRIES;
  const showCI = selected.includes('test_run');
  const showChecks = selected.includes('test_check');
  const testDates = useMemo(() => testDays.filter((day) =>
    (showCI && day.latest_run) || (showChecks && day.reports.length)).map((day) => day.day),
  [showCI, showChecks, testDays]);
  const layout = useMemo(() => layoutTimeline(entries, viewport, zoom.scale, zoomAnchor, code, testDates, GROUP_BY_KIND, historyDates),
    [entries, viewport, zoom.scale, zoomAnchor, code, testDates, historyDates]);

  useLayoutEffect(() => {
    const node = scroller.current;
    const observer = new ResizeObserver(([entry]) => setViewport(entry.contentRect.width));
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  useLayoutEffect(() => {
    if (page.filter !== filter) return;
    const node = scroller.current;
    const previous = previousLayout.current?.filter === filter ? previousLayout.current.layout : null;
    const anchor = previousLayout.current?.zoom !== zoom ? zoomAnchor : null;
    node.scrollLeft = preservedScrollLeft(previous, layout, scrollPosition.current, anchor);
    scrollPosition.current = node.scrollLeft;
    previousLayout.current = { filter, layout, zoom };
  }, [filter, layout, page.filter, zoom, zoomAnchor]);

  function fetchPage(offset, controller, replace = false) {
    fetching.current = true;
    const params = new URLSearchParams({ offset: String(offset) });
    if (!selected.length) params.set('health_only', 'true');
    if (selected.length !== ALL_TYPES.length) selected.forEach((kind) => params.append('kinds', kind));
    if (start) params.set('start', start);
    if (end) params.set('end', end);
    if (!replace) setPage((current) => ({ ...current, loading: true }));
    reviewRequest(`${base}?${params}`, { token, signal: controller.signal })
      .then((result) => {
        if (controller.signal.aborted) return;
        setPage((current) => ({
          entries: replace ? result.entries : [...new Map(
            [...current.entries, ...result.entries].map((entry) => [entry.id, entry]),
          ).values()],
          next_offset: result.next_offset, loading: false, filter,
          testDays: replace ? result.test_days : current.testDays,
          counts: replace ? result.counts : current.counts,
          code: replace ? result.code : current.code,
        }));
      }).catch((error) => {
        if (controller.signal.aborted) return;
        if (error.status === 401) onUnauthorized();
        else setPage((current) => ({ ...current, error: error.message, loading: false }));
      }).finally(() => { if (!controller.signal.aborted) fetching.current = false; });
  }

  useEffect(() => {
    setSelectedMarker(null);
    setAnchor(null);
    previousLayout.current = null;
    const controller = new AbortController();
    request.current = controller;
    fetching.current = false;
    const enabled = !invalidDates;
    setPage({ entries: [], next_offset: null, filter, loading: enabled });
    if (enabled) fetchPage(0, controller, true);
    return () => controller.abort();
  }, [filter, projectKey, token, onUnauthorized]); // filter contains selected types and both dates

  useEffect(() => {
    if (!showGitHub || invalidDates) return;
    const controller = new AbortController();
    setGitHubHistory(null);
    const params = new URLSearchParams();
    if (start) params.set('start', start);
    if (end) params.set('end', end);
    reviewRequest(`${githubEndpoint}?${params}`, { token, signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted) setGitHubHistory({ filter: githubFilter, data });
      })
      .catch((error) => {
        if (controller.signal.aborted) return;
        if (error.status === 401) onUnauthorized();
        else setGitHubHistory({ filter: githubFilter, error: error.message });
      });
    return () => controller.abort();
  }, [end, githubEndpoint, githubFilter, invalidDates, onUnauthorized, showGitHub, start, token]);

  useEffect(() => {
    if (!anchor) return;
    const controller = new AbortController();
    const dates = {};
    if (start) dates.start = start;
    if (end) dates.end = end;
    fetchRelatedTimeline({ base, anchor, dates, token, signal: controller.signal })
      .then((result) => {
        if (!controller.signal.aborted) setConnections({ ...result, anchor, filter });
      })
      .catch((error) => {
        if (controller.signal.aborted) return;
        if (error.status === 401) onUnauthorized();
        else setConnections({ anchor, filter, error: error.message });
      });
    return () => controller.abort();
  }, [anchor, base, end, filter, onUnauthorized, start, token]);

  function maybeLoadOlder() {
    if (scroller.current.scrollLeft <= 180 && page.filter === filter && page.next_offset != null
      && !fetching.current && !page.error) fetchPage(page.next_offset, request.current);
  }

  // Fill a wide viewport when the first page does not itself overflow.
  useEffect(() => {
    if (!page.loading && scroller.current.scrollWidth <= scroller.current.clientWidth) maybeLoadOlder();
  }, [page, layout]);

  function changeScale(scale) {
    if (scale === zoom.scale) return;
    setSelectedMarker(null);
    setZoom({ scale, anchor: timelineCenter(layout, scroller.current.scrollLeft), filter });
  }

  function trace(entry) {
    setAnchor(entry);
  }

  function selectMarker(item, trigger) {
    const opening = selectedMarker?.id !== item.id;
    setSelectedMarker(opening ? { id: item.id, trigger } : null);
    const uniqueRecords = new Set(item.entries.map((entry) => entry.key));
    if (opening && ['adr', 'task'].includes(item.kind) && uniqueRecords.size === 1 && item.entries[0].key) {
      trace(item.entries[0]);
    }
  }

  const linkedEntries = new Map(visibleConnections?.entries?.map((entry) => [entry.id, entry]));
  const origin = layout.markers.find((item) => item.entries.some((entry) => entry.id === anchor?.id));
  const related = layout.markers.filter((item) => item !== origin && item.entries.some((entry) => linkedEntries.has(entry.id)));
  const relatedMarkers = new Set(related.map((item) => item.id));
  function jumpTo(item) {
    if (activityCollapsed) setActivityCollapsed(false);
    if (collapsed[item.group]) setCollapsed((current) => ({ ...current, [item.group]: false }));
    scroller.current.scrollTo({ left: item.left - viewport / 2 });
    requestAnimationFrame(() => {
      const button = [...scroller.current?.querySelectorAll('[data-marker-id]') ?? []]
        .find((node) => node.dataset.markerId === item.id);
      if (button) setSelectedMarker({ id: item.id, trigger: button });
    });
  }

  const marker = layout.markers.find((item) => item.id === selectedMarker?.id && !activityCollapsed && !collapsed[item.group]);
  const activityHeight = 36;
  let groupTop = activityHeight;
  const groupRows = Object.keys(GROUPS).map((group) => {
    const hidden = Boolean(collapsed[group]);
    const height = hidden ? 42 : Math.max(42, 12 + (layout.groupLanes[group] ?? 0) * 38);
    const top = groupTop;
    groupTop += height;
    return { group, hidden, height, top };
  });
  const groupByName = Object.fromEntries(groupRows.map((row) => [row.group, row]));
  const markerCenter = (item) => groupByName[item.group].top + 22 + item.lane * 38;
  const visibleRelated = related.filter((item) => !collapsed[item.group]);
  const lines = !activityCollapsed && origin && !collapsed[origin.group] && visibleRelated.length ? (
    <svg className="timeline-connections" width={layout.width} height={groupTop} aria-hidden="true">
      {visibleRelated.map((item) => {
        const y1 = markerCenter(origin);
        const y2 = markerCenter(item);
        return <path key={item.id}
          d={`M ${origin.left} ${y1} Q ${(origin.left + item.left) / 2} ${Math.min(y1, y2) - 30} ${item.left} ${y2}`} />;
      })}
    </svg>
  ) : null;
  const axis = <div className="timeline-axis" style={{ height: AXIS_HEIGHT }}>
    {layout.ticks.map(({ time, left }) => <div key={time} className="timeline-tick" style={{ left }}>
      <time dateTime={new Date(time).toISOString().slice(0, 10)} title={new Date(time).toISOString().slice(0, 10)}>
        {(zoom.scale === 'month' ? monthFormat : tickFormat).format(new Date(time))}
      </time>
    </div>)}
  </div>;
  const rows = [
    { id: 'activity', label: 'Activity groups', collapsed: activityCollapsed,
      toggle: () => setActivityCollapsed((current) => !current),
      content: <div className="timeline-group-track" style={{ height: activityHeight }}
        data-collapsed={activityCollapsed || undefined} /> },
    ...(activityCollapsed ? [] : groupRows).map(({ group, height, hidden }) => ({
      id: group, label: group, className: `timeline-color-${group.toLowerCase()}`,
      collapsed: hidden, toggle: () => setCollapsed((current) => ({ ...current, [group]: !current[group] })),
      content: <div className="timeline-group-track" style={{ height }} data-collapsed={hidden || undefined}>
        {!hidden && layout.markers.filter((item) => item.group === group).map((item) => {
          const [label, Icon] = TYPES[item.kind];
          const title = item.entries.length === 1 ? item.entries[0].title : `${item.entries.length} ${label.toLowerCase()}`;
          return <button key={item.id} type="button" className={`timeline-point ${TYPE_COLORS[item.kind]}`} data-kind={item.kind} data-marker-id={item.id}
            data-connection={item === origin ? 'origin' : relatedMarkers.has(item.id) ? 'related' : undefined}
            style={{ left: item.left, top: 7 + item.lane * 38 }}
            aria-label={`${label}: ${title}${relatedMarkers.has(item.id) ? ' (related)' : ''}`}
            title={title} aria-pressed={selectedMarker?.id === item.id} onClick={(event) => selectMarker(item, event.currentTarget)}>
            <Icon size={17} aria-hidden="true" />
            {item.entries.length > 1 && <span aria-hidden="true">{item.entries.length}</span>}
          </button>;
        })}
      </div>,
    })),
    {
      id: 'code', label: 'Code', className: 'timeline-color-engineering',
      collapsed: codeCollapsed, toggle: () => setCodeCollapsed((current) => !current),
      content: codeCollapsed ? <div className="timeline-group-track" style={{ height: 42 }} data-collapsed />
        : <div className="timeline-code-toolbar" aria-label="Code timeline">
        <div className="timeline-zoom" role="group" aria-label="Code evidence source">
          {Object.entries(CODE_SOURCES).map(([source, label]) => <button key={source} type="button"
            className="button outlined" aria-pressed={codeSource === source} onClick={() => { setCodeSource(source); setCodeLimit(8); }}>
            {label}
          </button>)}
        </div>
        {showGitHub && !invalidDates && <>
          {!history && <span role="status">Loading GitHub history…</span>}
          {history?.error && <span role="status">{history.error}</span>}
          {history?.data && <span className="muted">
            {historyEvents.length ? `GitHub · ${history.data.branch}` : 'No GitHub changes in these dates.'}
            {history.data.truncated && ' · Partial history'}
          </span>}
        </>}
        {codeSource !== 'github' && <span className="muted">{code.length ? `${code.length} local files` : 'No local file changes in these dates.'}</span>}
        {code.length > codeLimit && <button type="button" className="button outlined" onClick={() => setCodeLimit(codeLimit + 20)}>
          Show more files
        </button>}
      </div>,
    },
    ...(!codeCollapsed && graphCommits.length ? [{
      id: 'git-graph', label: <div><strong>Commit graph</strong><div className="muted">Solid · parent<br />Dashed · PR result</div></div>,
      content: <GitHubCommitGraph commits={graphCommits} pullConnections={history.data.pull_connections}
        layout={layout} branch={history.data.branch}
        activeChange={activeChange} selectChange={setActiveChange} />,
    }] : []),
    ...(!codeCollapsed && historyEvents.length ? [
      { id: 'pulls', label: <strong>Merged PRs</strong>, content: <GitHubHistoryTrack kind="pull"
        events={historyEvents} layout={layout} details={githubFiles} activeChange={activeChange}
        selectChange={setActiveChange} endpoint={githubEndpoint} token={token} /> },
      { id: 'branch-commits', label: <strong>Other commits</strong>, content: <GitHubHistoryTrack kind="commit"
        events={historyEvents} layout={layout} details={githubFiles} activeChange={activeChange}
        selectChange={setActiveChange} endpoint={githubEndpoint} token={token} /> },
    ] : []),
    ...(!codeCollapsed && historyEvents.length ? [{
      id: 'github-files', label: <strong>Work by file</strong>,
      content: <div className="timeline-code-toolbar">
        <label>Find a file<input value={fileQuery} onChange={(event) => { setFileQuery(event.target.value); setFileLimit(12); }} /></label>
        <span className="muted">{shownFiles.length} files · {loadedChanges}/{historyEvents.length} changes loaded</span>
        {highlightedChange && <>
          <span className="muted">Highlighted {highlightedChange.number ? `PR #${highlightedChange.number}` : highlightedChange.ref.slice(0, 7)}</span>
          <label className="timeline-touched-filter"><input type="checkbox" checked={onlyTouched}
            onChange={(event) => setOnlyTouched(event.target.checked)} /> Only touched files</label>
          <button type="button" className="button outlined" onClick={() => { setActiveChange(null); setOnlyTouched(false); }}>Clear highlight</button>
        </>}
        {historyEvents.length > githubLimit && <button type="button" className="button outlined"
          onClick={() => setGitHubLimit((limit) => limit + 12)}>Load earlier file changes</button>}
        {shownFiles.length > fileLimit && <button type="button" className="button outlined"
          onClick={() => setFileLimit((limit) => limit + 20)}>Show more GitHub files</button>}
      </div>,
    }, ...shownFiles.slice(0, fileLimit).map((track) => ({
      id: `github-file:${track.path}:${githubChangeKey(track.events[0].change)}`,
      label: <span className="timeline-file-header" title={track.path}>{track.path}</span>,
      related: track.events.some((event) => githubChangeKey(event.change) === activeChange),
      content: <GitHubFileWorkTrack track={track} layout={layout} activeChange={activeChange}
        selectChange={setActiveChange} entities={entities} token={token} navigate={navigate} endpoint={githubEndpoint} />,
    }))] : []),
    ...(codeCollapsed ? [] : code.slice(0, codeLimit)).map((file) => {
      const id = JSON.stringify([file.repository_key, file.path]);
      return {
        id, label: <span className="timeline-file-header" title={`${file.repository}/${file.path}`}>{file.path}</span>,
        content: <CodeFileTrack file={file} layout={layout} navigate={navigate} />,
      };
    }),
  ];
  return <section className="detail project-timeline" aria-label="Project timeline">
    <div className="timeline-controls">
      <div className="timeline-zoom" role="group" aria-label="Timeline zoom">
        {ZOOM_LEVELS.map((scale) => <button key={scale} type="button" className="button outlined"
          aria-pressed={zoom.scale === scale} onClick={() => changeScale(scale)}>
          {scale}
        </button>)}
      </div>
      <TypePicker selected={selected} setSelected={setSelected} />
      <label>From<input type="date" value={start} onChange={(event) => setStart(event.target.value)} /></label>
      <label>Through<input type="date" value={end} onChange={(event) => setEnd(event.target.value)} /></label>
    </div>
    {(invalidDates || page.error) && <p role="alert" className="status error">
      {invalidDates ? 'Start date must not be after end date.' : page.error}
    </p>}
    <TimelineColumns rows={rows} axis={axis} layout={layout} connections={lines} scroller={scroller}
      onScroll={(event) => {
        scrollPosition.current = event.currentTarget.scrollLeft;
        maybeLoadOlder();
      }} testing={<DailyTesting days={testDays} layout={layout} projectKey={projectKey}
        navigate={navigate} showCI={showCI} showChecks={showChecks} />}
      legend={<TimelineKey counts={page.counts} selected={selected} />} footer={<>
    <ArchitectureInventory entities={entities} selected={selected} navigate={navigate} />
    {page.loading && <p className="muted" role="status">Loading activity…</p>}
    {!page.loading && !page.error && !invalidDates && !page.entries.length &&
      <p className="muted">{selected.length ? 'No dated activity matches these filters.' : 'Select object types.'}</p>}
    {marker && <TimelineItemPreview title={marker.entries.length === 1 ? marker.entries[0].title : TYPES[marker.kind][0]}
      trigger={selectedMarker.trigger} onClose={() => setSelectedMarker(null)} summary={<p>
        {marker.entries.length === 1 ? marker.entries[0].action : `${marker.entries.length} events`}
        {' · '}{dateFormat.format(new Date(marker.time))}
      </p>}>
      <EntryDetails marker={marker} projectKey={projectKey} navigate={navigate} anchor={anchor} trace={trace} />
    </TimelineItemPreview>}
    {anchor && <section className="timeline-entry-detail" aria-label="Timeline connections">
      <div className="timeline-detail-header">
        <h3>Connections for {anchor.title}</h3>
        <button type="button" className="button outlined" onClick={() => setAnchor(null)}>Clear connections</button>
      </div>
      {!visibleConnections && <p role="status">Loading connections…</p>}
      {visibleConnections?.error && <p role="alert">{visibleConnections.error}</p>}
      {visibleConnections?.entries && <>
        <p className="muted">{related.length} related markers in viewable dates and types.</p>
        {related.length > 0 && <ul>{related.map((item) => {
          const event = item.entries.find((entry) => linkedEntries.has(entry.id));
          return <li key={item.id}>
            <button type="button" className="button outlined" onClick={() => jumpTo(item)}>{event.title}</button>
            {linkedEntries.get(event.id).revision_match && <span className="muted"> · Matching revision</span>}
          </li>;
        })}</ul>}
        {visibleConnections.links.size > 0 && <ul>
          {[...visibleConnections.links.values()].map((link) => <li key={link.key}>
            <PreviewLink destination={link.destination} entityKey={link.key} navigate={navigate}>{link.name}</PreviewLink>
            <span className="muted"> · {link.relationships.map((name) => name.replaceAll('_', ' ')).join(' → ')}</span>
          </li>)}
        </ul>}
        {visibleConnections.checks.length > 0 && <ul>
          {visibleConnections.checks.map((check, index) => <li key={index}>{check.command} · {check.result}</li>)}
        </ul>}
        {!visibleConnections.links.size && !visibleConnections.entries.length && !visibleConnections.checks.length &&
          <p>No linked evidence found in the project graph.</p>}
      </>}
    </section>}
    </>} />
  </section>;
}
