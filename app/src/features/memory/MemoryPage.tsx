import { Pencil, Plus, Search, Trash2 } from "lucide-react";
import { SkeletonRows } from "../../components/ui/Skeleton";
import { useCallback, useEffect, useRef, useState } from "react";
import { useCoreClient } from "../../api/useCoreClient";
import type { components } from "../../api/schema";
import { ConfirmDialog } from "../../components/ui/ConfirmDialog";
import { useConnection } from "../../stores/connection";

type Fact = components["schemas"]["Fact"];
type KindFilter = "all" | Fact["kind"];
const PAGE = 50;
const SOURCE_LABEL: Record<Fact["source"], string> = {
  user: "you",
  memory_writer: "learned from chat",
  ingest: "from your files",
};

type FactEvent = { op: string; fact: Fact };

/** Apply one memory.updated event to a fact list (only facts that pass `keep` stay listed). */
export function applyFactEvent(
  facts: Fact[],
  { op, fact }: FactEvent,
  keep: (fact: Fact) => boolean,
): Fact[] {
  const rest = facts.filter((item) => item.id !== fact.id);
  if (op === "deleted" || !keep(fact)) return rest;
  const at = facts.findIndex((item) => item.id === fact.id);
  if (at < 0) return [fact, ...rest];
  const next = [...facts];
  next[at] = fact;
  return next;
}

/** `value` once it has stopped changing for `ms`. */
function useDebounced<T>(value: T, ms: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

function FactCard({
  fact,
  online,
  onSave,
  onDelete,
}: {
  fact: Fact;
  online: boolean;
  onSave: (fact: Fact, content: string, key: string | null) => Promise<boolean>;
  onDelete: (fact: Fact) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [content, setContent] = useState(fact.content);
  const [key, setKey] = useState(fact.key ?? "");

  useEffect(() => {
    if (!editing) {
      setContent(fact.content);
      setKey(fact.key ?? "");
    }
  }, [editing, fact]);

  return (
    <article className="fact-card" aria-label={`Fact: ${fact.content}`}>
      <div className="fact-meta">
        <span className="route-badge">{fact.kind}</span>
        {fact.key && !editing && <b>{fact.key}</b>}
        <small>
          {SOURCE_LABEL[fact.source]} · {new Date(fact.updated_at).toLocaleString()}
        </small>
      </div>
      {editing ? (
        <form
          className="fact-edit"
          onSubmit={(event) => {
            event.preventDefault();
            void onSave(fact, content.trim(), key.trim() || null).then(
              (ok) => ok && setEditing(false),
            );
          }}
          onKeyDown={(event) => event.key === "Escape" && setEditing(false)}
        >
          {fact.kind === "profile" && (
            <input aria-label="Edit key" value={key} onChange={(e) => setKey(e.target.value)} />
          )}
          <textarea
            aria-label="Edit fact"
            value={content}
            rows={2}
            autoFocus
            onChange={(event) => setContent(event.target.value)}
          />
          <div className="fact-actions">
            <button className="primary-button" disabled={!online || !content.trim()}>
              Save
            </button>
            <button type="button" className="secondary-button" onClick={() => setEditing(false)}>
              Cancel
            </button>
          </div>
        </form>
      ) : (
        <>
          <p>{fact.content}</p>
          <div className="fact-actions">
            <button
              className="secondary-button"
              aria-label={`Edit “${fact.content}”`}
              disabled={!online}
              onClick={() => setEditing(true)}
            >
              <Pencil size={14} /> Edit
            </button>
            <button
              className="secondary-button"
              aria-label={`Delete “${fact.content}”`}
              disabled={!online}
              onClick={() => onDelete(fact)}
            >
              <Trash2 size={14} /> Delete
            </button>
          </div>
        </>
      )}
    </article>
  );
}

export function MemoryPage() {
  const online = useConnection((state) => state.phase === "online");
  const client = useCoreClient();
  const [facts, setFacts] = useState<Fact[]>([]);
  const [loading, setLoading] = useState(false);
  const [kind, setKind] = useState<KindFilter>("all");
  const [search, setSearch] = useState("");
  const query = useDebounced(search.trim(), 300);
  const [cursor, setCursor] = useState<string | null>(null);
  const [newKind, setNewKind] = useState<Fact["kind"]>("semantic");
  const [newKey, setNewKey] = useState("");
  const [newContent, setNewContent] = useState("");
  const [pendingDelete, setPendingDelete] = useState<Fact | null>(null);
  const [problem, setProblem] = useState("");
  // Live events that arrive while a load is in flight are replayed on top of its result, so a
  // slow first load can't wipe out a fact added a moment later.
  const loadingSince = useRef<FactEvent[] | null>(null);

  const load = useCallback(
    async (after: string | null = null) => {
      if (!online) return;
      setLoading(true);
      const seen: FactEvent[] = [];
      loadingSince.current = seen;
      const { data, error } = await client.GET("/api/v1/memory/facts", {
        params: {
          query: {
            kind: kind === "all" ? undefined : kind,
            q: query || undefined,
            limit: PAGE,
            cursor: after ?? undefined,
          },
        },
      });
      setLoading(false);
      if (loadingSince.current === seen) loadingSince.current = null;
      if (error) return setProblem(error.error.message);
      setProblem("");
      setFacts((current) => {
        const base = after ? [...current, ...data.items] : data.items;
        return seen.reduce((list, event) => applyFactEvent(list, event, () => true), base);
      });
      setCursor(data.next_cursor ?? null);
    },
    [client, kind, online, query],
  );

  useEffect(() => {
    void load();
  }, [load]);

  const matches = useCallback(
    (fact: Fact) =>
      (kind === "all" || fact.kind === kind) &&
      (!query || `${fact.key ?? ""} ${fact.content}`.toLowerCase().includes(query.toLowerCase())),
    [kind, query],
  );

  useEffect(() => {
    function onMemory(event: Event) {
      const detail = (event as CustomEvent<FactEvent>).detail;
      if (!detail?.fact) return;
      const live = matches(detail.fact) ? detail : { op: "deleted", fact: detail.fact };
      loadingSince.current?.push(live);
      setFacts((current) => applyFactEvent(current, live, () => true));
    }
    window.addEventListener("santro:memory.updated", onMemory);
    return () => window.removeEventListener("santro:memory.updated", onMemory);
  }, [matches]);

  async function addFact(event: React.FormEvent) {
    event.preventDefault();
    const { data, error } = await client.POST("/api/v1/memory/facts", {
      body: {
        kind: newKind,
        key: newKind === "profile" ? newKey.trim() || null : null,
        content: newContent.trim(),
      },
    });
    if (error) return setProblem(error.error.message);
    setFacts((current) => [data, ...current.filter((fact) => fact.id !== data.id)]);
    setNewKey("");
    setNewContent("");
    setProblem("");
  }

  async function saveFact(fact: Fact, content: string, key: string | null): Promise<boolean> {
    const { data, error } = await client.PATCH("/api/v1/memory/facts/{fact_id}", {
      params: { path: { fact_id: fact.id } },
      body: fact.kind === "profile" ? { content, key } : { content },
    });
    if (error) {
      setProblem(error.error.message);
      return false;
    }
    setFacts((current) => current.map((item) => (item.id === data.id ? data : item)));
    return true;
  }

  async function confirmDelete() {
    const fact = pendingDelete;
    setPendingDelete(null);
    if (!fact) return;
    const { error } = await client.DELETE("/api/v1/memory/facts/{fact_id}", {
      params: { path: { fact_id: fact.id } },
    });
    if (error) return setProblem(error.error.message);
    setFacts((current) => current.filter((item) => item.id !== fact.id));
  }

  return (
    <section className="data-page">
      <header className="page-heading">
        <div>
          <h1>Memory</h1>
          <p>What Santro remembers about you. Edit or delete anything.</p>
        </div>
      </header>
      <form className="memory-create" onSubmit={(event) => void addFact(event)}>
        <h2>Add a fact</h2>
        <div className="memory-form-row">
          <select
            aria-label="Fact kind"
            value={newKind}
            onChange={(event) => setNewKind(event.target.value as Fact["kind"])}
          >
            <option value="semantic">Something to remember</option>
            <option value="profile">About me (profile)</option>
          </select>
          {newKind === "profile" && (
            <input
              aria-label="Fact key"
              placeholder="Key, e.g. preferred_editor"
              value={newKey}
              onChange={(event) => setNewKey(event.target.value)}
            />
          )}
          <input
            aria-label="Fact content"
            placeholder="e.g. My favourite editor is VS Code"
            value={newContent}
            onChange={(event) => setNewContent(event.target.value)}
            required
          />
          <button className="primary-button" disabled={!online || !newContent.trim()}>
            <Plus size={14} /> Add fact
          </button>
        </div>
      </form>
      <div className="memory-toolbar">
        <select
          aria-label="Filter memory kind"
          value={kind}
          onChange={(event) => setKind(event.target.value as KindFilter)}
        >
          <option value="all">All facts</option>
          <option value="profile">Profile</option>
          <option value="semantic">Semantic</option>
        </select>
        <div className="search-field">
          <Search size={15} aria-hidden />
          <input
            type="search"
            aria-label="Search memory"
            placeholder="Search facts…"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </div>
      </div>
      {problem && (
        <p role="alert" className="chat-error">
          {problem}
        </p>
      )}
      <section className="fact-list" aria-busy={loading} aria-label="Facts">
        {facts.map((fact) => (
          <FactCard
            key={fact.id}
            fact={fact}
            online={online}
            onSave={saveFact}
            onDelete={setPendingDelete}
          />
        ))}
      </section>
      {cursor && (
        <button className="secondary-button" disabled={loading} onClick={() => void load(cursor)}>
          Load more
        </button>
      )}
      {!facts.length && online && loading && <SkeletonRows label="Loading memories" />}
      {!facts.length && online && !loading && (
        <p className="session-empty">
          {query || kind !== "all" ? "No facts match." : "Nothing remembered yet."}
        </p>
      )}
      <ConfirmDialog
        open={pendingDelete !== null}
        title="Delete this fact?"
        confirmLabel="Delete"
        onConfirm={() => void confirmDelete()}
        onCancel={() => setPendingDelete(null)}
      >
        <p>Santro will forget: “{pendingDelete?.content}”</p>
      </ConfirmDialog>
    </section>
  );
}
