import {
  Archive, BookOpen, Box, Braces, ClipboardList, Code, Compass, Database, Eye, FileCode,
  FlaskConical, Folder, Gauge, GitCommitHorizontal, HardDrive, Route, Server, Shapes,
  GitPullRequest, Rocket, Shield, Target, TriangleAlert,
} from 'lucide-react';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { reviewRequest } from './api.js';
import { PreviewLink } from './RecordInspector.jsx';
import { fetchRelatedTimeline } from './timelineEvidence.js';
import { codeLifetimes, layoutTimeline, preservedScrollLeft, timelineCenter } from './timelineLayout.js';

const TYPES = {
  task: ['Tasks', ClipboardList, 'task'],
  goal: ['Goals', Target, 'goal'],
  risk: ['Risks', TriangleAlert, 'risk'],
  adr: ['ADRs', BookOpen, 'adr'],
  guidance: ['Guidance', Compass, 'guidance'],
  constraint: ['Constraints', Shield, 'constraint'],
  observation: ['Observations', Eye, 'observation'],
  commit: ['Commits', GitCommitHorizontal, 'commit'],
  pull_request: ['Pull requests', GitPullRequest, 'pull'],
  index: ['Index updates', Archive, 'index'],
  deployment: ['Deployments', Rocket, 'deployment'],
  test_run: ['Test runs', FlaskConical, 'test'],
  test_check: ['Reported checks', ClipboardList, 'check'],
  evaluation: ['Evaluations', Gauge, 'evaluation'],
  repository: ['Repositories', HardDrive, 'repository'],
  domain_concept: ['Domain concepts', Shapes, 'concept'],
  service: ['Services', Server, 'service'],
  module: ['Modules', Folder, 'module'],
  class: ['Classes', Box, 'class'],
  function: ['Functions', Braces, 'function'],
  source_file: ['Source files', FileCode, 'source'],
  api_endpoint: ['API endpoints', Route, 'endpoint'],
  database_collection: ['Database collections', Database, 'database'],
  test_suite: ['Test suites', Code, 'suite'],
};
const NO_CODE = [];
const GROUPS = {
  Work: ['task', 'goal', 'risk'],
  Knowledge: ['guidance', 'observation'],
  Architecture: ['adr', 'constraint', 'repository', 'domain_concept', 'service', 'module',
    'class', 'function', 'source_file', 'api_endpoint', 'database_collection', 'test_suite'],
  Engineering: ['commit', 'pull_request', 'index', 'deployment'],
  Verification: ['test_run', 'test_check', 'evaluation'],
};
const ALL_TYPES = Object.keys(TYPES);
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
            const [label, Icon, color] = TYPES[kind];
            return <label key={kind}>
              <input type="checkbox" checked={selected.includes(kind)}
                onChange={(event) => toggle([kind], event.target.checked)} />
              <Icon size={15} className={`timeline-color-${color}`} aria-hidden="true" /> {label}
            </label>;
          })}
        </fieldset>;
      })}
    </div>
  </details>;
}

function TimelineKey({ counts, selected }) {
  return <section className="timeline-key" aria-label="Timeline key">
    <strong>Key</strong> <span className="muted">Events in selected dates</span>
    <ul>{ALL_TYPES.map((kind) => {
      const [label, Icon, color] = TYPES[kind];
      return <li key={kind} data-filtered={!selected.includes(kind) || undefined}>
        <span className={`timeline-key-icon timeline-color-${color}`}><Icon size={14} aria-hidden="true" /></span>
        {label} <strong>{counts ? counts[kind] ?? 0 : '—'}</strong>
      </li>;
    })}</ul>
  </section>;
}

const CODE_ACTIONS = { created: 'Created', changed: 'Changed', deleted: 'Deleted', indexed: 'Indexed', linked: 'Linked' };

function CodeTimeline({ tracks, layout, navigate }) {
  const [limit, setLimit] = useState(8);
  const [selection, setSelection] = useState(null);
  return <section className="timeline-code" aria-label="Code timeline" style={{ width: layout.width }}>
    <header>
      <strong>Code timeline</strong>
      <span className="timeline-code-key"><i data-action="created" /> Created <i data-action="changed" />
        {' '}Changed <i data-action="deleted" /> Deleted <i data-action="indexed" /> Indexed / linked</span>
      {tracks.length > 0 && <span className="muted">{tracks.length} files</span>}
      {tracks.length > limit && <button type="button" className="button outlined" onClick={() => setLimit(limit + 20)}>
        Show more files
      </button>}
    </header>
    {!tracks.length && <p className="muted">No dated code activity in this period.</p>}
    {tracks.slice(0, limit).map((file) => {
      const x = (event) => layout.position(Date.parse(event.timestamp));
      const markerGroups = new Map();
      for (const event of file.events) {
        const slot = Math.round(x(event) / 22);
        if (!markerGroups.has(slot)) markerGroups.set(slot, []);
        markerGroups.get(slot).push(event);
      }
      return <div key={JSON.stringify([file.repository_key, file.path])} className="timeline-code-file"
        aria-label={file.path}>
        <div className="timeline-code-label" title={`${file.repository}/${file.path}`}>{file.path}</div>
        {codeLifetimes(file.events).map(([first, last]) => <div key={first.key}
          className="timeline-code-line" style={{ left: x(first), width: x(last) - x(first) }} />)}
        {[...markerGroups.values()].map((events) => {
          const active = selection?.file === file && selection.events[0] === events[0];
          const title = events.length > 1 ? `${events.length} events for ${file.path}`
            : `${CODE_ACTIONS[events[0].action]} ${file.path} on ${dateFormat.format(new Date(events[0].timestamp))}`;
          return <button type="button" key={events[0].key + events[0].action} className="timeline-code-point"
            style={{ left: x(events[0]) }} data-action={events.at(-1).action}
            aria-label={title} title={title} aria-pressed={active}
            onClick={() => setSelection(active ? null : { file, events })}>
            {events.length > 1 ? events.length : <span aria-hidden="true" />}
          </button>;
        })}
        {selection?.file === file && <ul className="timeline-code-events">
          {selection.events.map((event) => <li key={event.key + event.action}>
            <PreviewLink destination="entities" entityKey={event.key} navigate={navigate}>
              {CODE_ACTIONS[event.action]}
            </PreviewLink>
            {' · '}{dateFormat.format(new Date(event.timestamp))}
            {event.revision && ` · ${event.revision.slice(0, 12)}`}{event.branch && ` · ${event.branch}`}
          </li>)}
        </ul>}
      </div>;
    })}
  </section>;
}

function testingRoute(projectKey, runId) {
  const query = new URLSearchParams({ tab: 'Testing', run: runId });
  return `/projects/${encodeURIComponent(projectKey)}?${query}`;
}

function TestHealth({ latest, health, reported, projectKey, navigate }) {
  const label = { green: 'Healthy', yellow: 'Warnings', red: 'Failing', unknown: 'Health unknown' }[health];
  const route = latest && testingRoute(projectKey, latest.run_id);
  const reportCounts = reported && reported.checks.reduce((counts, check) => ({
    ...counts, [check.result]: (counts[check.result] ?? 0) + 1,
  }), {});
  const reportHealth = reportCounts?.failed ? 'red' : reportCounts?.blocked || reportCounts?.skipped
    ? 'yellow' : reportCounts?.passed ? 'green' : 'unknown';
  return <section className="timeline-health" aria-label="Latest test result in the selected period">
    <strong>Latest test result</strong>
    {latest ? <>
      <span className="timeline-health-status" data-health={health}>{label}</span>
      <a href={route} onClick={(event) => navigate(event, route)}>
        {dateFormat.format(new Date(latest.finished_at))}
      </a>
      <dl>
        <div title="Tests reported by this run, including skipped tests"><dt>Available</dt><dd>{latest.passed + latest.failed + latest.skipped}</dd></div>
        <div><dt>Run</dt><dd>{latest.passed + latest.failed}</dd></div>
        <div><dt>Passed</dt><dd>{latest.passed}</dd></div>
        <div><dt>Failed</dt><dd>{latest.failed}</dd></div>
      </dl>
    </> : <span className="muted">No imported test run in this period.</span>}
    {reported && <div className="timeline-reported-checks">
      <strong>Latest reported checks</strong>
      <span className="timeline-health-status" data-health={reportHealth}>{label[reportHealth]}</span>
      <PreviewLink destination="entities" entityKey={reported.key} navigate={navigate}>
        {dateFormat.format(new Date(reported.timestamp))}
      </PreviewLink>
      <span>{reportCounts.passed ?? 0} passed · {reportCounts.failed ?? 0} failed
        {!!reportCounts.skipped && ` · ${reportCounts.skipped} skipped`}
        {!!reportCounts.blocked && ` · ${reportCounts.blocked} blocked`}
      </span>
    </div>}
  </section>;
}

function EntryDetails({ marker, projectKey, navigate, close, anchor, trace }) {
  const [label, Icon, color] = TYPES[marker.kind];
  return <section className="timeline-entry-detail" aria-label="Timeline event details">
    <div className="timeline-detail-header">
      <h3><Icon size={18} className={`timeline-color-${color}`} aria-hidden="true" /> {label}</h3>
      <button type="button" className="button outlined" onClick={close}>Close details</button>
    </div>
    <ul>{marker.entries.map((entry) => {
      const route = entry.run_id ? testingRoute(projectKey, entry.run_id) : entry.destination && !entry.key
        ? `/projects/${encodeURIComponent(projectKey)}?tab=${encodeURIComponent(entry.destination)}` : null;
      return <li key={entry.id}>
        {entry.key ? <PreviewLink destination={entry.destination} entityKey={entry.key} navigate={navigate}>{entry.title}</PreviewLink>
          : route ? <a href={route} onClick={(event) => navigate(event, route)}>{entry.title}</a> : <strong>{entry.title}</strong>}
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
  const visibleConnections = connections?.anchor === anchor && connections?.filter === filter ? connections : null;
  const entries = useMemo(() => {
    const combined = new Map(page.entries.map((entry) => [entry.id, entry]));
    for (const entry of visibleConnections?.entries ?? []) {
      if (selected.includes(entry.kind)) combined.set(entry.id, entry);
    }
    return [...combined.values()];
  }, [page.entries, selected, visibleConnections]);
  const zoomAnchor = zoom.filter === filter ? zoom.anchor : null;
  const code = page.filter === filter ? page.code ?? NO_CODE : NO_CODE;
  const layout = useMemo(() => layoutTimeline(entries, viewport, zoom.scale, zoomAnchor, code),
    [entries, viewport, zoom.scale, zoomAnchor, code]);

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
          testResult: replace ? result.test_result : current.testResult,
          testHealth: replace ? result.test_health : current.testHealth,
          checkReport: replace ? result.check_report : current.checkReport,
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

  function selectMarker(item) {
    const opening = selectedMarker !== item.id;
    setSelectedMarker(opening ? item.id : null);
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
    scroller.current.scrollTo({ left: item.left - viewport / 2 });
    setSelectedMarker(item.id);
  }

  const marker = layout.markers.find((item) => item.id === selectedMarker);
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
    <div ref={scroller} className="timeline-scroll" tabIndex={0} aria-label="Scrollable timeline"
      onScroll={(event) => {
        scrollPosition.current = event.currentTarget.scrollLeft;
        maybeLoadOlder();
      }}>
      <div className="timeline-canvas" style={{ width: layout.width, height: Math.max(102, 54 + layout.lanes * 38) }}>
        {layout.ticks.map(({ time, left }) => <div key={time} className="timeline-tick" style={{ left }}>
          <time dateTime={new Date(time).toISOString().slice(0, 10)} title={new Date(time).toISOString().slice(0, 10)}>
            {(zoom.scale === 'month' ? monthFormat : tickFormat).format(new Date(time))}
          </time>
        </div>)}
        {origin && related.length > 0 && <svg className="timeline-connections" aria-hidden="true">
          {related.map((item) => {
            const y1 = 56 + origin.lane * 38;
            const y2 = 56 + item.lane * 38;
            return <path key={item.id}
              d={`M ${origin.left} ${y1} Q ${(origin.left + item.left) / 2} ${Math.min(y1, y2) - 38} ${item.left} ${y2}`} />;
          })}
        </svg>}
        {layout.markers.map((item) => {
          const [label, Icon, color] = TYPES[item.kind];
          const title = item.entries.length === 1 ? item.entries[0].title : `${item.entries.length} ${label.toLowerCase()}`;
          return <button key={item.id} type="button"
            className={`timeline-point timeline-color-${color}`}
            data-connection={item === origin ? 'origin' : relatedMarkers.has(item.id) ? 'related' : undefined} style={{ left: item.left, top: 42 + item.lane * 38 }}
            aria-label={`${label}: ${title}${relatedMarkers.has(item.id) ? ' (related)' : ''}`} title={title} aria-pressed={selectedMarker === item.id}
            onClick={() => selectMarker(item)}>
            <Icon size={17} aria-hidden="true" />
            {item.entries.length > 1 && <span aria-hidden="true">{item.entries.length}</span>}
          </button>;
        })}
      </div>
      <CodeTimeline tracks={code} layout={layout} navigate={navigate} />
    </div>
    <TimelineKey counts={page.counts} selected={selected} />
    {!invalidDates && page.filter === filter && (!page.loading || page.testResult) &&
      <TestHealth latest={page.testResult} health={page.testHealth} reported={page.checkReport} projectKey={projectKey} navigate={navigate} />}
    <ArchitectureInventory entities={entities} selected={selected} navigate={navigate} />
    {page.loading && <p className="muted" role="status">Loading activity…</p>}
    {!page.loading && !page.error && !invalidDates && !page.entries.length &&
      <p className="muted">{selected.length ? 'No dated activity matches these filters.' : 'Select object types.'}</p>}
    {marker && <EntryDetails marker={marker} projectKey={projectKey} navigate={navigate}
      close={() => setSelectedMarker(null)} anchor={anchor} trace={trace} />}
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
  </section>;
}
