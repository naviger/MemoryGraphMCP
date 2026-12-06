export const githubChangeKey = (change) => `${change.kind}:${change.ref}`;

export function buildFileTimeline(events, details) {
  const byPath = new Map();
  const files = [];
  for (const change of events) {
    const changedFiles = details[githubChangeKey(change)]?.files ?? [];
    for (const file of changedFiles) {
      const oldPath = file.previous_path ?? file.path;
      let track = byPath.get(oldPath);
      if (!track) {
        track = { path: file.path, aliases: [], events: [] };
        files.push(track);
      }
      if (oldPath !== file.path) {
        byPath.delete(oldPath);
        if (!track.aliases.includes(oldPath)) track.aliases.push(oldPath);
      }
      track.path = file.path;
      track.events.push({ change, file, changedFiles });
      byPath.set(file.path, track);
      if (file.status === 'removed') byPath.delete(file.path);
    }
  }
  return files.sort((a, b) => Date.parse(b.events.at(-1).change.timestamp) - Date.parse(a.events.at(-1).change.timestamp)
    || b.events.length - a.events.length || a.path.localeCompare(b.path));
}
