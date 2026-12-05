const DAY = 86400000;
const BUCKET = DAY / 4;
const DAY_WIDTH = 98;
const EDGE = 44;
const dayStart = (timestamp) => Math.floor(timestamp / DAY) * DAY;

export function layoutTimeline(entries, viewport) {
  const times = entries.map((entry) => Date.parse(entry.timestamp));
  const start = dayStart(times.reduce((min, time) => Math.min(min, time), Infinity));
  const end = times.reduce((max, time) => Math.max(max, time), -Infinity);
  const span = Number.isFinite(start) ? (end - start) / DAY * DAY_WIDTH : 0;
  const inset = Math.max(EDGE, viewport - span - EDGE);
  const width = Math.max(viewport, span + EDGE * 2);
  const x = (timestamp) => inset + (timestamp - start) / DAY * DAY_WIDTH;
  const groups = new Map();
  entries.forEach((entry, index) => {
    const time = times[index];
    const id = `${Math.floor(time / BUCKET)}:${entry.kind}`;
    if (!groups.has(id)) groups.set(id, { id, kind: entry.kind, time, entries: [] });
    const group = groups.get(id);
    group.time = Math.min(group.time, time);
    group.entries.push(entry);
  });
  const lanes = [];
  const markers = [...groups.values()].sort((a, b) => a.time - b.time).map((marker) => {
    const left = x(marker.time);
    const available = lanes.findIndex((far) => left - far >= 43);
    const lane = available < 0 ? lanes.length : available;
    lanes[lane] = left;
    return { ...marker, left, lane };
  });
  const ticks = [];
  const tickDays = Math.max(1, Math.ceil((end - start) / DAY / 150));
  for (let time = start; time <= end; time += DAY * tickDays) ticks.push({ time, left: x(time) });
  return { markers, ticks, lanes: lanes.length, width, start, inset };
}

export function preservedScrollLeft(previous, next, scrollLeft) {
  if (!previous || !Number.isFinite(previous.start) || !Number.isFinite(next.start)) return next.width;
  return scrollLeft + (previous.start - next.start) / DAY * DAY_WIDTH + next.inset - previous.inset;
}
