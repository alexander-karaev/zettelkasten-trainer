import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import * as api from "@/lib/api";
import { idempotencyKey, pendingMutationKey, clearPendingMutationKey } from "@/lib/trainerTransport";
import { importConceptFiles, readOrgFilesRecursively } from "@/lib/conceptImport";
import * as offlineStore from "@/lib/offlineStore";
import type { AssetRef, Concept } from "@/lib/types";
import { useOnlineStatus } from "@/hooks/useOnlineStatus";
import { useErrorHandler } from "@/state/ErrorContext";
import { useFeedback } from "@/state/FeedbackContext";

export function useDeckDetail(deckId: string | null) {
  return useQuery({
    queryKey: ["deck", deckId],
    // Same fallback pattern as useAllConcepts()/useDecks(): without this, ConceptPanel's concept
    // list (sourced entirely from this query's `concepts`) silently renders empty after a reload
    // while offline, even though both the deck and its concepts are sitting in offlineStore from
    // the "prepare for offline" snapshot.
    queryFn: async () => {
      try {
        return await api.getDeck(deckId as string);
      } catch (error) {
        // Gated on TypeError (genuinely offline), not any error -- see useDecks.ts for why this
        // matters now that useAutoSync keeps the cache warm even while online.
        if (!(error instanceof TypeError)) throw error;
        const [decks, concepts] = await Promise.all([offlineStore.getAllCachedDecks(), offlineStore.getAllCachedConcepts()]);
        const deck = decks.find((candidate) => candidate.deck_id === deckId);
        if (!deck) throw error;
        return { deck, concepts: concepts.filter((concept) => concept.deck_id === deckId) };
      }
    },
    enabled: Boolean(deckId),
  });
}

export function useCreateConcept(deckId: string | null) {
  const queryClient = useQueryClient();
  const { showError } = useErrorHandler();
  const { setFeedback } = useFeedback();
  const online = useOnlineStatus();
  return useMutation({
    mutationFn: async ({
      title,
      markdown,
      attachments,
    }: {
      title: string;
      markdown: string;
      attachments?: AssetRef[];
    }): Promise<{ concept_id: string; queuedOffline?: true }> => {
      if (!deckId) throw new Error("Select or create a deck first");
      if (!online) {
        // No temporary-id reconciliation attempted (same tradeoff as a promote-to-roam queued
        // offline): the real concept_id only exists once this replays, so it isn't
        // optimistically added to any list -- just queued, with feedback saying so.
        await offlineStore.addPendingAction({
          id: idempotencyKey("concept"),
          type: "create_concept",
          payload: { deck_id: deckId, title, markdown, attachments },
          created_at: new Date().toISOString(),
        });
        return { concept_id: "", queuedOffline: true };
      }
      const fingerprint = `${deckId}:${title}:${markdown}`;
      const key = pendingMutationKey("concept", fingerprint);
      const result = await api.createConcept(deckId, title, markdown, key, attachments);
      clearPendingMutationKey("concept", fingerprint, key);
      return result.concept;
    },
    onSuccess: (result) => {
      if (result.queuedOffline) {
        setFeedback("Offline -- concept queued, will be created once you're back online.");
        return;
      }
      queryClient.invalidateQueries({ queryKey: ["deck", deckId] });
      queryClient.invalidateQueries({ queryKey: ["decks"] });
      setFeedback("Concept saved; question generation queued.");
    },
    onError: showError,
  });
}

export function useUpdateConcept(conceptId: string | null) {
  const queryClient = useQueryClient();
  const { showError } = useErrorHandler();
  const { setFeedback } = useFeedback();
  const online = useOnlineStatus();
  return useMutation({
    mutationFn: async ({
      title,
      markdown,
      attachments,
    }: {
      title: string;
      markdown: string;
      attachments?: AssetRef[];
    }): Promise<Concept> => {
      if (!conceptId) throw new Error("No concept selected to edit");
      if (!online) {
        const cached = await offlineStore.getCachedConcept(conceptId);
        // Mirrors the server's own lock -- there is no round trip available
        // to catch this at replay time the way there is online, so the client has to enforce it.
        if (cached?.roam_node_id) {
          throw new Error("This concept was promoted to org-roam and can only be edited there now");
        }
        const updated: Concept = { ...(cached as Concept), title, markdown, updated_at: new Date().toISOString() };
        await offlineStore.addPendingAction({
          id: idempotencyKey("concept-update"),
          type: "update_concept",
          payload: { concept_id: conceptId, title, markdown, attachments },
          created_at: new Date().toISOString(),
        });
        // Optimistic, same as an online save -- there's no reason to make the user wait to see
        // their own edit just because the server call is deferred.
        await offlineStore.putCachedConcept(updated);
        queryClient.setQueryData(["concept", conceptId], updated);
        return updated;
      }
      const fingerprint = `${conceptId}:${title}:${markdown}`;
      const key = pendingMutationKey("concept-update", fingerprint);
      const result = await api.updateConcept(conceptId, title, markdown, key, attachments);
      clearPendingMutationKey("concept-update", fingerprint, key);
      return result.concept;
    },
    onSuccess: (concept) => {
      if (!online) {
        setFeedback("Offline -- edit queued, will sync once you're back online.");
        return;
      }
      queryClient.invalidateQueries({ queryKey: ["deck", concept.deck_id] });
      queryClient.invalidateQueries({ queryKey: ["decks"] });
      setFeedback("Concept updated; question generation queued.");
    },
    onError: showError,
  });
}

export function useAllConcepts() {
  return useQuery({
    queryKey: ["concepts"],
    // Falls back to the "prepare for offline" snapshot when the live request can't even reach the
    // server -- an HTTP-level error still throws normally, only a network failure falls back.
    queryFn: async () => {
      try {
        return (await api.listConcepts()).concepts;
      } catch (error) {
        if (!(error instanceof TypeError)) throw error;
        const cached = await offlineStore.getAllCachedConcepts();
        if (cached.length > 0) return cached;
        throw error;
      }
    },
  });
}

export function useConceptDetail(conceptId: string | null) {
  return useQuery({
    queryKey: ["concept", conceptId],
    queryFn: async () => {
      try {
        return (await api.getConcept(conceptId as string)).concept;
      } catch (error) {
        if (!(error instanceof TypeError)) throw error;
        const cached = await offlineStore.getCachedConcept(conceptId as string);
        if (cached) return cached;
        throw error;
      }
    },
    enabled: Boolean(conceptId),
  });
}

export function usePromoteConceptToRoamNode() {
  const queryClient = useQueryClient();
  const { showError } = useErrorHandler();
  const { setFeedback } = useFeedback();
  const online = useOnlineStatus();
  return useMutation({
    mutationFn: async (conceptId: string): Promise<{ concept_id: string; queuedOffline?: true }> => {
      if (!online) {
        // Mirrors the server's own guard: refuse rather than queue a promotion
        // that would lock this concept's editing with nowhere real to edit it, using the
        // Dropbox-configured flag cached at "prepare for offline" time.
        const health = queryClient.getQueryData<{ dropbox_configured: boolean }>(["health"]);
        if (!health?.dropbox_configured) {
          throw new Error("Promote to Roam requires Dropbox to be configured");
        }
        await offlineStore.addPendingAction({
          id: idempotencyKey("promote-concept-to-roam-node"),
          type: "promote_to_roam",
          payload: { concept_id: conceptId },
          created_at: new Date().toISOString(),
        });
        const cached = await offlineStore.getCachedConcept(conceptId);
        if (cached) {
          // Locks it locally right away, same as the server would the instant the real call
          // lands -- so no conflicting offline edit can be queued for it afterward.
          // roam_dropbox_sync_pending: 1 so the detail view shows "Syncing..." rather than the
          // permanent message -- accurate here, since the real sync hasn't happened yet either way.
          await offlineStore.putCachedConcept({ ...cached, roam_node_id: `pending:${conceptId}`, roam_dropbox_sync_pending: 1 });
        }
        return { concept_id: conceptId, queuedOffline: true };
      }
      const key = idempotencyKey("promote-concept-to-roam-node");
      const result = await api.promoteConceptToRoamNode(conceptId, key);
      return result.concept;
    },
    onSuccess: (result) => {
      if (result.queuedOffline) {
        queryClient.setQueryData(["concept", result.concept_id], (previous: Concept | undefined) =>
          previous ? { ...previous, roam_node_id: `pending:${result.concept_id}`, roam_dropbox_sync_pending: 1 } : previous,
        );
        setFeedback("Offline -- promotion queued, will sync once you're back online.");
        return;
      }
      queryClient.invalidateQueries({ queryKey: ["concept", result.concept_id] });
      queryClient.invalidateQueries({ queryKey: ["concepts"] });
      queryClient.invalidateQueries({ queryKey: ["deck"] });
      setFeedback("Concept promoted to a roam node; connect it from your roam folder.");
    },
    onError: showError,
  });
}

export function useAssignConceptToDeck() {
  const queryClient = useQueryClient();
  const { showError } = useErrorHandler();
  const { setFeedback } = useFeedback();
  return useMutation({
    mutationFn: async ({ conceptId, deckId }: { conceptId: string; deckId: string | null }) => {
      const fingerprint = `${conceptId}:${deckId ?? "none"}`;
      const key = pendingMutationKey("assign-concept-deck", fingerprint);
      const result = await api.assignConceptToDeck(conceptId, deckId, key);
      clearPendingMutationKey("assign-concept-deck", fingerprint, key);
      return result.concept;
    },
    onSuccess: (concept) => {
      queryClient.invalidateQueries({ queryKey: ["concepts"] });
      queryClient.invalidateQueries({ queryKey: ["decks"] });
      queryClient.invalidateQueries({ queryKey: ["deck"] }); // old and new deck's detail view, whichever is open
      setFeedback(concept.deck_id ? "Concept assigned to deck." : "Concept unassigned from any deck.");
    },
    onError: showError,
  });
}

export function useStartConceptEditChat() {
  const queryClient = useQueryClient();
  const { showError } = useErrorHandler();
  return useMutation({
    mutationFn: ({ conceptId, presentationId }: { conceptId: string; presentationId: string | null }) => {
      const key = idempotencyKey("concept-edit-chat");
      return api.startConceptEditChat(conceptId, presentationId, key);
    },
    // The new chat's editing_concept_id is what App checks to render the locked edit screen --
    // refetch immediately so it appears right away, not on whatever next query happens to run.
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["concept-chat-current"] });
    },
    onError: showError,
  });
}

export function useImportConceptFiles(deckId: string | null) {
  const queryClient = useQueryClient();
  const { showError } = useErrorHandler();
  return useMutation({
    mutationFn: async ({ files, enteredTitle }: { files: File[]; enteredTitle: string }) => {
      if (!deckId) throw new Error("Select or create a deck first");
      return importConceptFiles(files, enteredTitle, async ({ title, markdown }) => {
        const fingerprint = `${deckId}:${title}:${markdown}`;
        const key = pendingMutationKey("concept", fingerprint);
        await api.createConcept(deckId, title, markdown, key);
        clearPendingMutationKey("concept", fingerprint, key);
      });
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["deck", deckId] });
      queryClient.invalidateQueries({ queryKey: ["decks"] });
    },
    onError: showError,
  });
}

// Roam nodes with no linked concept yet -- the "No deck" rows the All Cards page merges in
// alongside concepts. Online-only for now:
// browsing and converting these is an organizing step, not the review-while-offline path, so a
// network failure here just means the page falls back to showing concepts alone, with no offline
// cache of its own.
export function useUnconvertedRoamNodes() {
  return useQuery({
    queryKey: ["roam-nodes", "unconverted"],
    queryFn: async () => (await api.listUnconvertedRoamNodes()).roam_nodes,
  });
}

// The only way a roam node becomes a concept now that direct .org-file import is disallowed in
// the concept panel -- assigning it a deck from the All Cards page.
export function useCreateConceptFromRoamNode() {
  const queryClient = useQueryClient();
  const { showError } = useErrorHandler();
  const { setFeedback } = useFeedback();
  return useMutation({
    mutationFn: async ({ nodeId, deckId }: { nodeId: string; deckId: string }) => {
      const fingerprint = `${nodeId}:${deckId}`;
      const key = pendingMutationKey("roam-node-assign-deck", fingerprint);
      const result = await api.createConceptFromRoamNode(nodeId, deckId, key);
      clearPendingMutationKey("roam-node-assign-deck", fingerprint, key);
      return result.concept;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["concepts"] });
      queryClient.invalidateQueries({ queryKey: ["decks"] });
      queryClient.invalidateQueries({ queryKey: ["deck"] });
      queryClient.invalidateQueries({ queryKey: ["roam-nodes", "unconverted"] });
      setFeedback("Roam note converted to a concept.");
    },
    onError: showError,
  });
}

// Indexes every .org file found anywhere under a chosen folder (not just the top-level, matching-
// extension ones that become concepts) as roam nodes, so the tutor can see the whole graph even for
// nodes the user never converts. Silent on failure -- this is a background enrichment step, not
// something that should block or alarm the user over an unrelated concept import succeeding.
export function useSyncRoamNodes() {
  return useMutation({
    mutationFn: async (files: File[] | FileList) => {
      const entries = await readOrgFilesRecursively(files);
      if (entries.length === 0) return { indexed_node_ids: [], affected_concept_ids: [] };
      return api.syncRoamNodes(entries, idempotencyKey("roam-sync"));
    },
  });
}
