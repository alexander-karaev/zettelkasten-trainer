import { afterEach, expect, test, vi } from "vitest";
import { apiStream, type StreamEvent } from "./trainerTransport";

// A scripted stand-in for XMLHttpRequest: the test drives upload progress and the response
// text the way a browser would, as the request uploads and the server streams.
class FakeXhr {
  static last: FakeXhr;
  status = 0;
  responseText = "";
  upload: { onprogress?: (e: { lengthComputable: boolean; loaded: number; total: number }) => void; onload?: () => void } = {};
  onprogress?: () => void;
  onload?: () => void;
  onerror?: () => void;
  sentBody: string | null = null;
  aborted = false;
  constructor() {
    FakeXhr.last = this;
  }
  open() {}
  setRequestHeader() {}
  send(body: string) {
    this.sentBody = body;
  }
  abort() {
    this.aborted = true;
  }
  receive(text: string) {
    this.status = 200;
    this.responseText += text;
    this.onprogress?.();
  }
  finish(status = 200) {
    this.status = status;
    this.onload?.();
  }
}

afterEach(() => {
  vi.unstubAllGlobals();
});

const frame = (event: object) => `data: ${JSON.stringify(event)}\n\n`;

function start() {
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
  const progress: number[] = [];
  const events: StreamEvent[] = [];
  const done = apiStream("/test", { a: 1 }, (event) => events.push(event), {
    onUploadProgress: (fraction) => progress.push(fraction),
  });
  return { xhr: FakeXhr.last, progress, events, done };
}

test("reports upload progress, then parses events as the response streams in", async () => {
  const { xhr, progress, events, done } = start();
  expect(xhr.sentBody).toBe('{"a":1}');
  xhr.upload.onprogress?.({ lengthComputable: true, loaded: 25, total: 100 });
  xhr.upload.onprogress?.({ lengthComputable: true, loaded: 100, total: 100 });
  xhr.upload.onload?.();
  expect(progress).toEqual([0.25, 1, 1]);

  xhr.receive(frame({ type: "job_started" }));
  expect(events.map((e) => e.type)).toEqual(["job_started"]);
  const delta = frame({ type: "text_delta", text: "Hi" });
  xhr.receive(delta.slice(0, 10)); // a frame split across two network chunks
  xhr.receive(delta.slice(10) + frame({ type: "message_completed", text: "Hi" }));
  xhr.finish();
  await done;
  expect(events.map((e) => e.type)).toEqual(["job_started", "text_delta", "message_completed"]);
  expect(events[1].text).toBe("Hi");
});

test("an HTTP error rejects with the server's error message", async () => {
  const { xhr, done } = start();
  xhr.responseText = '{"error":"Try again"}';
  xhr.finish(503);
  await expect(done).rejects.toThrow("Try again");
});

test("an SSE error event rejects and stops the request", async () => {
  const { xhr, done } = start();
  xhr.receive(frame({ type: "error", error: "Generation failed" }));
  await expect(done).rejects.toThrow("Generation failed");
  expect(xhr.aborted).toBe(true);
});

test("a network failure rejects with a TypeError, like fetch, so it reads as offline", async () => {
  const { xhr, done } = start();
  xhr.onerror?.();
  await expect(done).rejects.toBeInstanceOf(TypeError);
});

test("a stream that ends before message_completed is an error", async () => {
  const { xhr, done } = start();
  xhr.receive(frame({ type: "text_delta", text: "Partial" }));
  xhr.finish();
  await expect(done).rejects.toThrow(/before.*complet/i);
});
