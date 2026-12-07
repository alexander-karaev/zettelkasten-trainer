import * as React from "react";
import { QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useErrorHandler } from "@/state/ErrorContext";

// Mutation errors are already handled per-call-site (each hook's onError shows a specific
// message). Query errors (e.g. a deck-detail fetch failing) have no other call site to catch
// them, so they need this one global handler -- otherwise they'd fail silently instead of
// surfacing like the old app's "any failed request shows an error" behavior.
export function QueryProvider({ children }: { children: React.ReactNode }) {
  const { showError } = useErrorHandler();
  const [client] = React.useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            retry: 1,
            refetchOnWindowFocus: false,
          },
        },
        queryCache: new QueryCache({
          onError: (error) => {
            // A TypeError from a failed fetch call is specifically a network-level failure -- it
            // can't reach the server at all -- as opposed to an HTTP error response, which throws
            // a plain Error instead (trainerTransport.ts). useOnlineStatus.ts already uses this exact
            // check as the offline signal itself; any query hitting it (not just the health
            // queries that originally prompted this -- a deck/concept fetch that lost an offline
            // cache race, for instance) means the dedicated "Offline" banner already explains
            // what happened, so a second alarm popup on top of it is redundant, not informative.
            // An HTTP error response is still unexpected and surfaces normally, same as a mutation.
            if (error instanceof TypeError) return;
            showError(error);
          },
        }),
      }),
  );
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}
