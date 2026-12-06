import { CloudAlert } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { coreOrigin } from "../../api/client";
import { useCoreClient } from "../../api/useCoreClient";
import type { components } from "../../api/schema";
import { useConnection } from "../../stores/connection";
import { useOnboarding } from "../onboarding/setup";
import { VoiceModesTab } from "../modes/VoiceModesTab";
import { DesktopTab } from "./DesktopTab";
import { SectionForm } from "./SectionForm";
import type { Device, SaveResult, VoiceOption } from "./SectionForm";
import { SECTIONS, serverFieldErrors } from "./fields";
import type { SectionKey, Settings } from "./fields";

type Tool = components["schemas"]["Tool"];
type Tab = SectionKey | "tools" | "desktop";

const TIER_HINT: Record<Tool["tier"], string> = {
  read: "Runs without asking",
  safe: "Runs without asking (reversible)",
  write: "Asks you first",
  dangerous: "Asks you first, in the app only",
};

function ToolsTab({
  tools,
  online,
  onToggle,
}: {
  tools: Tool[];
  online: boolean;
  onToggle: (tool: Tool) => void;
}) {
  const servers = [...new Set(tools.map((tool) => tool.server))].sort();
  if (!tools.length) return <p className="session-empty">No tools are installed yet.</p>;
  return (
    <div className="tool-servers">
      {servers.map((server) => (
        <section key={server} className="tool-server" aria-label={`${server} tools`}>
          <h2>{server}</h2>
          <div className="tool-list">
            {tools
              .filter((tool) => tool.server === server)
              .map((tool) => (
                <article className="tool-card" key={tool.name}>
                  <div>
                    <b>{tool.name}</b>
                    <p>{tool.description}</p>
                    <div className="tool-badges">
                      <span
                        className="tier-badge"
                        data-tier={tool.tier}
                        title={TIER_HINT[tool.tier]}
                      >
                        {tool.tier}
                      </span>
                      {tool.untrusted_output && (
                        <span className="untrusted-badge" title="Returns outside content">
                          untrusted output
                        </span>
                      )}
                    </div>
                  </div>
                  <label className="tool-toggle">
                    <span>Enabled</span>
                    <input
                      type="checkbox"
                      aria-label={`Enable ${tool.name}`}
                      checked={tool.enabled}
                      disabled={!online}
                      onChange={() => onToggle(tool)}
                    />
                  </label>
                </article>
              ))}
          </div>
        </section>
      ))}
    </div>
  );
}

export function SettingsPage({
  overridden,
  onTokenChange,
}: {
  overridden: boolean;
  onTokenChange: (value: string | null) => void;
}) {
  const online = useConnection((state) => state.phase === "online");
  const client = useCoreClient();
  const [settings, setSettings] = useState<Settings | null>(null);
  const [tools, setTools] = useState<Tool[]>([]);
  const [devices, setDevices] = useState<{ input: Device[]; output: Device[] } | null>(null);
  const [voices, setVoices] = useState<VoiceOption[] | null>(null);
  const [active, setActive] = useState<Tab>("user");
  const [notice, setNotice] = useState("");
  const [problem, setProblem] = useState("");
  const [tokenDraft, setTokenDraft] = useState("");

  const refresh = useCallback(async () => {
    if (!online) return;
    const [settingsResult, toolsResult] = await Promise.all([
      client.GET("/api/v1/settings"),
      client.GET("/api/v1/tools"),
    ]);
    if (settingsResult.error) setProblem(settingsResult.error.error.message);
    if (settingsResult.data) setSettings(settingsResult.data);
    if (toolsResult.data) setTools(toolsResult.data);
  }, [client, online]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (active !== "voice" || !online || devices) return;
    void client.GET("/api/v1/voice/devices").then(({ data }) => data && setDevices(data));
  }, [active, client, devices, online]);

  // The choices depend on the engine, and "current" on the voice: reload when either changes.
  const engine = settings?.models.tts;
  const voice = settings?.models.tts_voice;
  useEffect(() => {
    if (active !== "models" || !online || !engine || !voice) return;
    let live = true;
    void client.GET("/api/v1/voice/voices").then(({ data }) => live && data && setVoices(data));
    return () => {
      live = false;
    };
  }, [active, client, online, engine, voice]);

  useEffect(() => {
    function sync(event: Event) {
      const detail = (event as CustomEvent<{ settings: Settings }>).detail;
      if (detail?.settings) setSettings(detail.settings);
    }
    window.addEventListener("santro:settings.updated", sync);
    return () => window.removeEventListener("santro:settings.updated", sync);
  }, []);

  async function save(section: SectionKey, value: Settings[SectionKey]): Promise<SaveResult> {
    const { data, error } = await client.PATCH("/api/v1/settings", {
      body: { [section]: value } as components["schemas"]["SettingsPatch"],
    });
    if (error) {
      const fields = serverFieldErrors(section, error.error.details);
      setProblem(fields.length ? "Some values weren't accepted." : error.error.message);
      setNotice("");
      return { ok: false, fields };
    }
    setSettings(data);
    setProblem("");
    setNotice(`${SECTIONS.find((s) => s.key === section)?.label ?? section} saved.`);
    return { ok: true };
  }

  async function toggleTool(tool: Tool) {
    const set = (enabled: boolean) =>
      setTools((current) =>
        current.map((item) => (item.name === tool.name ? { ...item, enabled } : item)),
      );
    set(!tool.enabled); // optimistic: the switch moves at once, and moves back if the core refuses
    const { data, error } = await client.PATCH("/api/v1/tools/{name}", {
      params: { path: { name: tool.name } },
      body: { enabled: !tool.enabled },
    });
    if (error) {
      set(tool.enabled);
      setProblem(error.error.message);
    } else setTools((current) => current.map((item) => (item.name === data.name ? data : item)));
  }

  const tabs: { key: Tab; label: string; description: string }[] = [
    ...SECTIONS,
    { key: "tools", label: "Tools", description: "Turn individual tools on or off." },
    {
      key: "desktop",
      label: "Desktop",
      description: "Hotkeys, notifications and startup for this PC's app.",
    },
  ];
  const current = tabs.find((tab) => tab.key === active);
  const reopenSetup = useOnboarding((state) => state.reopen);

  return (
    <section className="data-page settings-page">
      <header className="page-heading">
        <div>
          <h1>Settings</h1>
          <p>Configure Santro Core and its tools.</p>
        </div>
        <button className="secondary-button" onClick={reopenSetup}>
          Run setup again
        </button>
      </header>
      <section className="settings-card">
        <h2>Core connection</h2>
        <p>
          Endpoint: <code>{coreOrigin}/api/v1</code>
        </p>
        <form
          className="token-row"
          onSubmit={(event) => {
            event.preventDefault();
            if (tokenDraft.trim()) {
              onTokenChange(tokenDraft.trim());
              setTokenDraft("");
            }
          }}
        >
          <label htmlFor="access-token">Manual access token</label>
          <input
            id="access-token"
            type="password"
            autoComplete="off"
            value={tokenDraft}
            onChange={(event) => setTokenDraft(event.target.value)}
          />
          <button className="primary-button" disabled={!tokenDraft.trim()}>
            Connect
          </button>
          {overridden && (
            <button type="button" className="secondary-button" onClick={() => onTokenChange(null)}>
              Clear override
            </button>
          )}
        </form>
      </section>
      <div className="settings-layout">
        <nav className="settings-tabs" aria-label="Settings sections" role="tablist">
          {tabs.map((tab) => (
            <button
              key={tab.key}
              role="tab"
              aria-selected={active === tab.key}
              aria-controls="settings-panel"
              className={active === tab.key ? "active" : ""}
              onClick={() => {
                setActive(tab.key);
                setNotice("");
                setProblem("");
              }}
            >
              {tab.label}
            </button>
          ))}
        </nav>
        <div
          id="settings-panel"
          role="tabpanel"
          aria-labelledby="settings-panel-title"
          className="settings-panel"
        >
          <header className="settings-panel-head">
            <h2 id="settings-panel-title">{current?.label}</h2>
            <p>{current?.description}</p>
          </header>
          {active === "cloud" && (
            <p className="cloud-notice" role="note">
              <CloudAlert size={18} aria-hidden /> Cloud is <b>off by default</b>. When you turn it
              on, the requests you choose below are sent to Google Gemini. Everything else stays on
              this PC.
            </p>
          )}
          {problem && (
            <p role="alert" className="chat-error">
              {problem}
            </p>
          )}
          {notice && (
            <p role="status" className="settings-notice">
              {notice}
            </p>
          )}
          {active === "desktop" ? (
            <DesktopTab />
          ) : active === "modes" ? (
            <VoiceModesTab
              value={settings?.modes}
              online={online}
              onSave={(value) => save("modes", value)}
            />
          ) : active === "tools" ? (
            <ToolsTab tools={tools} online={online} onToggle={(tool) => void toggleTool(tool)} />
          ) : settings ? (
            <SectionForm
              key={active}
              section={active}
              value={settings[active]}
              online={online}
              devices={devices}
              voices={voices}
              onSave={(value) => save(active, value)}
            />
          ) : (
            <p className="session-empty">{online ? "Loading settings…" : "Connect to the core."}</p>
          )}
        </div>
      </div>
    </section>
  );
}
