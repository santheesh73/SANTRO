import { useCallback, useEffect, useMemo, useState } from "react";
import { createCoreClient } from "../../api/client";
import { useConnection } from "../../stores/connection";
import type { components } from "../../api/schema";

type Fact = components["schemas"]["Fact"];
type Kind = "all" | "profile" | "semantic";

export function MemoryPage({ token }: { token: string | null }) {
  const online = useConnection((state) => state.phase === "online");
  const client = useMemo(() => createCoreClient(() => token), [token]);
  const [facts, setFacts] = useState<Fact[]>([]);
  const [kind, setKind] = useState<Kind>("all");
  const [query, setQuery] = useState("");
  const [cursor, setCursor] = useState<string | null>(null);
  const [key, setKey] = useState("");
  const [content, setContent] = useState("");
  const [newKind, setNewKind] = useState<"profile" | "semantic">("semantic");
  const [problem, setProblem] = useState("");

  const load = useCallback(
    async (append = false, next = "") => {
      if (!online) return;
      const { data, error } = await client.GET("/api/v1/memory/facts", {
        params: {
          query: {
            kind: kind === "all" ? undefined : kind,
            q: query || undefined,
            limit: 50,
            cursor: next || undefined,
          },
        },
      });
      if (error) return setProblem(error.error.message);
      setFacts((current) => (append ? [...current, ...data.items] : data.items));
      setCursor(data.next_cursor ?? null);
    },
    [client, kind, online, query],
  );

  useEffect(() => {
    void load();
  }, [load]);
  useEffect(() => {
    function onMemory(event: Event) {
      const detail = (event as CustomEvent<{ op: string; fact: Fact }>).detail;
      if (!detail?.fact) return;
      setFacts((current) =>
        detail.op === "deleted"
          ? current.filter((fact) => fact.id !== detail.fact.id)
          : [detail.fact, ...current.filter((fact) => fact.id !== detail.fact.id)],
      );
    }
    window.addEventListener("santro:memory.updated", onMemory);
    return () => window.removeEventListener("santro:memory.updated", onMemory);
  }, []);

  async function addFact(event: React.FormEvent) {
    event.preventDefault();
    const { data, error } = await client.POST("/api/v1/memory/facts", {
      body: { kind: newKind, key: key.trim() || null, content: content.trim() },
    });
    if (error) return setProblem(error.error.message);
    setFacts((current) => [data, ...current]);
    setKey("");
    setContent("");
    setProblem("");
  }

  async function editFact(fact: Fact) {
    const next = window.prompt("Edit memory fact", fact.content);
    if (!next?.trim() || next === fact.content) return;
    const { data, error } = await client.PATCH("/api/v1/memory/facts/{fact_id}", {
      params: { path: { fact_id: fact.id } },
      body: { content: next.trim() },
    });
    if (error) return setProblem(error.error.message);
    setFacts((current) => current.map((item) => (item.id === data.id ? data : item)));
  }

  async function removeFact(fact: Fact) {
    if (!window.confirm("Delete this memory fact?")) return;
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
          <p>Facts Santro has saved about you and your work.</p>
        </div>
      </header>
      <form className="memory-create" onSubmit={(event) => void addFact(event)}>
        <h2>Add a fact</h2>
        <div className="memory-form-row">
          <select
            aria-label="Fact kind"
            value={newKind}
            onChange={(event) => setNewKind(event.target.value as typeof newKind)}
          >
            <option value="semantic">Semantic</option>
            <option value="profile">Profile</option>
          </select>
          <input
            aria-label="Fact key"
            placeholder="Key (optional)"
            value={key}
            onChange={(event) => setKey(event.target.value)}
          />
          <input
            aria-label="Fact content"
            placeholder="Fact content"
            value={content}
            onChange={(event) => setContent(event.target.value)}
            required
          />
          <button className="primary-button" disabled={!online || !content.trim()}>
            Add fact
          </button>
        </div>
      </form>
      <div className="memory-toolbar">
        <select
          aria-label="Filter memory kind"
          value={kind}
          onChange={(event) => setKind(event.target.value as Kind)}
        >
          <option value="all">All kinds</option>
          <option value="profile">Profile</option>
          <option value="semantic">Semantic</option>
        </select>
        <input
          aria-label="Search memory"
          placeholder="Search facts…"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
        <button className="secondary-button" onClick={() => void load()}>
          Search
        </button>
      </div>
      {problem && (
        <p role="alert" className="chat-error">
          {problem}
        </p>
      )}
      <div className="fact-list">
        {facts.map((fact) => (
          <article className="fact-card" key={fact.id}>
            <div className="fact-meta">
              <span className="route-badge">{fact.kind}</span>
              {fact.key && <b>{fact.key}</b>}
              <small>
                {fact.source} · {new Date(fact.updated_at).toLocaleString()}
              </small>
            </div>
            <p>{fact.content}</p>
            <div className="fact-actions">
              <button className="secondary-button" onClick={() => void editFact(fact)}>
                Edit
              </button>
              <button className="secondary-button" onClick={() => void removeFact(fact)}>
                Delete
              </button>
            </div>
          </article>
        ))}
      </div>
      {cursor && (
        <button className="secondary-button" onClick={() => void load(true, cursor)}>
          Load more
        </button>
      )}
      {!facts.length && online && <p className="session-empty">No matching facts found.</p>}
    </section>
  );
}
