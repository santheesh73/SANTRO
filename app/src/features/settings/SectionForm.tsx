import { zodResolver } from "@hookform/resolvers/zod";
import { useEffect, useMemo } from "react";
import { Controller, useForm } from "react-hook-form";
import type { FieldValues } from "react-hook-form";
import { ListEditor } from "./ListEditor";
import { groupsFor, sectionSchema } from "./fields";
import type { FieldSpec, SectionKey, Settings } from "./fields";
import type { components } from "../../api/schema";

export type Device = { id: string; name: string; default: boolean };
export type VoiceOption = components["schemas"]["VoiceOption"];

/** "Emma — female, British", "(not downloaded)" when its files aren't on this PC yet. */
export function voiceLabel(voice: VoiceOption): string {
  const about = [voice.gender, voice.accent].filter(Boolean).join(", ");
  return `${voice.name}${about ? ` — ${about}` : ""}${voice.installed ? "" : " (not downloaded)"}`;
}
export type SaveResult = { ok: true } | { ok: false; fields: { name: string; message: string }[] };

function toForm(section: SectionKey, value: unknown): FieldValues {
  return section === "profile" ? { value } : (value as FieldValues);
}

function fromForm(section: SectionKey, values: FieldValues): Settings[SectionKey] {
  return (section === "profile" ? values.value : values) as Settings[SectionKey];
}

function fieldName(section: SectionKey, field: FieldSpec): string {
  return section === "profile" ? "value" : field.path.join(".");
}

export function SectionForm({
  section,
  value,
  online,
  devices,
  voices = null,
  onSave,
}: {
  section: SectionKey;
  value: Settings[SectionKey];
  online: boolean;
  devices: { input: Device[]; output: Device[] } | null;
  voices?: VoiceOption[] | null;
  onSave: (value: Settings[SectionKey]) => Promise<SaveResult>;
}) {
  const groups = useMemo(() => groupsFor(section), [section]);
  const form = useForm<FieldValues>({
    defaultValues: toForm(section, value),
    resolver: zodResolver(sectionSchema(section) as never),
    mode: "onChange",
  });
  const { control, handleSubmit, reset, setError, formState } = form;

  // Follow changes made elsewhere (settings.updated), unless the user is mid-edit.
  useEffect(() => {
    if (!formState.isDirty) reset(toForm(section, value));
  }, [section, value, reset, formState.isDirty]);

  async function submit(values: FieldValues) {
    const result = await onSave(fromForm(section, values));
    if (result.ok) reset(values);
    else
      for (const problem of result.fields)
        setError(problem.name, { type: "server", message: problem.message });
  }

  function render(field: FieldSpec) {
    const name = fieldName(section, field);
    const id = `setting-${section}-${name.replaceAll(".", "-")}`;
    return (
      <Controller
        key={name}
        name={name}
        control={control}
        render={({ field: input, fieldState }) => {
          const error = fieldState.error?.message;
          const describedBy = [field.help && `${id}-help`, error && `${id}-error`]
            .filter(Boolean)
            .join(" ");
          const common = {
            id,
            "aria-invalid": Boolean(error) || undefined,
            "aria-describedby": describedBy || undefined,
          };
          let control_;
          switch (field.kind) {
            case "boolean":
              control_ = (
                <input
                  {...common}
                  type="checkbox"
                  checked={Boolean(input.value)}
                  onChange={(event) => input.onChange(event.target.checked)}
                />
              );
              break;
            case "number":
            case "integer":
              control_ = (
                <input
                  {...common}
                  type="number"
                  step={field.kind === "integer" ? 1 : "any"}
                  min={field.min}
                  max={field.max}
                  value={input.value == null || Number.isNaN(input.value) ? "" : input.value}
                  onChange={(event) =>
                    input.onChange(
                      event.target.value === ""
                        ? field.nullable
                          ? null
                          : Number.NaN
                        : Number(event.target.value),
                    )
                  }
                />
              );
              break;
            case "time":
              control_ = (
                <input
                  {...common}
                  type="time"
                  value={String(input.value ?? "")}
                  onChange={(event) => input.onChange(event.target.value)}
                />
              );
              break;
            case "enum":
              control_ = (
                <select
                  {...common}
                  value={input.value == null ? "" : String(input.value)}
                  onChange={(event) =>
                    input.onChange(event.target.value === "" ? null : event.target.value)
                  }
                >
                  {field.nullable && <option value="">None</option>}
                  {field.options?.map((option) => (
                    <option key={option} value={option}>
                      {option}
                    </option>
                  ))}
                </select>
              );
              break;
            case "enum-list": {
              const chosen = (input.value as string[] | null) ?? [];
              control_ = (
                <div className="option-checks" role="group" aria-labelledby={`${id}-label`}>
                  {field.options?.map((option) => (
                    <label key={option}>
                      <input
                        type="checkbox"
                        checked={chosen.includes(option)}
                        onChange={(event) =>
                          input.onChange(
                            event.target.checked
                              ? [...chosen, option]
                              : chosen.filter((item) => item !== option),
                          )
                        }
                      />
                      {option.replaceAll("_", " ")}
                    </label>
                  ))}
                </div>
              );
              break;
            }
            case "list":
            case "ordered-list":
              control_ = (
                <ListEditor
                  label={field.label}
                  value={(input.value as string[] | null) ?? []}
                  ordered={field.kind === "ordered-list"}
                  onChange={input.onChange}
                />
              );
              break;
            case "device": {
              const options = devices?.[field.name === "input_device" ? "input" : "output"];
              control_ = options ? (
                <select
                  {...common}
                  value={input.value == null ? "" : String(input.value)}
                  onChange={(event) =>
                    input.onChange(event.target.value === "" ? null : event.target.value)
                  }
                >
                  <option value="">System default</option>
                  {options.map((device) => (
                    <option key={device.id} value={device.id}>
                      {device.name}
                      {device.default ? " (default)" : ""}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  {...common}
                  placeholder="System default"
                  value={String(input.value ?? "")}
                  onChange={(event) => input.onChange(event.target.value || null)}
                />
              );
              break;
            }
            case "voice": {
              const value = String(input.value ?? "");
              control_ = voices?.length ? (
                <select
                  {...common}
                  value={value}
                  onChange={(event) => input.onChange(event.target.value)}
                >
                  {voices.some((voice) => voice.id === value) ? null : (
                    <option value={value}>{value}</option>
                  )}
                  {voices.map((voice) => (
                    <option key={voice.id} value={voice.id}>
                      {voiceLabel(voice)}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  {...common}
                  value={value}
                  onChange={(event) => input.onChange(event.target.value)}
                />
              );
              break;
            }
            default:
              control_ = (
                <input
                  {...common}
                  value={String(input.value ?? "")}
                  onChange={(event) =>
                    input.onChange(
                      event.target.value === "" && field.nullable ? null : event.target.value,
                    )
                  }
                />
              );
          }
          const inline = field.kind === "boolean";
          return (
            <div className={inline ? "setting-field inline" : "setting-field"}>
              {field.kind === "list" || field.kind === "ordered-list" ? (
                <span id={`${id}-label`}>{field.label}</span>
              ) : (
                <label id={`${id}-label`} htmlFor={id}>
                  {field.label}
                </label>
              )}
              {control_}
              {field.help && (
                <small id={`${id}-help`} className="setting-help">
                  {field.help}
                </small>
              )}
              {error && (
                <small id={`${id}-error`} className="setting-error" role="alert">
                  {error}
                </small>
              )}
            </div>
          );
        }}
      />
    );
  }

  return (
    <form
      className="settings-form"
      aria-label={`${section} settings`}
      onSubmit={(event) => void handleSubmit(submit)(event)}
    >
      {groups.map((group) =>
        group.label ? (
          <fieldset key={group.path.join(".")} className="setting-group">
            <legend>{group.label}</legend>
            {group.fields.map(render)}
          </fieldset>
        ) : (
          <div key="top" className="setting-top">
            {group.fields.map(render)}
          </div>
        ),
      )}
      <div className="settings-actions">
        <button
          className="primary-button"
          disabled={!online || !formState.isDirty || formState.isSubmitting}
        >
          Save
        </button>
        <button
          type="button"
          className="secondary-button"
          disabled={!formState.isDirty}
          onClick={() => reset(toForm(section, value))}
        >
          Discard changes
        </button>
      </div>
    </form>
  );
}
