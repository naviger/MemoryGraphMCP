import {
  Archive, BookOpen, ClipboardList, Compass, Eye, FlaskConical, Gauge, GitCommitHorizontal,
  GitPullRequest, Rocket, Shield, Target, TriangleAlert,
} from 'lucide-react';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { reviewRequest } from './api.js';
import { PreviewLink } from './RecordInspector.jsx';
import { layoutTimeline, preservedScrollLeft, timelineCenter } from './timelineLayout.js';

const TYPES = {
  task: ['Tasks', ClipboardList, 'task'],
  goal: ['Goals', Target, 'goal'],
  risk: ['Risks', TriangleAlert, 'risk'],
  adr: ['Decisions', BookOpen, 'adr'],
  guidance: ['Guidance', Compass, 'guidance'],
  constraint: ['Constraints', Shield, 'constraint'],
  observation: ['Observations', Eye, 'observation'],
  commit: ['Commits', GitCommitHorizontal, 'commit'],
  pull_request: ['Pull requests', GitPullRequest, 'pull'],
  index: ['Index updates', Archive, 'index'],
  deployment: ['Deployments', Rocket, 'deployment'],
  test_run: ['Test runs', FlaskConical, 'test'],
  evaluation: ['Evaluations', Gauge, 'evaluation'],
};
const GROUPS = {
  Work: ['task', 'goal', 'risk'],
  Knowledge: ['adr', 'guidance', 'constraint', 'observation'],
  Engineering: ['commit', 'pull_request', 'index', 'deployment'],
  Verification: ['test_run', 'evaluation'],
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

function TimelineKey() {
  return <details className="timeline-type-picker">
    <summary className="button outlined">Key</summary>
    <div className="timeline-type-options timeline-key">
      {Object.entries(GROUPS).map(([group, kinds]) => <div key={group}>
        <strong>{group}</strong>
        <ul>{kinds.map((kind) => {
          const [label, Icon, color] = TYPES[kind];
          return <li key={kind}>
            <span className={`timeline-key-icon timeline-color-${color}`}><Icon size={14} aria-hidden="true" /></span>
            {label}
          </li>;
        })}</ul>
      </div>)}
    </div>
  </details>;
}

function EntryDetails({ marker, projectKey, navigate, close }) {
  const [label, Icon, color] = TYPES[marker.kind];
  return <section className="timeline-entry-detail" aria-label="Timeline event details">
    <div className="timeline-detail-header">
      <h3><Icon size={18} className={`timeline-color-${color}`} aria-hidden="true" /> {label}</h3>
      <button type="button" className="button outlined" onClick={close}>Close details</button>
    </div>
    <ul>{marker.entries.map((entry) => {
      const route = entry.destination && !entry.key
        ? `/projects/${encodeURIComponent(projectKey)}?tab=${encodeURIComponent(entry.destination)}` : null;
      return <li key={entry.id}>
        {entry.key ? <PreviewLink destination={entry.destination} entityKey={entry.key} navigate={navigate}>{entry.title}</PreviewLink>
          : route ? <a href={route} onClick={(event) => navigate(event, route)}>{entry.title}</a> : <strong>{entry.title}</strong>}
        <div className="muted">{entry.action} · <time dateTime={entry.timestamp}>
          {entry.kind === 'adr' ? tickFormat.format(new Date(entry.timestamp)) : dateFormat.format(new Date(entry.timestamp))}
        </time> · {entry.basis}{entry.source && ` · ${entry.source}`}</div>
      </li>;
    })}</ul>
  </section>;
}

export function ProjectTimeline({ projectKey, token, navigate, onUnauthorized }) {
  const [selected, setSelected] = useState(ALL_TYPES);
  const [start, setStart] = useState('');
  const [end, setEnd] = useState('');
  const [zoom, setZoom] = useState({ scale: 'day', anchor: null });
  const [viewport, setViewport] = useState(0);
  const [page, setPage] = useState({ entries: [], next_offset: null, filter: '', loading: true });
  const [selectedMarker, setSelectedMarker] = useState(null);
  const scroller = useRef(null);
  const scrollPosition = useRef(0);
  const previousLayout = useRef(null);
  const request = useRef(null);
  const fetching = useRef(false);
  const invalidDates = Boolean(start && end && start > end);
  const filter = JSON.stringify([selected, start, end]);
  const zoomAnchor = zoom.filter === filter ? zoom.anchor : null;
  const layout = useMemo(() => layoutTimeline(page.entries, viewport, zoom.scale, zoomAnchor),
    [page.entries, viewport, zoom.scale, zoomAnchor]);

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
    if (selected.length !== ALL_TYPES.length) selected.forEach((kind) => params.append('kinds', kind));
    if (start) params.set('start', start);
    if (end) params.set('end', end);
    if (!replace) setPage((current) => ({ ...current, loading: true }));
    reviewRequest(`/projects/${encodeURIComponent(projectKey)}/timeline?${params}`, { token, signal: controller.signal })
      .then((result) => {
        if (controller.signal.aborted) return;
        setPage((current) => ({
          entries: replace ? result.entries : [...new Map(
            [...current.entries, ...result.entries].map((entry) => [entry.id, entry]),
          ).values()],
          next_offset: result.next_offset, loading: false, filter,
        }));
      }).catch((error) => {
        if (controller.signal.aborted) return;
        if (error.status === 401) onUnauthorized();
        else setPage((current) => ({ ...current, error: error.message, loading: false }));
      }).finally(() => { if (!controller.signal.aborted) fetching.current = false; });
  }

  useEffect(() => {
    setSelectedMarker(null);
    previousLayout.current = null;
    const controller = new AbortController();
    request.current = controller;
    fetching.current = false;
    const enabled = selected.length > 0 && !invalidDates;
    setPage({ entries: [], next_offset: null, filter, loading: enabled });
    if (enabled) fetchPage(0, controller, true);
    return () => controller.abort();
  }, [filter, projectKey, token, onUnauthorized]); // filter contains selected types and both dates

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

  const marker = layout.markers.find((item) => item.id === selectedMarker);
  return <section className="detail project-timeline" aria-label="Project timeline">
    <div className="timeline-controls">
      <div className="timeline-zoom" role="group" aria-label="Timeline zoom">
        {ZOOM_LEVELS.map((scale) => <button key={scale} type="button" className="button outlined"
          aria-pressed={zoom.scale === scale} onClick={() => changeScale(scale)}>
          {scale}
        </button>)}
      </div>
      <TimelineKey />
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
        {layout.markers.map((item) => {
          const [label, Icon, color] = TYPES[item.kind];
          const title = item.entries.length === 1 ? item.entries[0].title : `${item.entries.length} ${label.toLowerCase()}`;
          return <button key={item.id} type="button"
            className={`timeline-point timeline-color-${color}`} style={{ left: item.left, top: 42 + item.lane * 38 }}
            aria-label={`${label}: ${title}`} title={title} aria-pressed={selectedMarker === item.id}
            onClick={() => setSelectedMarker(selectedMarker === item.id ? null : item.id)}>
            <Icon size={17} aria-hidden="true" />
            {item.entries.length > 1 && <span aria-hidden="true">{item.entries.length}</span>}
          </button>;
        })}
      </div>
    </div>
    {page.loading && <p className="muted" role="status">Loading activity…</p>}
    {!page.loading && !page.error && !invalidDates && !page.entries.length &&
      <p className="muted">{selected.length ? 'No dated activity matches these filters.' : 'Select object types.'}</p>}
    {marker && <EntryDetails marker={marker} projectKey={projectKey} navigate={navigate} close={() => setSelectedMarker(null)} />}
  </section>;
}
