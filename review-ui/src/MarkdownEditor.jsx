import { useId, useRef, useState } from 'react';
import { tabDelimitedTable } from './markdownTable.js';

export function MarkdownEditor({ label, value, onChange, maxLength, required, disabled, rows = 7 }) {
  const id = useId();
  const input = useRef(null);
  const [message, setMessage] = useState('');

  function convert() {
    const field = input.current;
    const { selectionStart: start, selectionEnd: end } = field;
    const selected = value.slice(start, end);
    const formatted = tabDelimitedTable(selected);
    if (formatted === null) {
      setMessage('Select text with tabs between columns.');
      return;
    }
    const replacement = (selected.startsWith('\n') ? '\n' : '') + formatted +
      (selected.endsWith('\n') ? '\n' : '');
    const next = value.slice(0, start) + replacement + value.slice(end);
    if (maxLength && next.length > maxLength) {
      setMessage(`The table would exceed the ${maxLength}-character limit.`);
      return;
    }
    setMessage('Selection converted to a Markdown table.');
    onChange(next);
    requestAnimationFrame(() => {
      if (!field.isConnected) return;
      field.focus();
      field.setSelectionRange(start, start + replacement.length);
    });
  }

  return <div className="markdown-editor">
    <label htmlFor={id}>{label}</label>
    <textarea id={id} ref={input} value={value} rows={rows} maxLength={maxLength}
      required={required} disabled={disabled}
      onChange={(event) => { setMessage(''); onChange(event.target.value); }} />
    <div className="workspace-actions">
      <button type="button" className="button outlined" disabled={disabled} onClick={convert}>
        Convert selection to table
      </button>
      {message && <span role="status">{message}</span>}
    </div>
  </div>;
}
