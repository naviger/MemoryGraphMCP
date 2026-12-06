export function tabDelimitedTable(selection) {
  const lines = selection.replace(/\r\n?/g, '\n').split('\n');
  while (lines[0] === '') lines.shift();
  while (lines.at(-1) === '') lines.pop();
  if (!lines.some((line) => line.includes('\t'))) return null;
  const rows = lines.map((line) => line.split('\t'));
  const width = Math.max(...rows.map((row) => row.length));
  const format = (row) => '| ' + Array.from({ length: width }, (_, index) =>
    (row[index] ?? '').trim().replaceAll('\\', '\\\\').replaceAll('|', '\\|')).join(' | ') + ' |';
  return [format(rows[0]), format(Array(width).fill('---')), ...rows.slice(1).map(format)].join('\n');
}
