import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import * as api from "@/lib/api";
import * as offlineStore from "@/lib/offlineStore";
import { pendingMutationKey, clearPendingMutationKey } from "@/lib/trainerTransport";
import type { Deck } from "@/lib/types";
import { useAppState } from "@/state/AppStateContext";
import { useErrorHandler } from "@/state/ErrorContext";

export function useDecks() {
  return useQuery({
    queryKey: ["decks"],
    // Falls back to the last Sync's snapshot when the live request can't even reach the
    // server -- same pattern as useAllConcepts() in useConcepts.ts. Without this, a reload while
    // offline leaves `decks` empty forever, so App.tsx's auto-select effect never runs and the
    // previously-prepared deck has nothing to select it with. Gated on TypeError specifically (a
    // network-level failure, matching useOnlineStatus()'s own check) -- now that the cache is kept
    // continuously warm by useAutoSync, falling back on *any* error would mask a real
    // HTTP error response (the server reachable but unhappy) behind stale cached data instead of
    // surfacing it.
    queryFn: async () => {
      try {
        return (await api.listDecks()).decks;
      } catch (error) {
        if (!(error instanceof TypeError)) throw error;
        const cached = await offlineStore.getAllCachedDecks();
        if (cached.length > 0) return cached;
        throw error;
      }
    },
  });
}

export function useCreateDeck() {
  const queryClient = useQueryClient();
  const { showError } = useErrorHandler();
  return useMutation({
    mutationFn: async (title: string) => {
      const fingerprint = title;
      const key = pendingMutationKey("deck", fingerprint);
      const result = await api.createDeck(title, key);
      clearPendingMutationKey("deck", fingerprint, key);
      return result.deck;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["decks"] });
    },
    onError: showError,
  });
}

export function useDeleteDeck() {
  const queryClient = useQueryClient();
  const { showError } = useErrorHandler();
  const { selectedDeckIdRef, setSelectedDeckId } = useAppState();
  return useMutation({
    mutationFn: async (deckId: string) => {
      const fingerprint = deckId;
      const key = pendingMutationKey("delete-deck", fingerprint);
      const result = await api.deleteDeck(deckId, key);
      clearPendingMutationKey("delete-deck", fingerprint, key);
      return result.deck;
    },
    onSuccess: (_deck, deckId) => {
      // Remove the deleted deck from the cache synchronously, in the same tick as deselecting it
      // below. Otherwise the "auto-select first deck" effect in App.tsx can read the still-stale
      // decks list (invalidateQueries alone only schedules a refetch) and immediately reselect the
      // very deck that was just deleted, sending every deck-scoped query into a "Deck not found"
      // loop that resurfaces on each retry/remount even after the error is dismissed.
      queryClient.setQueryData<Deck[]>(["decks"], (old) => old?.filter((deck) => deck.deck_id !== deckId));
      queryClient.removeQueries({ queryKey: ["deck", deckId] });
      if (selectedDeckIdRef.current === deckId) {
        setSelectedDeckId(null);
      }
      queryClient.invalidateQueries({ queryKey: ["decks"] });
    },
    onError: showError,
  });
}
