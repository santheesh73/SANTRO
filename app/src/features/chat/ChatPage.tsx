import { useQueryClient } from "@tanstack/react-query";
import { Bot, LoaderCircle, MessageSquarePlus, Pencil, Send, Trash2, User } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { SkeletonRows } from "../../components/ui/Skeleton";
import type { FormEvent, KeyboardEvent } from "react";
import { useLocation } from "react-router";
import { Fragment } from "react";
import { useCoreClient } from "../../api/useCoreClient";
import { useConnection } from "../../stores/connection";
import { useRuns } from "../../stores/runs";

/** What a request ends with when the core goes away before it answers. */
const LOST = { error: { message: "The connection to Santro was lost. Reconnecting…" } };
const routes = ["auto", "fast", "agent", "cloud"] as const;
type RouteChoice = (typeof routes)[number];

function InlineMarkdown({ text }: { text: string }) {
  const parts = text.split(/(`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*)/g);
  return (
    <>
      {parts.map((part, index) => {
        if (part.startsWith("`") && part.endsWith("`"))
          return <code key={index}>{part.slice(1, -1)}</code>;
        if (part.startsWith("**") && part.endsWith("**"))
          return <strong key={index}>{part.slice(2, -2)}</strong>;
        if (part.startsWith("*") && part.endsWith("*"))
          return <em key={index}>{part.slice(1, -1)}</em>;
        return <Fragment key={index}>{part}</Fragment>;
      })}
    </>
  );
}

function MarkdownText({ text }: { text: string }) {
  const blocks = text.split(/```([^\n]*)\n([\s\S]*?)```/g);
  return (
    <div className="markdown-content">
      {blocks.map((block, index) => {
        if (index % 3 === 1) return null;
        if (index % 3 === 2) {
          const code = block.replace(/\n$/, "");
          return (
            <div className="code-block" key={index}>
              <div className="code-block-header">
                <span>{blocks[index - 1] || "code"}</span>
                <button type="button" onClick={() => void navigator.clipboard.writeText(code)}>
                  Copy
                </button>
              </div>
              <pre>
                <code>{code}</code>
              </pre>
            </div>
          );
        }
        return block.split("\n").map((line, lineIndex) =>
          line.trim() ? (
            <p key={`${index}-${lineIndex}`}>
              <InlineMarkdown text={line} />
            </p>
          ) : null,
        );
      })}
    </div>
  );
}

export function ChatPage() {
  const queryClient = useQueryClient();
  const location = useLocation();
  const online = useConnection((state) => state.phase === "online");
  const sessions = useRuns((state) => state.sessions);
  const selectedId = useRuns((state) => state.selectedSessionId);
  const messages = useRuns((state) => state.messages);
  const runs = useRuns((state) => state.runs);
  const sending = useRuns((state) => state.sending);
  const [draft, setDraft] = useState("");
  useEffect(() => {
    const state = location.state as { draft?: string } | null;
    if (state?.draft) setDraft(state.draft);
  }, [location.state]);
  const [route, setRoute] = useState<RouteChoice>("auto");
  const [problem, setProblem] = useState<string | null>(null);
  const [sessionCursor, setSessionCursor] = useState<string | null>(null);
  const [messageCursor, setMessageCursor] = useState<string | null>(null);
  const [sessionsLoaded, setSessionsLoaded] = useState(false);
  const [messagesLoading, setMessagesLoading] = useState(false);
  const scroll = useRef<HTMLDivElement>(null);
  const client = useCoreClient();
  const activeSession = sessions.find((session) => session.id === selectedId);
  const sessionRuns = Object.values(runs).filter((run) => run.sessionId === selectedId);
  const currentRun =
    [...sessionRuns].reverse().find((run) => run.status === "running") ?? sessionRuns.at(-1);

  const select = useCallback(
    async (id: string) => {
      const state = useRuns.getState();
      if (state.selectedSessionId === id && state.loaded) return;
      if (state.selectedSessionId !== id) state.selectSession(id);
      setProblem(null);
      setMessageCursor(null);
      setMessagesLoading(true);
      const { data, error } = await client
        .GET("/api/v1/sessions/{session_id}/messages", {
          params: { path: { session_id: id }, query: { limit: 100 } },
        })
        .catch(() => ({ data: undefined, error: LOST }));
      setMessagesLoading(false);
      if (error) {
        setProblem(error.error.message);
        return;
      }
      if (useRuns.getState().selectedSessionId === id) {
        useRuns.getState().setMessages(data.items);
        setMessageCursor(data.next_cursor ?? null);
        requestAnimationFrame(() => scroll.current?.scrollTo({ top: scroll.current.scrollHeight }));
      }
    },
    [client],
  );

  // "Open conversation" from Activity (or elsewhere) arrives as navigation state.
  useEffect(() => {
    const state = location.state as { sessionId?: string } | null;
    if (online && state?.sessionId) void select(state.sessionId);
  }, [location.state, online, select]);

  useEffect(() => {
    let cancelled = false;
    if (!online) return;
    void client
      .GET("/api/v1/sessions", { params: { query: { limit: 50 } } })
      .then(({ data, error }) => {
        if (cancelled) return;
        setSessionsLoaded(true);
        if (error) setProblem(`Couldn't load conversations: ${error.error.message}`);
        if (!data) return;
        setSessionCursor(data.next_cursor ?? null);
        const { sessions, selectedSessionId, sending, setSessions } = useRuns.getState();
        const listed = data.items.some((session) => session.id === selectedSessionId);
        const open = sessions.find((session) => session.id === selectedSessionId);
        // A conversation started while the list was loading isn't in it yet.
        setSessions(open && sending && !listed ? [open, ...data.items] : data.items);
        const keep = listed || sending || data.next_cursor;
        const next = (keep && selectedSessionId) || data.items[0]?.id;
        if (next) void select(next); // after a reconnect this loads the open conversation again
      })
      .catch(() => undefined); // offline again: the next connection loads the list
    return () => {
      cancelled = true;
    };
  }, [client, online, select]);

  async function createSession() {
    const { data, error } = await client.POST("/api/v1/sessions", {
      body: { title: "New conversation", channel: "app" },
    });
    if (error) {
      setProblem(error.error.message);
      return;
    }
    useRuns.getState().setSessions([data, ...useRuns.getState().sessions]);
    useRuns.getState().selectSession(data.id);
  }

  async function loadMoreSessions() {
    if (!sessionCursor) return;
    const { data, error } = await client.GET("/api/v1/sessions", {
      params: { query: { limit: 50, cursor: sessionCursor } },
    });
    if (error) return setProblem(error.error.message);
    useRuns.getState().setSessions([...useRuns.getState().sessions, ...data.items]);
    setSessionCursor(data.next_cursor ?? null);
  }

  async function renameSession() {
    if (!activeSession) return;
    const title = window.prompt("Conversation name", activeSession.title ?? "");
    if (!title?.trim()) return;
    const { data, error } = await client.PATCH("/api/v1/sessions/{session_id}", {
      params: { path: { session_id: activeSession.id } },
      body: { title: title.trim() },
    });
    if (error) return setProblem(error.error.message);
    useRuns.getState().setSessions(sessions.map((item) => (item.id === data.id ? data : item)));
  }

  async function deleteSession() {
    if (!activeSession || !window.confirm(`Delete “${activeSession.title}”?`)) return;
    const { error } = await client.DELETE("/api/v1/sessions/{session_id}", {
      params: { path: { session_id: activeSession.id } },
    });
    if (error) return setProblem(error.error.message);
    const rest = sessions.filter((item) => item.id !== activeSession.id);
    useRuns.getState().setSessions(rest);
    useRuns.getState().selectSession("");
    if (rest[0]) void select(rest[0].id);
  }

  async function loadOlderMessages() {
    if (!selectedId || !messageCursor) return;
    const { data, error } = await client.GET("/api/v1/sessions/{session_id}/messages", {
      params: { path: { session_id: selectedId }, query: { limit: 100, cursor: messageCursor } },
    });
    if (error) return setProblem(error.error.message);
    useRuns.getState().setMessages(data.items); // they go before the ones already shown
    setMessageCursor(data.next_cursor ?? null);
  }

  async function send(event: FormEvent) {
    event.preventDefault();
    const content = draft.trim();
    if (!content || sending || !online) return;
    setProblem(null);
    let session = activeSession;
    if (!session) {
      const result = await client.POST("/api/v1/sessions", {
        body: { title: content.slice(0, 48), channel: "app" },
      });
      if (result.error) {
        setProblem(result.error.error.message);
        return;
      }
      session = result.data;
      useRuns.getState().setSessions([session, ...useRuns.getState().sessions]);
      useRuns.getState().selectSession(session.id);
    }
    setDraft("");
    useRuns.getState().setSending(true);
    const result = await client
      .POST("/api/v1/sessions/{session_id}/messages", {
        params: { path: { session_id: session.id } },
        body: { content, mode: route },
      })
      .catch(() => ({ data: undefined, error: LOST }));
    if (result.error) {
      useRuns.getState().setSending(false);
      setDraft(content);
      setProblem(result.error.error.message);
      return;
    }
    useRuns.getState().addMessage(result.data.message);
    void queryClient.invalidateQueries({ queryKey: ["sessions"] });
    requestAnimationFrame(() =>
      scroll.current?.scrollTo({ top: scroll.current.scrollHeight, behavior: "smooth" }),
    );
  }

  async function cancel(runId: string) {
    const { error } = await client.POST("/api/v1/runs/{run_id}/cancel", {
      params: { path: { run_id: runId } },
    });
    if (error) setProblem(error.error.message);
  }

  function composerKey(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      event.currentTarget.form?.requestSubmit();
    }
  }

  useEffect(() => {
    scroll.current?.scrollTo({ top: scroll.current.scrollHeight });
  }, [messages]);

  return (
    <div className="chat-layout">
      <aside className="sessions-panel" aria-label="Conversations">
        <div className="sessions-heading">
          <h1>Chat</h1>
          <button
            className="icon-button"
            onClick={() => void createSession()}
            aria-label="New conversation"
            disabled={!online}
          >
            <MessageSquarePlus size={17} />
          </button>
        </div>
        {activeSession && (
          <div className="session-actions">
            <button
              className="icon-button"
              aria-label="Rename conversation"
              onClick={() => void renameSession()}
            >
              <Pencil size={15} />
            </button>
            <button
              className="icon-button"
              aria-label="Delete conversation"
              onClick={() => void deleteSession()}
            >
              <Trash2 size={15} />
            </button>
          </div>
        )}
        <div className="session-list">
          {sessions.map((session) => (
            <button
              key={session.id}
              className="session-item"
              data-selected={session.id === selectedId}
              onClick={() => void select(session.id)}
            >
              <span>{session.title || "New conversation"}</span>
              <small>{session.message_count} messages</small>
            </button>
          ))}
          {sessions.length === 0 && online && !sessionsLoaded && (
            <SkeletonRows label="Loading conversations" />
          )}
          {sessions.length === 0 && (sessionsLoaded || !online) && (
            <p className="session-empty">Your conversations will appear here.</p>
          )}
        </div>
        {sessionCursor && (
          <button className="secondary-button" onClick={() => void loadMoreSessions()}>
            Load more conversations
          </button>
        )}
      </aside>
      <section className="chat-main" aria-label="Conversation">
        <header className="chat-header">
          <div>
            <strong>{activeSession?.title ?? "New conversation"}</strong>
            <span>
              {activeSession
                ? activeSession.channel + " · " + activeSession.message_count + " messages"
                : "Start a conversation"}
            </span>
          </div>
          {currentRun && <span className="route-badge">{currentRun.route}</span>}
        </header>
        <div className="chat-columns">
          <div className="thread-column">
            <div className="message-list" ref={scroll} aria-live="polite" aria-label="Messages">
              {messageCursor && (
                <button className="secondary-button" onClick={() => void loadOlderMessages()}>
                  Load older messages
                </button>
              )}
              {messages.length === 0 && messagesLoading && (
                <SkeletonRows label="Loading messages" rows={4} />
              )}
              {messages.length === 0 && !messagesLoading && (
                <div className="chat-empty">
                  <Bot size={25} />
                  <p>What would you like to work on?</p>
                </div>
              )}
              {messages.map((message) => (
                <article className={"message message-" + message.role} key={message.id}>
                  <span className="message-avatar">
                    {message.role === "user" ? <User size={16} /> : <Bot size={16} />}
                  </span>
                  <div className="message-body">
                    <div className="message-meta">
                      <b>{message.role === "user" ? "You" : "Santro"}</b>
                      {message.meta?.route && <span>{message.meta.route}</span>}
                      {message.meta?.model && <span>{message.meta.model}</span>}
                    </div>
                    <div className="message-content">
                      <MarkdownText text={message.content} />
                      {sending &&
                        message.role === "assistant" &&
                        message.id === messages.at(-1)?.id && <i className="stream-cursor" />}
                    </div>
                  </div>
                </article>
              ))}
            </div>
            <form className="composer" onSubmit={(event) => void send(event)}>
              <textarea
                aria-label="Message Santro"
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={composerKey}
                placeholder={online ? "Message Santro…" : "Connect to Santro Core to chat"}
                disabled={!online}
                rows={2}
              />
              <div className="composer-controls">
                <label>
                  Route{" "}
                  <select
                    aria-label="Message route"
                    value={route}
                    onChange={(event) => setRoute(event.target.value as RouteChoice)}
                  >
                    {routes.map((item) => (
                      <option key={item} value={item}>
                        {item}
                      </option>
                    ))}
                  </select>
                </label>
                <span>Enter to send · Shift+Enter for a new line</span>
                <button
                  className="primary-button send-button"
                  disabled={!draft.trim() || sending || !online}
                >
                  {sending ? <LoaderCircle size={16} className="spin" /> : <Send size={16} />}
                  {sending ? "Sending" : "Send"}
                </button>
              </div>
            </form>
            {problem && (
              <p className="chat-error" role="alert">
                {problem}
              </p>
            )}
          </div>
          <aside className="live-panel" aria-label="Live run">
            <header>
              <span>
                <span className="live-dot" />
                Live
              </span>
              {currentRun && <span className="route-badge">{currentRun.status}</span>}
            </header>
            {currentRun ? (
              <div className="run-view">
                <div className="run-summary">
                  <small>Route</small>
                  <b>{currentRun.route}</b>
                  <small>Run</small>
                  <code>{currentRun.id}</code>
                </div>
                {currentRun.status === "running" && (
                  <button className="cancel-run" onClick={() => void cancel(currentRun.id)}>
                    Cancel run
                  </button>
                )}
                {currentRun.error && <p className="run-error">{currentRun.error}</p>}
                <ol>
                  {currentRun.steps.map((step) => (
                    <li key={step.id}>
                      <span className="step-marker" />
                      <div>
                        <small>{step.kind}</small>
                        <p>{step.text}</p>
                      </div>
                    </li>
                  ))}
                </ol>
                {currentRun.status === "running" && (
                  <span className="run-working">
                    <LoaderCircle size={14} className="spin" />
                    Working
                  </span>
                )}
              </div>
            ) : (
              <div className="live-empty">
                <p>Run steps and tool calls will appear here.</p>
              </div>
            )}
          </aside>
        </div>
      </section>
    </div>
  );
}
