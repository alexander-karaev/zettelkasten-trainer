export function idempotencyKey(prefix: string): string {
  const random = crypto.getRandomValues(new Uint32Array(2)).join("-");
  return `${prefix}-${Date.now()}-${random}`;
}

export function pendingMutationKey(
  prefix: string,
  fingerprint: string,
  storage: Storage | null | undefined = globalThis.sessionStorage,
  makeKey: (prefix: string) => string = idempotencyKey,
): string {
  const cacheKey = pendingStorageKey(prefix, fingerprint);
  const existing = readPendingKey(storage, cacheKey);
  if (existing) {
    return existing;
  }
  const key = makeKey(prefix);
  writePendingKey(storage, cacheKey, key);
  return key;
}

export function clearPendingMutationKey(
  prefix: string,
  fingerprint: string,
  key: string,
  storage: Storage | null | undefined = globalThis.sessionStorage,
): void {
  const cacheKey = pendingStorageKey(prefix, fingerprint);
  if (readPendingKey(storage, cacheKey) === key) {
    removePendingKey(storage, cacheKey);
  }
}

function pendingStorageKey(prefix: string, fingerprint: string): string {
  return `trainer.pending.${prefix}.${fingerprint}`;
}

function readPendingKey(storage: Storage | null | undefined, key: string): string | null {
  try {
    return storage ? storage.getItem(key) : null;
  } catch {
    return null;
  }
}

function writePendingKey(storage: Storage | null | undefined, key: string, value: string): void {
  try {
    storage?.setItem(key, value);
  } catch {
    // Disabled browser storage should not block the user action.
  }
}

function removePendingKey(storage: Storage | null | undefined, key: string): void {
  try {
    storage?.removeItem(key);
  } catch {
    // Disabled browser storage should not block the user action.
  }
}

export interface ApiJsonOptions {
  method?: string;
  body?: unknown;
  headers?: Record<string, string>;
}

export async function apiJson<T = any>(path: string, options: ApiJsonOptions = {}): Promise<T> {
  const response = await fetch(path, {
    method: options.method || "GET",
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
  });
  const payload = await response.json();
  if (!response.ok) {
    throw new Error(payload.error || `Request failed: ${response.status}`);
  }
  return payload;
}

export interface StreamEvent {
  type: string;
  [key: string]: unknown;
}

// Splits SSE text into events as it arrives, in whatever chunks it arrives.
function sseParser(onEvent: (event: StreamEvent) => void) {
  let buffer = "";
  let completed = false;
  return {
    push(text: string) {
      buffer += text;
      const parts = buffer.split(/\r?\n\r?\n/);
      buffer = parts.pop() || "";
      for (const part of parts) {
        const dataLine = part.split(/\r?\n/).find((line) => line.startsWith("data: "));
        if (dataLine) {
          const event = JSON.parse(dataLine.slice(6)) as StreamEvent;
          if (event.type === "error") throw new Error((event.error as string) || "Tutor stream failed");
          if (event.type === "message_completed") completed = true;
          onEvent(event);
        }
      }
    },
    get completed() {
      return completed;
    },
  };
}

export interface ApiStreamOptions {
  // Called with 0..1 as the request body uploads. Passing it sends the request with
  // XMLHttpRequest, since fetch can't report upload progress -- worth it only for attachments.
  onUploadProgress?: (fraction: number) => void;
}

export async function apiStream(
  path: string,
  body: unknown,
  onEvent: (event: StreamEvent) => void,
  options: ApiStreamOptions = {},
): Promise<void> {
  if (options.onUploadProgress) return xhrStream(path, body, onEvent, options.onUploadProgress);
  const response = await fetch(path, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  });
  if (!response.ok || !response.body) {
    const payload = await response.json().catch(() => ({}));
    throw new Error((payload as { error?: string }).error || "Stream request failed");
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  const parser = sseParser(onEvent);
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      parser.push(decoder.decode(value, { stream: true }));
    }
    if (!parser.completed) throw new Error("Tutor stream ended before the response completed");
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

// The same stream as apiStream's fetch path, over XMLHttpRequest so the upload can be watched.
// responseText grows as the server streams, so each progress event parses only the new tail.
function xhrStream(
  path: string,
  body: unknown,
  onEvent: (event: StreamEvent) => void,
  onUploadProgress: (fraction: number) => void,
): Promise<void> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const parser = sseParser(onEvent);
    let parsedLength = 0;
    let settled = false;
    const fail = (error: unknown) => {
      if (settled) return;
      settled = true;
      xhr.abort();
      reject(error);
    };
    const parseNew = () => {
      try {
        parser.push(xhr.responseText.slice(parsedLength));
        parsedLength = xhr.responseText.length;
      } catch (error) {
        fail(error);
      }
    };
    xhr.open("POST", path);
    xhr.setRequestHeader("Content-Type", "application/json");
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) onUploadProgress(event.loaded / event.total);
    };
    xhr.upload.onload = () => onUploadProgress(1);
    xhr.onprogress = () => {
      if (xhr.status >= 200 && xhr.status < 300) parseNew();
    };
    xhr.onload = () => {
      if (settled) return;
      if (xhr.status < 200 || xhr.status >= 300) {
        let message: string | undefined;
        try {
          message = (JSON.parse(xhr.responseText) as { error?: string }).error;
        } catch {
          // Not a JSON error body.
        }
        fail(new Error(message || "Stream request failed"));
        return;
      }
      parseNew();
      if (settled) return;
      if (!parser.completed) {
        fail(new Error("Tutor stream ended before the response completed"));
        return;
      }
      settled = true;
      resolve();
    };
    // Same error fetch throws for a network failure, so callers treat both paths alike.
    xhr.onerror = () => fail(new TypeError("Failed to fetch"));
    xhr.send(JSON.stringify(body));
  });
}
