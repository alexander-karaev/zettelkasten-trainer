// A pie that fills clockwise as an attachment uploads, laid over its thumbnail.
export function UploadPie({ fraction }: { fraction: number }) {
  const percent = Math.round(Math.min(1, Math.max(0, fraction)) * 100);
  return (
    <div
      className="absolute inset-0 flex items-center justify-center rounded bg-[hsl(var(--background)/0.6)]"
      role="progressbar"
      aria-label="Uploading"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={percent}
      data-testid="upload-progress"
    >
      <div
        className="h-6 w-6 rounded-full border-2 border-[hsl(var(--primary))]"
        style={{ background: `conic-gradient(hsl(var(--primary)) ${percent}%, transparent 0)` }}
      />
    </div>
  );
}

// Three blinking dots: the tutor has the message and is working on a reply.
export function ThinkingDots() {
  return (
    <span className="inline-flex gap-1 align-middle" aria-label="Tutor is thinking" data-testid="tutor-thinking">
      {[0, 200, 400].map((delay) => (
        <span
          key={delay}
          className="h-1.5 w-1.5 animate-pulse rounded-full bg-[hsl(var(--muted-foreground))]"
          style={{ animationDelay: `${delay}ms` }}
        />
      ))}
    </span>
  );
}
