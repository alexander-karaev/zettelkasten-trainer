import { useCallback, useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { countPendingActions } from "@/lib/offlineStore";
import { OFFLINE_SESSIONS_CHANGED, syncAll, type DroppedRating, type SyncResult } from "@/lib/offlineSync";
import { useErrorHandler } from "@/state/ErrorContext";

const AUTO_SYNC_INTERVAL_MS = 5 * 60 * 1000;

function droppedMessage(dropped: DroppedRating[]): string {
  const titles = dropped.map((rating) => `"${rating.conceptTitle}"`).join(", ");
  return (
    `${dropped.length} offline rating(s) weren't applied because the server already had a newer review, ` +
    `or the card had left the session: ${titles}.`
  );
}

// Runs the one sync (offlineSync.ts's syncAll) and folds its outcome into the UI: refreshes every
// query once something changed, and reports offline ratings the server declined (it wins
// conflicts). `quiet` is for background runs: a failure there isn't worth an error
// popup, just a reason to try again next time.
export function useSyncRunner() {
  const queryClient = useQueryClient();
  const { showError } = useErrorHandler();
  const [isSyncing, setIsSyncing] = useState(false);

  const run = useCallback(
    async ({ quiet }: { quiet: boolean }): Promise<SyncResult | null> => {
      setIsSyncing(true);
      try {
        const result = await syncAll();
        if (result.succeeded > 0 || result.refreshed) await queryClient.invalidateQueries();
        if (result.dropped.length > 0) showError(new Error(droppedMessage(result.dropped)));
        else if (result.stoppedOnError && !quiet) {
          showError(new Error("Sync stopped partway through; the rest stays queued and will be retried."));
        }
        return result;
      } catch (error) {
        if (!quiet) showError(error);
        return null;
      } finally {
        setIsSyncing(false);
      }
    },
    [queryClient, showError],
  );

  return { run, isSyncing };
}

// Keeps every deck's offline session fresh without anyone remembering to press Sync: on load while
// online, the moment the connection comes back (which also replays whatever was rated offline),
// and every few minutes while online. Returns how many offline actions are still waiting to sync.
export function useAutoSync(online: boolean): number {
  const { run } = useSyncRunner();
  const [pendingCount, setPendingCount] = useState(0);

  useEffect(() => {
    const recount = () => {
      countPendingActions()
        .then(setPendingCount)
        .catch(() => {});
    };
    recount();
    window.addEventListener(OFFLINE_SESSIONS_CHANGED, recount);
    return () => window.removeEventListener(OFFLINE_SESSIONS_CHANGED, recount);
  }, [online]);

  useEffect(() => {
    if (!online) return;
    const syncNow = () => {
      run({ quiet: true }).finally(() => {
        countPendingActions()
          .then(setPendingCount)
          .catch(() => {});
      });
    };
    syncNow();
    const interval = setInterval(syncNow, AUTO_SYNC_INTERVAL_MS);
    return () => clearInterval(interval);
  }, [online, run]);

  return pendingCount;
}
