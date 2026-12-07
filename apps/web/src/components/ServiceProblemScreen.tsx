import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import * as api from "@/lib/api";
import type { ServiceProblem } from "@/lib/api";

// Replaces the whole app while the server reports an open problem with Anthropic, the Git remote or
// Dropbox, or a finished session it couldn't grade, so a broken credential can't go unnoticed for weeks again. Distinct
// from losing the connection to the server itself, which App routes to offline mode instead.
// Retry asks the server to re-try just the failing services now; otherwise the worker does so on
// its own every ~60s, and the health poll unblocks the app as soon as one succeeds.
export function ServiceProblemScreen({ problems }: { problems: ServiceProblem[] }) {
  const queryClient = useQueryClient();
  const recheck = useMutation({
    mutationFn: api.recheckServices,
    onSuccess: (health) => queryClient.setQueryData(["health"], health),
  });

  return (
    <div className="space-y-4" data-testid="service-problem-screen" role="alert">
      <p className="text-sm">
        Something the server depends on is failing, so the app is blocked until it's resolved. Nothing you've done is
        lost.
      </p>
      {problems.map((problem) => (
        <Card key={problem.service} className="border-[hsl(var(--destructive))]" data-testid="service-problem">
          <CardHeader>
            <CardTitle className="text-[hsl(var(--destructive))]" data-testid="service-problem-label">
              {problem.label} is failing
            </CardTitle>
            <span className="text-xs text-[hsl(var(--muted-foreground))]">
              since {new Date(problem.failing_since).toLocaleString()}
            </span>
          </CardHeader>
          <CardContent className="space-y-2 text-sm">
            <p data-testid="service-problem-fix">{problem.fix}</p>
            <pre
              className="whitespace-pre-wrap break-words rounded bg-[hsl(var(--muted))] p-2 text-xs"
              data-testid="service-problem-error"
            >
              {problem.error}
            </pre>
          </CardContent>
        </Card>
      ))}
      <Button onClick={() => recheck.mutate()} disabled={recheck.isPending} data-testid="service-problem-retry-button">
        {recheck.isPending ? "Checking…" : "Retry now"}
      </Button>
      {recheck.isSuccess && recheck.data.service_problems.length > 0 && (
        <p className="text-xs text-[hsl(var(--muted-foreground))]" data-testid="service-problem-still-failing">
          Still failing.
        </p>
      )}
    </div>
  );
}
