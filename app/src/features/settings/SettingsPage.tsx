import { useCallback, useEffect, useMemo, useState } from "react";
import { createCoreClient } from "../../api/client";
import { useConnection } from "../../stores/connection";
import type { components } from "../../api/schema";

type Settings = components["schemas"]["Settings"];
type Tool = components["schemas"]["Tool"];
const sections = [
  "profile",
  "user",
  "models",
  "voice",
  "cloud",
  "quiet_hours",
  "briefs",
  "telegram",
  "watchers",
  "ingest",
  "fs",
  "shell",
] as const;
type Section = (typeof sections)[number] | "tools";
const label = (value: string) =>
  value.replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase());

function Field({
  name,
  value,
  onChange,
}: {
  name: string;
  value: unknown;
  onChange: (value: unknown) => void;
}) {
  if (typeof value === "boolean")
    return (
      <label className="setting-field">
        <span>{label(name)}</span>
        <input
          type="checkbox"
          checked={value}
          onChange={(event) => onChange(event.target.checked)}
        />
      </label>
    );
  if (Array.isArray(value))
    return (
      <label className="setting-field">
        <span>
          {label(name)} <small>comma separated</small>
        </span>
        <input
          value={value.join(", ")}
          onChange={(event) =>
            onChange(
              event.target.value
                .split(",")
                .map((item) => item.trim())
                .filter(Boolean),
            )
          }
        />
      </label>
    );
  if (value && typeof value === "object")
    return (
      <fieldset className="setting-group">
        <legend>{label(name)}</legend>
        {Object.entries(value as Record<string, unknown>).map(([key, item]) => (
          <Field
            key={key}
            name={key}
            value={item}
            onChange={(next) => onChange({ ...(value as object), [key]: next })}
          />
        ))}
      </fieldset>
    );
  const text = value == null ? "" : String(value);
  const type =
    typeof value === "number"
      ? "number"
      : name.includes("time") || name === "start" || name === "end"
        ? "time"
        : "text";
  return (
    <label className="setting-field">
      <span>{label(name)}</span>
      <input
        type={type}
        value={text}
        onChange={(event) =>
          onChange(
            type === "number"
              ? event.target.value === ""
                ? null
                : Number(event.target.value)
              : event.target.value || null,
          )
        }
      />
    </label>
  );
}

export function SettingsPage({
  token,
  overridden,
  onTokenChange,
}: {
  token: string | null;
  overridden: boolean;
  onTokenChange: (value: string | null) => void;
}) {
  const online = useConnection((state) => state.phase === "online");
  const client = useMemo(() => createCoreClient(() => token), [token]);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [tools, setTools] = useState<Tool[]>([]);
  const [active, setActive] = useState<Section>("user");
  const [notice, setNotice] = useState("");
  const [problem, setProblem] = useState("");
  const [tokenDraft, setTokenDraft] = useState("");
  const refresh = useCallback(async () => {
    if (!online) return;
    const [{ data: settingsData, error: settingsError }, { data: toolData }] = await Promise.all([
      client.GET("/api/v1/settings"),
      client.GET("/api/v1/tools"),
    ]);
    if (settingsError) setProblem(settingsError.error.message);
    if (settingsData) setSettings(settingsData);
    if (toolData) setTools(toolData);
  }, [client, online]);
  useEffect(() => {
    void refresh();
  }, [refresh]);
  useEffect(() => {
    function syncSettings(event: Event) {
      const detail = (event as CustomEvent<{ settings: Settings }>).detail;
      if (detail?.settings) setSettings(detail.settings);
    }
    window.addEventListener("santro:settings.updated", syncSettings);
    return () => window.removeEventListener("santro:settings.updated", syncSettings);
  }, []);

  function changeSection(value: unknown) {
    if (!settings || active === "tools") return;
    setSettings({ ...settings, [active]: value } as Settings);
  }

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (!settings || active === "tools") return;
    const { error } = await client.PATCH("/api/v1/settings", {
      body: { [active]: settings[active] } as components["schemas"]["SettingsPatch"],
    });
    if (error) setProblem(error.error.message);
    else {
      setNotice(`${label(active)} saved.`);
      setProblem("");
    }
  }

  async function toggleTool(tool: Tool) {
    const { data, error } = await client.PATCH("/api/v1/tools/{name}", {
      params: { path: { name: tool.name } },
      body: { enabled: !tool.enabled },
    });
    if (error) setProblem(error.error.message);
    else setTools((current) => current.map((item) => (item.name === data.name ? data : item)));
  }

  const value = active === "tools" ? undefined : settings?.[active];
  return (
    <section className="data-page settings-page">
      <header className="page-heading">
        <div>
          <h1>Settings</h1>
          <p>Configure Santro Core and its tools.</p>
        </div>
      </header>
      <section className="settings-card">
        <h2>Core connection</h2>
        <p>
          Endpoint: <code>http://127.0.0.1:7777/api/v1</code>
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
      <nav className="settings-tabs" aria-label="Settings sections">
        {[...sections, "tools" as const].map((section) => (
          <button
            key={section}
            className={active === section ? "active" : ""}
            onClick={() => {
              setActive(section);
              setNotice("");
            }}
          >
            {label(section)}
          </button>
        ))}
      </nav>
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
      {active === "tools" ? (
        <div className="tool-list">
          {tools.map((tool) => (
            <article className="tool-card" key={tool.name}>
              <div>
                <b>{tool.name}</b>
                <p>{tool.description}</p>
                <div className="tool-badges">
                  <span className="route-badge">{tool.tier}</span>
                  {tool.untrusted_output && <span className="route-badge">Untrusted output</span>}
                  <small>{tool.server}</small>
                </div>
              </div>
              <label className="tool-toggle">
                <span>Enabled</span>
                <input
                  type="checkbox"
                  checked={tool.enabled}
                  onChange={() => void toggleTool(tool)}
                />
              </label>
            </article>
          ))}
        </div>
      ) : settings && value !== undefined ? (
        <form className="settings-form" onSubmit={(event) => void save(event)}>
          {active === "cloud" && (
            <p className="cloud-notice">
              Cloud mode is off by default. When enabled, selected requests send data to Google
              Gemini.
            </p>
          )}
          {active === "profile" ? (
            <label className="setting-field">
              <span>Profile</span>
              <select
                value={settings.profile}
                onChange={(event) => changeSection(event.target.value)}
              >
                <option>turbo</option>
                <option>balanced</option>
                <option>lite</option>
              </select>
            </label>
          ) : (
            <Field name={active} value={value} onChange={changeSection} />
          )}
          <button className="primary-button" disabled={!online}>
            Save {label(active)}
          </button>
        </form>
      ) : (
        <p>Loading settings…</p>
      )}
    </section>
  );
}
