import { describe, expect, test } from "vitest";
import { clearPendingMutationKey, pendingMutationKey } from "./trainerTransport";

class MemoryStorage implements Storage {
  private values = new Map<string, string>();
  get length() {
    return this.values.size;
  }
  clear(): void {
    this.values.clear();
  }
  key(index: number): string | null {
    return Array.from(this.values.keys())[index] ?? null;
  }
  getItem(key: string): string | null {
    return this.values.get(key) ?? null;
  }
  setItem(key: string, value: string): void {
    this.values.set(key, value);
  }
  removeItem(key: string): void {
    this.values.delete(key);
  }
}

describe("pendingMutationKey", () => {
  test("reuses the same key for the same pending action", () => {
    const storage = new MemoryStorage();
    let index = 0;
    const makeKey = () => `attempt-${++index}`;

    const first = pendingMutationKey("attempt", "session:question:answer", storage, makeKey);
    const second = pendingMutationKey("attempt", "session:question:answer", storage, makeKey);

    expect(first).toBe("attempt-1");
    expect(second).toBe(first);
    expect(index).toBe(1);
  });

  test("clearPendingMutationKey only clears the matching completed action", () => {
    const storage = new MemoryStorage();

    const first = pendingMutationKey("attempt", "session:question:answer", storage, () => "attempt-1");
    clearPendingMutationKey("attempt", "session:question:answer", "stale-key", storage);
    expect(pendingMutationKey("attempt", "session:question:answer", storage, () => "attempt-2")).toBe(first);

    clearPendingMutationKey("attempt", "session:question:answer", first, storage);
    expect(pendingMutationKey("attempt", "session:question:answer", storage, () => "attempt-2")).toBe("attempt-2");
  });

  test("pending key storage failures fall back to fresh keys", () => {
    const storage: Storage = {
      length: 0,
      clear() {},
      key: () => null,
      getItem() {
        throw new Error("storage unavailable");
      },
      setItem() {
        throw new Error("storage unavailable");
      },
      removeItem() {
        throw new Error("storage unavailable");
      },
    };

    expect(pendingMutationKey("attempt", "fingerprint", storage, () => "attempt-1")).toBe("attempt-1");
    expect(() => clearPendingMutationKey("attempt", "fingerprint", "attempt-1", storage)).not.toThrow();
  });
});
