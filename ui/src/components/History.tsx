import { STATUS } from "../format";
import type { HistoryItem } from "../types";

interface Props {
  items: HistoryItem[];
  activeId: string | null;
  onSelect: (id: string) => void;
  onNew: () => void;
  onClear: () => void;
}

export function History({ items, activeId, onSelect, onNew, onClear }: Props) {
  return (
    <aside className="sidebar">
      <button type="button" className="btn btn--primary btn--block" onClick={onNew}>
        + New question
      </button>
      <div className="sidebar__head">
        <span>Recent</span>
        {items.length > 0 && (
          <button type="button" className="linkish small" onClick={onClear}>
            Clear
          </button>
        )}
      </div>
      {items.length === 0 ? (
        <p className="muted small sidebar__empty">Your questions appear here.</p>
      ) : (
        <ul className="history">
          {items.map((h) => {
            const tone = h.error ? "bad" : h.answer ? STATUS[h.answer.status]?.tone ?? "neutral" : "neutral";
            return (
              <li key={h.id}>
                <button type="button" className={`history__item ${h.id === activeId ? "is-active" : ""}`} onClick={() => onSelect(h.id)}>
                  <span className={`dot dot--${tone}`} />
                  <span className="history__q">{h.question}</span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </aside>
  );
}
