const DAY = 86400000;
const EDGE = 44;
const SCALES = {
  day: { days: 1, visible: 8, bucket: DAY / 4 },
  week: { days: 7, visible: 6, bucket: DAY },
  month: { days: 30, visible: 5, bucket: DAY * 7 },
};

function unitStart(timestamp, scale) {
  const date = new Date(timestamp);
  const day = Math.floor(timestamp / DAY) * DAY;
  if (scale === 'week') return day - ((date.getUTCDay() + 6) % 7) * DAY;
  if (scale === 'month') {
    date.setUTCDate(1);
    date.setUTCHours(0, 0, 0, 0);
    return date.getTime();
  }
  return day;
}

function advanceUnit(timestamp, scale, count) {
  if (scale !== 'month') return timestamp + DAY * SCALES[scale].days * count;
  const date = new Date(timestamp);
  date.setUTCMonth(date.getUTCMonth() + count);
  return date.getTime();
}

export function layoutTimeline(entries, viewport, scale = 'day', anchor = null, code = [], testDates = [], groupByKind = {}, historyEvents = []) {
  const { days, visible, bucket } = SCALES[scale];
  const edge = testDates.length ? 80 : EDGE;
  const pixelsPerMs = Math.max(90, (viewport - edge * 2) / visible) / (days * DAY);
  const times = entries.map((entry) => Date.parse(entry.timestamp));
  const allTimes = [
    ...times,
    ...code.flatMap((file) => file.events.map((event) => Date.parse(event.timestamp))),
    ...historyEvents.map((event) => Date.parse(event.timestamp)),
    ...testDates.map((date) => Date.parse(date + 'T12:00:00Z')),
  ];
  const earliest = allTimes.reduce((min, time) => Math.min(min, time), Infinity);
  const latest = allTimes.reduce((max, time) => Math.max(max, time), -Infinity);
  const first = unitStart(earliest, scale);
  const halfWindow = viewport / 2 / pixelsPerMs;
  const start = anchor === null ? first : Math.min(first, anchor - halfWindow);
  const end = anchor === null ? latest : Math.max(latest, anchor + halfWindow);
  const span = Number.isFinite(start) ? (end - start) * pixelsPerMs : 0;
  const inset = Math.max(edge, viewport - span - edge);
  const width = Math.ceil(Math.max(viewport, span + edge * 2));
  const x = (timestamp) => inset + (timestamp - start) * pixelsPerMs;
  const groups = new Map();
  entries.forEach((entry, index) => {
    const time = times[index];
    const id = `${Math.floor(time / bucket)}:${entry.kind}`;
    if (!groups.has(id)) groups.set(id, { id, kind: entry.kind, time, entries: [] });
    const group = groups.get(id);
    group.time = Math.min(group.time, time);
    group.entries.push(entry);
  });
  const lanesByGroup = new Map();
  const markers = [...groups.values()].sort((a, b) => a.time - b.time).map((marker) => {
    const left = x(marker.time);
    const group = groupByKind[marker.kind] ?? '';
    if (!lanesByGroup.has(group)) lanesByGroup.set(group, []);
    const lanes = lanesByGroup.get(group);
    const available = lanes.findIndex((far) => left - far >= 50);
    const lane = available < 0 ? lanes.length : available;
    lanes[lane] = left;
    return { ...marker, left, lane, group };
  });
  const ticks = [];
  const tickStart = unitStart(start, scale);
  const tickStride = Math.max(1, Math.ceil((end - tickStart) / (DAY * days) / 150));
  for (let time = tickStart; time <= end; time = advanceUnit(time, scale, tickStride)) {
    if (x(time) >= 0 && x(time) <= width - edge) ticks.push({ time, left: x(time) });
  }
  const groupLanes = Object.fromEntries([...lanesByGroup].map(([group, lanes]) => [group, lanes.length]));
  return { markers, ticks, lanes: groupLanes[''] ?? 0, groupLanes, width, start, inset, pixelsPerMs, viewport, position: x };
}

export function timelineCenter(layout, scrollLeft) {
  if (!Number.isFinite(layout.start)) return null;
  return layout.start + (scrollLeft + layout.viewport / 2 - layout.inset) / layout.pixelsPerMs;
}

export function preservedScrollLeft(previous, next, scrollLeft, anchor = null) {
  const time = anchor ?? (previous && timelineCenter(previous, scrollLeft));
  if (time == null || !Number.isFinite(next.start)) return next.width;
  return next.inset + (time - next.start) * next.pixelsPerMs - next.viewport / 2;
}

// A deleted path can be created again later. Keep the inactive interval blank.
export function codeLifetimes(events) {
  const segments = [];
  let first = null;
  let last = null;
  for (const event of events) {
    if (event.action === 'created' && last) {
      if (first !== last) segments.push([first, last]);
      first = null;
    }
    first ??= event;
    last = event;
    if (event.action === 'deleted') {
      if (first !== last) segments.push([first, last]);
      first = last = null;
    }
  }
  if (first && first !== last) segments.push([first, last]);
  return segments;
}
