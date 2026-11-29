import { describe, expect, it } from "vitest";
import type { components } from "../../src/api/schema";
import { applyFactEvent } from "../../src/features/memory/MemoryPage";

type Fact = components["schemas"]["Fact"];
const fact = (id: string, content = id): Fact => ({
  id,
  kind: "semantic",
  key: null,
  content,
  source: "user",
  source_ref: null,
  created_at: "2026-11-29T10:00:00Z",
  updated_at: "2026-11-29T10:00:00Z",
});
const all = () => true;

describe("memory.updated events", () => {
  it("adds, updates in place and deletes", () => {
    let list = [fact("a"), fact("b")];
    list = applyFactEvent(list, { op: "created", fact: fact("c") }, all);
    expect(list.map((f) => f.id)).toEqual(["c", "a", "b"]);
    list = applyFactEvent(list, { op: "updated", fact: fact("b", "B!") }, all);
    expect(list.map((f) => f.content)).toEqual(["c", "a", "B!"]);
    list = applyFactEvent(list, { op: "deleted", fact: fact("a") }, all);
    expect(list.map((f) => f.id)).toEqual(["c", "b"]);
  });

  it("removes a fact that no longer matches the filter", () => {
    const list = applyFactEvent([fact("a")], { op: "updated", fact: fact("a", "x") }, () => false);
    expect(list).toEqual([]);
  });
});
