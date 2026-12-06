import { useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

export function TimelineItemPreview({ trigger, title, summary, onClose, children }) {
  const [modal, setModal] = useState(false);
  const heading = useId();
  const panel = useRef(null);
  const closeButton = useRef(null);
  const dialog = useRef(null);
  const close = useRef(onClose);
  close.current = onClose;

  useLayoutEffect(() => {
    if (modal) {
      dialog.current.showModal();
      closeButton.current.focus();
      return;
    }
    const element = panel.current;
    function position() {
      const rect = trigger.getBoundingClientRect();
      const rail = trigger.closest('.timeline-scroll')?.getBoundingClientRect();
      const viewport = trigger.closest('.timeline-viewport')?.getBoundingClientRect();
      if (!trigger.isConnected || (rail && (rect.right <= rail.left || rect.left >= rail.right))
          || (viewport && (rect.bottom <= viewport.top || rect.top >= viewport.bottom))
          || rect.bottom < 0 || rect.top > window.innerHeight) {
        close.current();
        return;
      }
      const gap = 8;
      const width = element.offsetWidth;
      const height = element.offsetHeight;
      const below = rect.bottom + gap;
      const above = rect.top - height - gap;
      element.style.left = `${Math.max(gap, Math.min(rect.left, window.innerWidth - width - gap))}px`;
      element.style.top = `${Math.max(gap, below + height <= window.innerHeight ? below : above)}px`;
    }
    function dismiss(event) {
      if (!element.contains(event.target) && !trigger.contains(event.target)) close.current();
    }
    function escape(event) {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      trigger.focus({ preventScroll: true });
      close.current();
    }

    position();
    element.querySelector('button')?.focus({ preventScroll: true });
    const observer = new ResizeObserver(position);
    observer.observe(element);
    window.addEventListener('scroll', position, true);
    window.addEventListener('resize', position);
    document.addEventListener('pointerdown', dismiss);
    document.addEventListener('keydown', escape);
    return () => {
      observer.disconnect();
      window.removeEventListener('scroll', position, true);
      window.removeEventListener('resize', position);
      document.removeEventListener('pointerdown', dismiss);
      document.removeEventListener('keydown', escape);
    };
  }, [modal, trigger]);

  function finish() {
    trigger.focus({ preventScroll: true });
    close.current();
  }

  return createPortal(modal ? (
    <dialog className="timeline-object-modal" ref={dialog} aria-labelledby={heading} onClose={finish}>
      <header>
        <h2 id={heading}>{title}</h2>
        <button type="button" className="button outlined" ref={closeButton} onClick={() => dialog.current.close()}>Close</button>
      </header>
      {children}
    </dialog>
  ) : (
    <div className="timeline-object-preview" ref={panel} role="dialog" aria-label="Timeline item preview">
      <strong>{title}</strong>
      {summary}
      <button type="button" className="timeline-details-link" onClick={() => setModal(true)}>More details</button>
    </div>
  ), document.body);
}
