import { afterEach, expect, test, vi } from "vitest";
import { apiStream, type StreamEvent } from "./trainerTransport";

afterEach(() => {
  vi.restoreAllMocks();
});

function mockStream(chunks: Uint8Array[]) {
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(chunk);
      controller.close();
    },
  });
  vi.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
  );
  return body;
}

const encode = (text: string) => new TextEncoder().encode(text);

test("SSE parser preserves Unicode across arbitrary network chunk boundaries", async () => {
  const bytes = encode(
    'event: text_delta\ndata: {"type":"text_delta","text":"日本語"}\n\nevent: message_completed\ndata: {"type":"message_completed","text":"日本語"}\n\n',
  );
  mockStream(Array.from(bytes, (byte) => Uint8Array.of(byte)));
  const events: StreamEvent[] = [];
  await apiStream("/test", {}, (event) => events.push(event));
  expect(events).toHaveLength(2);
  expect(events[0].text).toBe("日本語");
});

test("SSE error events reject the stream even with HTTP 200", async () => {
  mockStream([encode('event: error\ndata: {"type":"error","error":"Generation failed"}\n\n')]);
  await expect(apiStream("/test", {}, () => {})).rejects.toThrow(/Generation failed/);
});

test("SSE parser accepts CRLF frame separators", async () => {
  mockStream([encode('event: message_completed\r\ndata: {"type":"message_completed","text":"Done"}\r\n\r\n')]);
  const events: StreamEvent[] = [];
  await apiStream("/test", {}, (event) => events.push(event));
  expect(events).toHaveLength(1);
  expect(events[0].text).toBe("Done");
});

test("premature EOF is an error rather than a successful tutor reply", async () => {
  mockStream([encode('event: text_delta\ndata: {"type":"text_delta","text":"Partial"}\n\n')]);
  await expect(apiStream("/test", {}, () => {})).rejects.toThrow(/before.*complet/i);
});

test("stream reader lock is released after completion", async () => {
  const body = mockStream([encode('event: message_completed\ndata: {"type":"message_completed","text":"Done"}\n\n')]);
  await apiStream("/test", {}, () => {});
  expect(body.locked).toBe(false);
});
