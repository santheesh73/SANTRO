import { useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  ArrowRight,
  AudioLines,
  Bell,
  CircleAlert,
  Command,
  Database,
  House,
  MessageSquare,
  Moon,
  Radio,
  Settings2,
  ShieldCheck,
  Sun,
  WifiOff,
} from "lucide-react";
import { MotionConfig, motion } from "motion/react";
import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { Link, NavLink, Route, Routes, useNavigate } from "react-router";
import { coreOrigin } from "./api/client";
import { contractVersion } from "./api/version";
import { CommandDialog } from "./components/ui/Dialog";
import { Orb } from "./features/orb/Orb";
import { ChatPage } from "./features/chat/ChatPage";
import { startConnection, useConnection } from "./stores/connection";
import { useVoice } from "./stores/voice";

const sections = [
  { title: "Home", icon: House, path: "/" },
  { title: "Chat", icon: MessageSquare, path: "/chat" },
  { title: "Activity", icon: Activity },
  { title: "Approvals", icon: ShieldCheck },
  { title: "Memory", icon: Database },
  { title: "Notifications", icon: Bell },
  { title: "Settings", icon: Settings2, path: "/settings" },
];

const voiceLabels = {
  idle: "Ready to listen",
  listening: "Listening",
  thinking: "Thinking",
  speaking: "Speaking",
  muted: "Microphone muted",
  disabled: "Voice disabled",
};

const phaseLabels = {
  connecting: "Connecting",
  online: "Core online",
  offline: "Core offline",
  mismatch: "Version mismatch",
};

function VoiceHome() {
  const { phase, contract, coreVersion, health, problem } = useConnection();
  const voice = useVoice((value) => value.status);
  const [quickInput, setQuickInput] = useState("");
  const navigate = useNavigate();

  return (
    <>
      <div className="page-heading">
        <h1>Home</h1>
      </div>
      <motion.section className="voice-card" initial={{ opacity: 0 }} animate={{ opacity: 1 }}>
        <div className="voice-card-header">
          <span className="voice-channel">
            <AudioLines size={17} /> Voice
          </span>
          <span className="voice-status" data-state={voice.state}>
            {voice.state}
          </span>
        </div>
        <Orb />
        <p className="voice-title" aria-live="polite" aria-atomic="true">
          {phase === "online" ? voiceLabels[voice.state] : phaseLabels[phase]}
        </p>
        <p className="voice-caption">
          {phase === "online"
            ? (voice.reason ?? (voice.state === "idle" ? "Say “Hey Santro” to begin." : null))
            : "Voice status will appear when the core connects."}
        </p>
      </motion.section>
      <form
        className="home-quick-input"
        onSubmit={(event) => {
          event.preventDefault();
          if (quickInput.trim()) navigate("/chat", { state: { draft: quickInput.trim() } });
        }}
      >
        <label htmlFor="home-quick-input">Ask Santro</label>
        <input
          id="home-quick-input"
          value={quickInput}
          onChange={(event) => setQuickInput(event.target.value)}
          placeholder="What can I help with?"
        />
        <button className="primary-button" disabled={!quickInput.trim()}>
          Start chat
        </button>
      </form>
      {phase === "offline" && (
        <section className="callout" aria-labelledby="offline-title">
          <WifiOff size={22} />
          <div>
            <h2 id="offline-title">
              {health ? "Connection interrupted" : "Connect to Santro Core"}
            </h2>
            {problem ? (
              <p>{problem}</p>
            ) : (
              <p>
                Run <code>uv run python -m santro</code> from the repository root. Santro will
                reconnect automatically.
              </p>
            )}
          </div>
          <Link className="action-link" to="/settings">
            Settings <ArrowRight size={15} />
          </Link>
        </section>
      )}
      <section className="status-strip" aria-label="Core details">
        <dl>
          <div>
            <dt>Core version</dt>
            <dd>{coreVersion ?? "—"}</dd>
          </div>
          <div>
            <dt>Contract</dt>
            <dd>{contract ?? "—"}</dd>
          </div>
          <div>
            <dt>Profile</dt>
            <dd className="capitalize">{health?.profile ?? "—"}</dd>
          </div>
          <div>
            <dt>Core health</dt>
            <dd className="capitalize">{health?.status ?? "—"}</dd>
          </div>
        </dl>
      </section>
    </>
  );
}

function Settings({
  overridden,
  onTokenChange,
}: {
  overridden: boolean;
  onTokenChange: (value: string | null) => void;
}) {
  const [token, setToken] = useState("");
  const [saved, setSaved] = useState("");

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const value = token.trim();
    if (!value) return;
    onTokenChange(value);
    setToken("");
    setSaved("Token updated for this app session.");
  }

  return (
    <>
      <div className="page-heading">
        <h1>Settings</h1>
      </div>
      <section className="settings-card">
        <h2>Core connection</h2>
        <dl className="settings-details">
          <div>
            <dt>Endpoint</dt>
            <dd>
              <code>{coreOrigin}/api/v1</code>
            </dd>
          </div>
          <div>
            <dt>App contract</dt>
            <dd>
              <code>{contractVersion}</code>
            </dd>
          </div>
        </dl>
        <form onSubmit={submit}>
          <label htmlFor="access-token">Manual access token</label>
          <p id="token-hint">
            Override the token from <code>SANTRO_HOME/auth_token</code> for this app session.
          </p>
          <div className="token-row">
            <input
              id="access-token"
              aria-describedby="token-hint"
              type="password"
              value={token}
              onChange={(event) => setToken(event.target.value)}
              autoComplete="off"
            />
            <button className="primary-button" disabled={!token.trim()}>
              Connect
            </button>
            {overridden && (
              <button
                type="button"
                className="secondary-button"
                onClick={() => {
                  onTokenChange(null);
                  setSaved("Manual token cleared.");
                }}
              >
                Clear override
              </button>
            )}
          </div>
          <p role="status">{saved}</p>
        </form>
      </section>
    </>
  );
}

function Mismatch({ retry }: { retry: () => void }) {
  const contract = useConnection((value) => value.contract);
  return (
    <section className="mismatch-screen">
      <div className="mismatch-icon">
        <CircleAlert size={29} />
      </div>
      <h1>Core/App version mismatch</h1>
      <p>
        This app uses contract <b>{contractVersion}</b>. The running core uses <b>{contract}</b>.
        Start a core with a compatible major version to continue.
      </p>
      <button className="primary-button" onClick={retry}>
        Check again
      </button>
    </section>
  );
}

function initialTheme() {
  return localStorage.getItem("santro.theme") === "light" ? "light" : "dark";
}

export default function App() {
  const queryClient = useQueryClient();
  const [override, setOverride] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);
  const [theme, setTheme] = useState(initialTheme);
  const [commandOpen, setCommandOpen] = useState(false);
  const { phase, pendingApprovals } = useConnection();
  const navigate = useNavigate();

  useEffect(() => startConnection(queryClient, override), [queryClient, override, revision]);
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("santro.theme", theme);
  }, [theme]);
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (
        (event.ctrlKey || event.metaKey) &&
        event.key.toLowerCase() === "k" &&
        phase !== "mismatch"
      ) {
        event.preventDefault();
        setCommandOpen((value) => !value);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [phase]);

  function changeToken(value: string | null) {
    setOverride(value);
    setRevision((current) => current + 1);
  }

  return (
    <MotionConfig reducedMotion="user">
      <a
        className="skip-link"
        href="#main-content"
        onClick={(event) => {
          event.preventDefault();
          document.getElementById("main-content")?.focus();
        }}
      >
        Skip to content
      </a>
      <div className="app-shell">
        <aside className="rail" aria-label="Workspace">
          <span className="brand">
            <span className="brand-icon">
              <AudioLines size={22} />
            </span>
            Santro
          </span>
          <nav aria-label="Main navigation">
            {sections.map(({ title, icon: Icon, path }) => {
              const label = (
                <>
                  <Icon size={18} />
                  <span>{title}</span>
                  {title === "Approvals" && pendingApprovals > 0 && (
                    <span className="nav-count">{pendingApprovals}</span>
                  )}
                </>
              );
              return path && phase !== "mismatch" ? (
                <NavLink key={title} end to={path} className="nav-link">
                  {label}
                </NavLink>
              ) : (
                <span key={title} aria-disabled="true" className="nav-link nav-disabled">
                  {label}
                </span>
              );
            })}
          </nav>
          <div className="rail-footer">
            <Radio size={16} />
            <span>Local workspace</span>
          </div>
        </aside>
        <div className="workspace">
          <header className="topbar">
            <div className="topbar-actions">
              <span role="status" className="connection-pill" data-phase={phase}>
                <i />
                {phaseLabels[phase]}
              </span>
              <button
                className="icon-button command-button"
                onClick={() => setCommandOpen(true)}
                disabled={phase === "mismatch"}
                aria-label="Open navigation"
                title="Open navigation (Ctrl/Cmd+K)"
              >
                <Command size={17} />
                <span>K</span>
              </button>
              <button
                className="icon-button"
                onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
                aria-label={theme === "dark" ? "Use light theme" : "Use dark theme"}
              >
                {theme === "dark" ? <Sun size={18} /> : <Moon size={18} />}
              </button>
            </div>
          </header>
          <main id="main-content" tabIndex={-1} className="content">
            {phase === "mismatch" ? (
              <Mismatch retry={() => setRevision((current) => current + 1)} />
            ) : (
              <Routes>
                <Route index element={<VoiceHome />} />
                <Route path="/chat" element={<ChatPage token={override} />} />
                <Route
                  path="/settings"
                  element={<Settings overridden={Boolean(override)} onTokenChange={changeToken} />}
                />
                <Route path="*" element={<VoiceHome />} />
              </Routes>
            )}
          </main>
        </div>
      </div>
      <CommandDialog open={commandOpen && phase !== "mismatch"} onOpenChange={setCommandOpen}>
        {sections.flatMap(({ title, icon: Icon, path }) =>
          path
            ? [
                <button
                  key={title}
                  className="nav-link"
                  onClick={() => {
                    navigate(path);
                    setCommandOpen(false);
                  }}
                >
                  <Icon size={17} />
                  {title}
                  <ArrowRight size={15} />
                </button>,
              ]
            : [],
        )}
      </CommandDialog>
    </MotionConfig>
  );
}
