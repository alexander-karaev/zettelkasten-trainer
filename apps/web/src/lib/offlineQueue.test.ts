import { describe, expect, test } from "vitest";
import {
  advanceToNext,
  answerCurrent,
  clearCurrent,
  currentItem,
  isComplete,
  newQueueState,
  ratePresented,
} from "./offlineQueue";

// Mirrors tests/test_session_queue.py's scenarios exactly, so both the Python original and this
// port are checked against the same fixtures.
describe("offlineQueue", () => {
  test("Again reuses the same question after two other presentations", () => {
    let state = newQueueState([
      { concept_id: "c1", question_id: "q1" },
      { concept_id: "c2", question_id: "q2" },
      { concept_id: "c3", question_id: "q3" },
    ]);

    let item;
    [item, state] = advanceToNext(state);
    expect(item?.question_id).toBe("q1");
    state = answerCurrent(state, "Again");
    [item, state] = advanceToNext(state);
    expect(item?.question_id).toBe("q2");
    state = answerCurrent(state, "Good");
    [item, state] = advanceToNext(state);
    expect(item?.question_id).toBe("q3");
    state = answerCurrent(state, "Good");

    [item, state] = advanceToNext(state);
    expect(item?.question_id).toBe("q1");
    expect(item?.source).toBe("retry");
  });

  test("a retry returns immediately when no ordinary work remains", () => {
    let state = newQueueState([{ concept_id: "c1", question_id: "q1" }]);
    let item;
    [item, state] = advanceToNext(state);
    state = answerCurrent(state, "Again");
    [item, state] = advanceToNext(state);
    expect(item?.question_id).toBe("q1");
  });

  test("elapsed time can make a queued retry eligible", () => {
    const now = new Date();
    const old = new Date(now.getTime() - 3 * 60 * 1000).toISOString();
    const state = newQueueState(
      [{ concept_id: "c2", question_id: "q2" }],
      [{ concept_id: "c1", question_id: "q1", enqueued_at: old, presented_count_at_enqueue: 0 }],
    );
    const [item] = advanceToNext(state, now.toISOString());
    expect(item?.question_id).toBe("q1");
  });

  test("current item is read-only and advance requires no current", () => {
    let state = newQueueState([{ concept_id: "c1", question_id: "q1" }]);
    let item;
    [item, state] = advanceToNext(state);

    expect(currentItem(state)).toEqual(item);
    expect(() => advanceToNext(state)).toThrow();
  });

  test("clear current does not resolve or retry the item", () => {
    let state = newQueueState([{ concept_id: "c1", question_id: "q1" }]);
    [, state] = advanceToNext(state);

    state = clearCurrent(state);

    expect(currentItem(state)).toBeNull();
    expect(state.reviewed_concept_ids).toEqual([]);
    expect(state.resolved_question_ids).toEqual([]);
    expect(state.retries).toEqual([]);
  });

  test("rate presented can requeue a past, no-longer-current presentation", () => {
    let state = newQueueState([
      { concept_id: "c1", question_id: "q1" },
      { concept_id: "c2", question_id: "q2" },
    ]);
    let first, second;
    [first, state] = advanceToNext(state);
    state = clearCurrent(state);
    [second, state] = advanceToNext(state);

    state = ratePresented(state, first!, "Again");

    expect(currentItem(state)).toEqual(second);
    expect(state.retries[0].question_id).toBe("q1");
  });

  test("a session is complete only once both queues are empty", () => {
    expect(isComplete(newQueueState([]))).toBe(true);
    expect(isComplete(newQueueState([{ concept_id: "c1", question_id: "q1" }]))).toBe(false);
  });
});
