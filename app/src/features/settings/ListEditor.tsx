import { ArrowDown, ArrowUp, GripVertical, Plus, X } from "lucide-react";
import { useId, useState } from "react";

/** Edit a list of strings: add, remove and (when `ordered`) reorder by drag or by keyboard. */
export function ListEditor({
  label,
  value,
  onChange,
  ordered = false,
  placeholder,
}: {
  label: string;
  value: string[];
  onChange: (next: string[]) => void;
  ordered?: boolean;
  placeholder?: string;
}) {
  const [draft, setDraft] = useState("");
  const [dragging, setDragging] = useState<number | null>(null);
  const inputId = useId();

  function add() {
    const item = draft.trim();
    if (!item || value.includes(item)) return;
    onChange([...value, item]);
    setDraft("");
  }

  function move(from: number, to: number) {
    if (to < 0 || to >= value.length || from === to) return;
    const next = [...value];
    const [item] = next.splice(from, 1);
    if (item === undefined) return;
    next.splice(to, 0, item);
    onChange(next);
  }

  return (
    <div className="list-editor" role="group" aria-label={label}>
      <ul className={ordered ? "list-items ordered" : "list-items"}>
        {value.map((item, index) => (
          <li
            key={item}
            draggable={ordered}
            data-dragging={dragging === index || undefined}
            onDragStart={() => setDragging(index)}
            onDragOver={(event) => ordered && event.preventDefault()}
            onDrop={() => {
              if (dragging !== null) move(dragging, index);
              setDragging(null);
            }}
            onDragEnd={() => setDragging(null)}
          >
            {ordered && <GripVertical size={14} aria-hidden className="list-grip" />}
            <span>{item}</span>
            {ordered && (
              <>
                <button
                  type="button"
                  className="icon-button"
                  aria-label={`Move ${item} up`}
                  disabled={index === 0}
                  onClick={() => move(index, index - 1)}
                >
                  <ArrowUp size={14} />
                </button>
                <button
                  type="button"
                  className="icon-button"
                  aria-label={`Move ${item} down`}
                  disabled={index === value.length - 1}
                  onClick={() => move(index, index + 1)}
                >
                  <ArrowDown size={14} />
                </button>
              </>
            )}
            <button
              type="button"
              className="icon-button"
              aria-label={`Remove ${item}`}
              onClick={() => onChange(value.filter((_, at) => at !== index))}
            >
              <X size={14} />
            </button>
          </li>
        ))}
        {!value.length && <li className="list-empty">None yet</li>}
      </ul>
      <div className="list-add">
        <label htmlFor={inputId} className="sr-only">
          Add to {label}
        </label>
        <input
          id={inputId}
          value={draft}
          placeholder={placeholder ?? "Add…"}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.preventDefault();
              add();
            }
          }}
        />
        <button
          type="button"
          className="secondary-button"
          aria-label={`Add to ${label}`}
          disabled={!draft.trim()}
          onClick={add}
        >
          <Plus size={14} /> Add
        </button>
      </div>
    </div>
  );
}
