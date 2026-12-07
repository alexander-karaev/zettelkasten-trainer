import { test, expect } from "./fixtures.js";

async function post(request, app, path, data, status = 201) {
  const response = await request.post(`${app.url}/api${path}`, { data });
  expect(response.status(), await response.text()).toBe(status);
  return response.json();
}

async function seed(request, app) {
  const { deck } = await post(request, app, "/decks", { title: "API deck", idempotency_key: "deck" });
  const { concept } = await post(request, app, "/concepts", {
    deck_id: deck.deck_id, title: "API concept", markdown: "API note", idempotency_key: "concept",
  });
  await app.worker();
  const { session } = await post(request, app, `/decks/${deck.deck_id}/sessions`, { idempotency_key: "session" }, 201);
  return { deck, concept, session };
}

test("HTTP create/update/delete preserves idempotency and nonempty deck protection", async ({ request, app }) => {
  const { deck } = await post(request, app, "/decks", { title: "Empty", idempotency_key: "deck" });
  const repeated = await post(request, app, "/decks", { title: "Empty", idempotency_key: "deck" });
  expect(repeated.deck.deck_id).toBe(deck.deck_id);
  const { concept } = await post(request, app, "/concepts", { deck_id: deck.deck_id, title: "Before", markdown: "Before body", idempotency_key: "concept" });
  const edit = await request.put(`${app.url}/api/concepts/${concept.concept_id}`, { data: { title: "After", markdown: "After body", idempotency_key: "edit" } });
  expect(edit.status()).toBe(200);
  const read = await request.get(`${app.url}/api/concepts/${concept.concept_id}`);
  expect((await read.json()).concept.markdown).toBe("After body");
  const blocked = await request.delete(`${app.url}/api/decks/${deck.deck_id}`, { data: { idempotency_key: "delete-nonempty" } });
  expect(blocked.status()).toBe(400);
  const { deck: empty } = await post(request, app, "/decks", { title: "Delete me", idempotency_key: "empty" });
  const deleted = await request.delete(`${app.url}/api/decks/${empty.deck_id}`, { data: { idempotency_key: "delete-empty" } });
  expect(deleted.status()).toBe(200);
  await app.worker("--rebuild-projection");
  expect(await app.query("SELECT title FROM concepts")).toEqual([{ title: "After" }]);
  expect(await app.query("SELECT * FROM decks")).toHaveLength(1);
});

test("review response hides reference answer until reveal and rejects invalid ratings without writes", async ({ request, app }) => {
  const { session } = await seed(request, app);
  expect(session.active_item.hidden_reference_answer).toBeUndefined();
  await post(request, app, `/sessions/${session.session_id}/ratings`, { label: "Excellent", idempotency_key: "bad-rating" }, 400);
  expect(await app.query("SELECT * FROM assessments")).toHaveLength(0);
  const revealed = await post(request, app, `/sessions/${session.session_id}/show-answer`, { idempotency_key: "reveal" }, 200);
  expect(revealed.session.active_item.hidden_reference_answer).toContain("API note");
  expect(await app.query("SELECT * FROM schedule_decisions")).toHaveLength(0);
});

for (const [answer, label, rating] of [["wrong", "Again", 1], ["hard", "Hard", 2], ["good", "Good", 3], ["easy", "Easy", 4]]) {
  test(`explicit HTTP answer evaluates ${label} and records one FSRS decision on replay`, async ({ request, app }) => {
    const { session, concept } = await seed(request, app);
    const body = { concept_id: concept.concept_id, question_id: session.active_item.question_id, answer_markdown: answer, idempotency_key: "answer" };
    const first = await post(request, app, `/sessions/${session.session_id}/attempts`, body);
    const repeated = await post(request, app, `/sessions/${session.session_id}/attempts`, body);
    expect(repeated.assessment.assessment_id).toBe(first.assessment.assessment_id);
    const rows = await app.query("SELECT * FROM schedule_decisions");
    expect(rows).toHaveLength(1);
    expect(JSON.parse(rows[0].next_state_json).last_rating).toBe(rating);
    expect(first.assessment.scheduling_signal.label).toBe(label);
  });
}

test("GET next is read-only and unknown resources return controlled errors", async ({ request, app }) => {
  const { session } = await seed(request, app);
  const before = await app.query("SELECT * FROM review_presentations");
  expect((await request.get(`${app.url}/api/sessions/${session.session_id}/next`)).status()).toBe(405);
  expect(await app.query("SELECT * FROM review_presentations")).toEqual(before);
  expect((await request.get(`${app.url}/api/does-not-exist`)).status()).toBe(404);
  expect((await request.get(`${app.url}/api/concepts/missing`)).status()).toBe(400);
});

for (const body of ["{broken", "[]", "null"]) {
  test(`malformed JSON object ${body} is a client error with no writes`, async ({ request, app }) => {
    const response = await request.post(`${app.url}/api/decks`, { data: body, headers: { "Content-Type": "application/json" } });
    expect(response.status()).toBe(400);
    expect(await app.query("SELECT * FROM decks")).toHaveLength(0);
  });
}
