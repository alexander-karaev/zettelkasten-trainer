import { beforeEach, describe, expect, test, vi } from "vitest";

vi.mock("@/lib/api");
vi.mock("@/lib/offlineStore");

import * as api from "@/lib/api";
import * as offlineStore from "@/lib/offlineStore";
import type { PendingAction } from "@/lib/offlineStore";
import { syncOfflineQueue, type RatePayload } from "./offlineSync";

function rating(id: string, payload: Partial<RatePayload> = {}): PendingAction {
  return {
    id,
    type: "rate",
    payload: {
      deck_id: "deck-1",
      session_id: "session-1",
      based_on_attempts: 0,
      concept_id: "c1",
      concept_title: "Photosynthesis",
      question_id: "q1",
      label: "Good",
      ...payload,
    },
    created_at: "2026-01-01T00:00:00Z",
  };
}

describe("syncOfflineQueue", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(offlineStore.removePendingAction).mockResolvedValue(undefined);
  });

  test("replays a rating by question, with its session and review count, and removes it", async () => {
    vi.mocked(offlineStore.getPendingActions).mockResolvedValue([rating("key-1")]);
    vi.mocked(api.rateOfflineQuestion).mockResolvedValue({ outcome: "applied" });

    const result = await syncOfflineQueue();

    expect(result).toEqual({ succeeded: 1, dropped: [], stoppedOnError: false });
    expect(api.rateOfflineQuestion).toHaveBeenCalledWith(
      "deck-1",
      { session_id: "session-1", question_id: "q1", label: "Good", based_on_attempts: 0 },
      "key-1",
    );
    expect(offlineStore.removePendingAction).toHaveBeenCalledWith("key-1");
  });

  test("a rating the server declines is removed and reported, and replay carries on", async () => {
    vi.mocked(offlineStore.getPendingActions).mockResolvedValue([
      rating("key-1"),
      rating("key-2", { concept_id: "c2", concept_title: "Mitosis", question_id: "q2" }),
    ]);
    vi.mocked(api.rateOfflineQuestion)
      .mockResolvedValueOnce({ outcome: "superseded" })
      .mockResolvedValueOnce({ outcome: "applied" });

    const result = await syncOfflineQueue();

    expect(result.succeeded).toBe(1);
    expect(result.dropped).toEqual([{ conceptTitle: "Photosynthesis", reason: "superseded" }]);
    expect(offlineStore.removePendingAction).toHaveBeenCalledWith("key-1");
    expect(offlineStore.removePendingAction).toHaveBeenCalledWith("key-2");
  });

  test("a rating queued before sessions were synced replays without a conflict check", async () => {
    const legacy = rating("key-1");
    const payload = legacy.payload as RatePayload;
    delete payload.session_id;
    delete payload.based_on_attempts;
    vi.mocked(offlineStore.getPendingActions).mockResolvedValue([legacy]);
    vi.mocked(api.rateOfflineQuestion).mockResolvedValue({ outcome: "applied" });

    await syncOfflineQueue();

    expect(api.rateOfflineQuestion).toHaveBeenCalledWith(
      "deck-1",
      { session_id: null, question_id: "q1", label: "Good" },
      "key-1",
    );
  });

  test("a genuine API error stops replay and leaves everything from that point queued", async () => {
    const first: PendingAction = {
      id: "key-1",
      type: "create_concept",
      payload: { deck_id: "deck-1", title: "A", markdown: "Body" },
      created_at: "2026-01-01T00:00:00Z",
    };
    const second: PendingAction = {
      id: "key-2",
      type: "create_concept",
      payload: { deck_id: "deck-1", title: "B", markdown: "Body" },
      created_at: "2026-01-01T00:00:01Z",
    };
    vi.mocked(offlineStore.getPendingActions).mockResolvedValue([first, second]);
    vi.mocked(api.createConcept).mockRejectedValue(new Error("network down"));

    const result = await syncOfflineQueue();

    expect(result.succeeded).toBe(0);
    expect(result.stoppedOnError).toBe(true);
    expect(offlineStore.removePendingAction).not.toHaveBeenCalled();
    expect(api.createConcept).toHaveBeenCalledTimes(1); // never attempted the second action
  });
});
