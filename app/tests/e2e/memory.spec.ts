import { expect, test } from "@playwright/test";
import { api, authHeaders, getJson, mockOnly, signIn, startMock, stopMock } from "./support";

type Fact = { id: string; kind: string; key: string | null; content: string };
type Page<T> = { items: T[] };

test.beforeAll(() => startMock());
test.afterAll(stopMock);

test.beforeEach(async ({ page }) => {
  await signIn(page);
  await page.getByRole("link", { name: "Memory", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Memory" })).toBeVisible();
});

test("lists, filters and searches facts", async ({ page }) => {
  mockOnly(test, "seeded facts");
  const facts = page.getByLabel("Facts");
  await expect(facts).toContainText("VS Code");
  await expect(facts).toContainText("Prefers concise answers");

  await page.getByLabel("Filter memory kind").selectOption("profile");
  await expect(facts).toContainText("preferred_editor");
  await expect(facts).not.toContainText("Prefers concise answers");

  await page.getByLabel("Filter memory kind").selectOption("all");
  await page.getByLabel("Search memory").fill("dark mode");
  await expect(facts.getByRole("article")).toHaveCount(1);
  await expect(facts).toContainText("dark mode everywhere");

  await page.getByLabel("Search memory").fill("nothing like this");
  await expect(page.getByText("No facts match.")).toBeVisible();
});

test("creates, edits inline and deletes a fact (with confirmation)", async ({ page, request }) => {
  await page.getByLabel("Fact kind").selectOption("profile");
  await page.getByLabel("Fact key").fill("home_city");
  await page.getByLabel("Fact content").fill("Lives in Coimbatore");
  await page.getByRole("button", { name: "Add fact" }).click();
  const card = page.getByRole("article", { name: "Fact: Lives in Coimbatore" });
  await expect(card).toContainText("home_city");

  let stored = await getJson<Page<Fact>>(request, "/memory/facts?q=coimbatore");
  expect(stored.items.map((f) => [f.kind, f.key, f.content])).toEqual([
    ["profile", "home_city", "Lives in Coimbatore"],
  ]);

  await card.getByRole("button", { name: "Edit “Lives in Coimbatore”" }).click();
  await card.getByLabel("Edit fact").fill("Lives in Coimbatore, Tamil Nadu");
  await card.getByLabel("Edit key").fill("city");
  await card.getByRole("button", { name: "Save" }).click();
  const edited = page.getByRole("article", { name: "Fact: Lives in Coimbatore, Tamil Nadu" });
  await expect(edited).toContainText("city");
  stored = await getJson<Page<Fact>>(request, "/memory/facts?q=tamil");
  expect(stored.items[0]).toMatchObject({
    key: "city",
    content: "Lives in Coimbatore, Tamil Nadu",
  });

  // Cancelling the confirmation keeps the fact.
  await edited.getByRole("button", { name: /^Delete/ }).click();
  const dialog = page.getByRole("dialog", { name: "Delete this fact?" });
  await expect(dialog).toContainText("Lives in Coimbatore, Tamil Nadu");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(edited).toBeVisible();

  await edited.getByRole("button", { name: /^Delete/ }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Delete", exact: true }).click();
  await expect(edited).toHaveCount(0);
  stored = await getJson<Page<Fact>>(request, "/memory/facts?q=tamil");
  expect(stored.items).toEqual([]);
});

test("shows facts added elsewhere live (memory.updated)", async ({ page, request }) => {
  const created = await request.post(`${api}/memory/facts`, {
    headers: authHeaders(),
    data: { kind: "semantic", content: "Prefers filter coffee in the morning" },
  });
  expect(created.status()).toBe(201);
  await expect(page.getByRole("article", { name: /filter coffee/ })).toBeVisible();
  const fact = (await created.json()) as Fact;
  await request.delete(`${api}/memory/facts/${fact.id}`, { headers: authHeaders() });
  await expect(page.getByRole("article", { name: /filter coffee/ })).toHaveCount(0);
});
