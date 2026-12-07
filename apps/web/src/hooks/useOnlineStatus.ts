import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import * as api from "@/lib/api";

const HEALTH_POLL_MS = 15000;

// navigator.onLine alone is unreliable (true on a captive portal, or on a LAN with no real
// internet), so this also polls /api/health -- the same endpoint the rest of the app already
// polls via useSession's refetchInterval pattern. A network-level fetch failure (TypeError --
// the request never reached the server at all) means offline; an HTTP error response means the
// server is reachable but unhappy, which is a different problem and not treated as offline here.
//
// Deliberately reads reachability from react-query's own shared cache (the query's `error`)
// rather than mirroring it into a local useState: many components call this hook, and react-query
// already dedupes multiple observers of the same key onto one canonical cache entry -- any local
// useState per call site would instead desync into independent, racing copies of "are we online."
export function useOnlineStatus(): boolean {
  const [browserOnline, setBrowserOnline] = useState(() => (typeof navigator === "undefined" ? true : navigator.onLine));

  useEffect(() => {
    function handleOnline() {
      setBrowserOnline(true);
    }
    function handleOffline() {
      setBrowserOnline(false);
    }
    window.addEventListener("online", handleOnline);
    window.addEventListener("offline", handleOffline);
    return () => {
      window.removeEventListener("online", handleOnline);
      window.removeEventListener("offline", handleOffline);
    };
  }, []);

  const { error } = useQuery({
    // The same cache entry App reads service problems from, so this one poll
    // drives both offline detection and the service-problem block.
    queryKey: ["health"],
    queryFn: api.getHealth,
    retry: false,
    refetchInterval: HEALTH_POLL_MS,
  });

  const serverReachable = !(error instanceof TypeError);
  return browserOnline && serverReachable;
}
