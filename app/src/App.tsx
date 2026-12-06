import { useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  ArrowRight,
  AudioLines,
  Bell,
  CircleAlert,
  Command,
  Database,
  OctagonX,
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
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, NavLink, Route, Routes, useNavigate } from "react-router";
import { createCoreClient } from "./api/client";
import { contractVersion } from "./api/version";
import { CommandDialog } from "./components/ui/Dialog";
import { Orb } from "./features/orb/Orb";
import { ChatPage } from "./features/chat/ChatPage";
import { MemoryPage } from "./features/memory/MemoryPage";
import { SettingsPage } from "./features/settings/SettingsPage";
import { ApprovalsPage } from "./features/approvals/ApprovalsPage";
import { ApprovalModal } from "./features/approvals/ApprovalModal";
import { ActivityPage } from "./features/activity/ActivityPage";
import { Onboarding } from "./features/onboarding/Onboarding";
import { useOnboarding } from "./features/onboarding/setup";
import { NotificationsPage } from "./features/notifications/NotificationsPage";
import { NotificationToast } from "./features/notifications/NotificationToast";
import {
  MODE_SLOTS,
  mapHotkey,
  releasesAccelerator,
  slotIndex,
} from "./features/hotkeys/mapHotkey";
import type { ModeSlotAction } from "./features/hotkeys/mapHotkey";
import { DesktopShell, handledGlobally } from "./desktop/DesktopShell";
import { killEverything, pttStart, pttStop } from "./desktop/actions";
import { toggleMainWindow } from "./desktop/bridge";
import { usePrefs } from "./desktop/prefs";
import { coreToken, startConnection, useConnection } from "./stores/connection";
import { useApprovals } from "./stores/approvals";
import { useVoice } from "./stores/voice";
import { useMode } from "./stores/mode";
import { ModeSwitcher } from "./features/modes/ModeSwitcher";
import { ModeIcon } from "./features/modes/ModeIcon";
import { cycleMode, loadModes, switchMode } from "./features/modes/api";
import { applyModeTheme } from "./features/modes/theme";

function modeForSlot(action: ModeSlotAction): string | undefined {
  return useMode.getState().modes[slotIndex(action)]?.id;
}

function slotAccelerator(action: ModeSlotAction): string {
  return MODE_SLOTS[action];
}

const sections = [
  { title: "Home", icon: House, path: "/" },
  { title: "Chat", icon: MessageSquare, path: "/chat" },
  { title: "Activity", icon: Activity, path: "/activity" },
  { title: "Approvals", icon: ShieldCheck, path: "/approvals" },
  { title: "Memory", icon: Database, path: "/memory" },
  { title: "Notifications", icon: Bell, path: "/notifications" },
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
  const activeMode = useMode((value) => value.active);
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
      <ModeSwitcher />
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
            <dt>Voice mode</dt>
            <dd>{activeMode?.name ?? "—"}</dd>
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
  const [killResult, setKillResult] = useState("");
  const onboardingDone = useOnboarding((state) => state.done);
  const finishOnboarding = useOnboarding((state) => state.finish);
  const { phase, health } = useConnection();
  const pendingApprovals = useApprovals((state) => state.pending.length);
  const navigate = useNavigate();
  const pttHeld = useRef(false);

  const bindings = usePrefs((state) => state.bindings);
  const activeMode = useMode((state) => state.active);
  const modes = useMode((state) => state.modes);

  const killAll = useCallback(async () => {
    setKillResult(await killEverything());
  }, []);
  const killFromShortcut = useCallback(() => {
    void killAll();
  }, [killAll]);

  useEffect(() => startConnection(queryClient, override), [queryClient, override, revision]);
  // No event replay after a reconnect (contract §5): reload what's waiting for the user.
  useEffect(() => {
    if (phase !== "online") return;
    const since = Date.now();
    void createCoreClient(coreToken)
      .GET("/api/v1/approvals", { params: { query: { status: "pending", limit: 200 } } })
      .then(({ data }) => data && useApprovals.getState().seed(data.items, since));
  }, [phase]);
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("santro.theme", theme);
  }, [theme]);
  useEffect(
    () => applyModeTheme(activeMode, theme === "light" ? "light" : "dark"),
    [activeMode, theme],
  );
  useEffect(() => {
    if (phase === "online") void loadModes();
  }, [phase]);
  useEffect(() => {
    // In-window keys. In the desktop app the bound actions are global shortcuts instead
    // (unless the OS refused one), so they aren't handled twice.
    function onKey(event: KeyboardEvent) {
      const action = mapHotkey(event, bindings);
      if (action === "ptt" && phase === "online" && !handledGlobally(bindings.ptt)) {
        event.preventDefault();
        if (!pttHeld.current) {
          pttHeld.current = true;
          void pttStart();
        }
      }
      if (action === "kill" && phase === "online" && !handledGlobally(bindings.kill)) {
        event.preventDefault();
        void killAll();
      }
      if (action === "toggle-window" && !handledGlobally(bindings.toggleWindow)) {
        event.preventDefault();
        void toggleMainWindow();
      }
      if (action === "next-mode" && phase === "online" && !handledGlobally(bindings.nextMode)) {
        event.preventDefault();
        void cycleMode();
      }
      if (action?.startsWith("mode-") && phase === "online") {
        const target = modeForSlot(action as ModeSlotAction);
        if (target && !handledGlobally(slotAccelerator(action as ModeSlotAction))) {
          event.preventDefault();
          void switchMode(target);
        }
      }
      if (action === "command-palette" && phase !== "mismatch") {
        event.preventDefault();
        setCommandOpen((value) => !value);
      }
    }
    function onKeyUp(event: KeyboardEvent) {
      if (pttHeld.current && releasesAccelerator(bindings.ptt, event)) {
        event.preventDefault();
        pttHeld.current = false;
        void pttStop();
      }
    }
    window.addEventListener("keydown", onKey);
    window.addEventListener("keyup", onKeyUp);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("keyup", onKeyUp);
    };
  }, [bindings, killAll, override, phase]);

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
                    <span className="nav-count" aria-label={`${pendingApprovals} waiting`}>
                      {pendingApprovals}
                    </span>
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
                className="kill-button"
                onClick={() => void killAll()}
                disabled={phase !== "online"}
                aria-label="Kill switch: Stop all"
                title="Stop runs, actions, and speech"
              >
                <OctagonX size={16} aria-hidden="true" /> Stop all
              </button>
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
                <Route path="/chat" element={<ChatPage />} />
                <Route path="/memory" element={<MemoryPage />} />
                <Route path="/activity" element={<ActivityPage />} />
                <Route path="/approvals" element={<ApprovalsPage />} />
                <Route path="/notifications" element={<NotificationsPage />} />
                <Route
                  path="/settings"
                  element={
                    <SettingsPage overridden={Boolean(override)} onTokenChange={changeToken} />
                  }
                />
                <Route path="*" element={<VoiceHome />} />
              </Routes>
            )}
          </main>
          {killResult && (
            <div role="status" className="kill-result">
              {killResult}
              <button aria-label="Dismiss" onClick={() => setKillResult("")}>
                ×
              </button>
            </div>
          )}
          <ApprovalModal />
          <NotificationToast />
          <DesktopShell onKill={killFromShortcut} />
          {phase === "online" && !onboardingDone && (
            <Onboarding health={health} onComplete={finishOnboarding} />
          )}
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
        {phase === "online" &&
          modes
            .filter((mode) => mode.available && mode.id !== activeMode?.id)
            .map((mode) => (
              <button
                key={`mode-${mode.id}`}
                className="nav-link"
                onClick={() => {
                  void switchMode(mode.id);
                  setCommandOpen(false);
                }}
              >
                <ModeIcon name={mode.ui.icon} size={17} />
                Switch to {mode.name} mode
                <ArrowRight size={15} />
              </button>
            ))}
      </CommandDialog>
    </MotionConfig>
  );
}
