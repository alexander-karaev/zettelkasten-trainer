import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ConceptDetailView } from "@/components/ConceptDetailView";
import { RoamViewer } from "@/components/RoamViewer";
import { useAllConcepts, useAssignConceptToDeck, useCreateConceptFromRoamNode, useUnconvertedRoamNodes } from "@/hooks/useConcepts";
import { useDecks } from "@/hooks/useDecks";
import { formatDate } from "@/lib/format";
import type { Concept, RoamNode } from "@/lib/types";

const UNASSIGNED_FILTER = "__unassigned__";
type SortOrder = "updated_desc" | "updated_asc" | "name_asc" | "name_desc";
type TriState = "any" | "yes" | "no";

// A concept and an unconverted roam node (one with no concept linked to it yet) both become one of
// these, so the list, filters, and sort can treat them uniformly. concept_id is null for a
// roam-only row -- that's what the deck dropdown below checks to decide whether changing it should
// reassign an existing concept or create a brand-new one from the roam node.
interface CardRow {
  card_id: string;
  concept_id: string | null;
  roam_node_id: string | null;
  title: string;
  updated_at: string;
  deck_id: string | null;
  deck_title: string | null;
}

function conceptToRow(concept: Concept): CardRow {
  return {
    card_id: concept.concept_id,
    concept_id: concept.concept_id,
    roam_node_id: concept.roam_node_id,
    title: concept.title,
    updated_at: concept.updated_at,
    deck_id: concept.deck_id,
    deck_title: concept.deck_title ?? null,
  };
}

function roamNodeToRow(node: RoamNode): CardRow {
  return {
    card_id: `roam:${node.node_id}`,
    concept_id: null,
    roam_node_id: node.node_id,
    title: node.title,
    updated_at: node.updated_at,
    deck_id: null,
    deck_title: null,
  };
}

function sortRows(rows: CardRow[], sortOrder: SortOrder): CardRow[] {
  const sorted = [...rows];
  switch (sortOrder) {
    case "updated_asc":
      return sorted.sort((a, b) => a.updated_at.localeCompare(b.updated_at));
    case "name_asc":
      return sorted.sort((a, b) => a.title.localeCompare(b.title));
    case "name_desc":
      return sorted.sort((a, b) => b.title.localeCompare(a.title));
    case "updated_desc":
    default:
      return sorted.sort((a, b) => b.updated_at.localeCompare(a.updated_at));
  }
}

// A dedicated page (not a panel stacked on the main screen) for browsing, filtering, and
// reassigning every card across every deck -- a "card" being either a concept or a roam note that
// isn't one yet, opened from the main page via its own button since this view needs more room than
// fits alongside Decks/Concepts/Review. Assigning a deck to a roam-only row is the only way a roam
// node becomes a concept; direct .org-file import
// in the concept panel is disallowed to keep this the single path.
export function AllConceptsPage({ onClose }: { onClose: () => void }) {
  const { data: concepts = [] } = useAllConcepts();
  const { data: roamNodes = [] } = useUnconvertedRoamNodes();
  const { data: decks = [] } = useDecks();
  const assignConceptToDeck = useAssignConceptToDeck();
  const createConceptFromRoamNode = useCreateConceptFromRoamNode();
  const [search, setSearch] = useState("");
  const [deckFilter, setDeckFilter] = useState("");
  // Two independent switches rather than one "Concepts/Roam/Both" selector -- each can be Any, Yes,
  // or No and they combine freely, so e.g. "Is concept: Yes" + "In roam: No" isolates plain concepts
  // never touched by roam, which a flat three-way selector couldn't express.
  const [isConceptFilter, setIsConceptFilter] = useState<TriState>("any");
  const [inRoamFilter, setInRoamFilter] = useState<TriState>("any");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [sortOrder, setSortOrder] = useState<SortOrder>("updated_desc");
  const [roamViewerNodeId, setRoamViewerNodeId] = useState<string | null>(null);
  // Which concept's detail view is open (if any), and which one the user last opened -- the latter
  // stays set after Back so the list can highlight where they came from. The filter/sort state above
  // and the list's own scroll position both survive the round trip because the list stays mounted
  // (just hidden) rather than being replaced while a concept is open.
  const [openConceptId, setOpenConceptId] = useState<string | null>(null);
  const [lastOpenedConceptId, setLastOpenedConceptId] = useState<string | null>(null);
  // Manually checked card_ids. Only ever acted on or counted through its intersection with
  // `filtered` below, so a row that scrolls out of the current filter just goes inert rather than
  // needing to be explicitly dropped from this set -- "select all" and the bulk action both only
  // ever touch what's actually visible right now.
  const [selected, setSelected] = useState<Set<string>>(new Set());

  const rows = useMemo(
    () => [...concepts.map(conceptToRow), ...roamNodes.map(roamNodeToRow)],
    [concepts, roamNodes],
  );

  const filtered = useMemo(() => {
    const matches = rows.filter((row) => {
      if (deckFilter === UNASSIGNED_FILTER && row.deck_id !== null) return false;
      if (deckFilter && deckFilter !== UNASSIGNED_FILTER && row.deck_id !== deckFilter) return false;
      if (search.trim() && !row.title.toLowerCase().includes(search.trim().toLowerCase())) return false;
      if (isConceptFilter !== "any" && Boolean(row.concept_id) !== (isConceptFilter === "yes")) return false;
      if (inRoamFilter !== "any" && Boolean(row.roam_node_id) !== (inRoamFilter === "yes")) return false;
      const updatedDate = row.updated_at.slice(0, 10);
      if (dateFrom && updatedDate < dateFrom) return false;
      if (dateTo && updatedDate > dateTo) return false;
      return true;
    });
    return sortRows(matches, sortOrder);
  }, [rows, deckFilter, search, isConceptFilter, inRoamFilter, dateFrom, dateTo, sortOrder]);

  // Shared by the per-row dropdown and the bulk one below -- a roam-only row converts to a concept
  // (create_concept_from_roam_node), an existing concept just gets reassigned
  // (assign_concept_to_deck). Both are equally valid for either row type being a no-op on an empty
  // deckId for a roam-only row (nothing to unassign yet), so the same function works unmodified for
  // a selection mixing both kinds of row -- there's only this one bulk action today, but that's
  // what "applicable to every selected row" works out to mean here.
  function assignRowToDeck(row: CardRow, deckId: string): Promise<unknown> {
    if (row.concept_id) {
      return assignConceptToDeck.mutateAsync({ conceptId: row.concept_id, deckId: deckId || null });
    }
    if (row.roam_node_id && deckId) {
      return createConceptFromRoamNode.mutateAsync({ nodeId: row.roam_node_id, deckId });
    }
    return Promise.resolve();
  }

  function handleDeckChange(row: CardRow, deckId: string) {
    assignRowToDeck(row, deckId);
  }

  const assigning = assignConceptToDeck.isPending || createConceptFromRoamNode.isPending;

  // Ordered by when each row was checked (Set iteration order, not the current sort/filter order)
  // -- bulk-assigning processes them in that same order, so checking rows in a deliberate sequence
  // produces concepts in that sequence, the same way checking and assigning them one at a time
  // would. Still scoped to currently-visible rows, same invariant as elsewhere on this page.
  const filteredIds = new Set(filtered.map((row) => row.card_id));
  const rowsById = new Map(rows.map((row) => [row.card_id, row]));
  const selectedRows = [...selected].filter((id) => filteredIds.has(id)).map((id) => rowsById.get(id) as CardRow);
  const allFilteredSelected = filtered.length > 0 && filtered.every((row) => selected.has(row.card_id));

  function toggleSelected(cardId: string) {
    setSelected((previous) => {
      const next = new Set(previous);
      if (next.has(cardId)) next.delete(cardId);
      else next.add(cardId);
      return next;
    });
  }

  function toggleSelectAll() {
    setSelected((previous) => {
      const next = new Set(previous);
      for (const row of filtered) {
        if (allFilteredSelected) next.delete(row.card_id);
        else next.add(row.card_id);
      }
      return next;
    });
  }

  // Sequential, not Promise.all -- a predictable one-at-a-time order (matching what a user clicking
  // each row's own dropdown in sequence would produce) rather than a concurrency race against the
  // same backend tables for what could be a large batch.
  async function handleBulkAssign(deckId: string) {
    for (const row of selectedRows) {
      await assignRowToDeck(row, deckId);
    }
    setSelected(new Set());
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-semibold">All Cards</h1>
        <Button variant="outline" onClick={onClose} data-testid="all-concepts-close-button">
          Back
        </Button>
      </div>
      {/* Hidden (not unmounted) rather than swapped out, so filters and scroll position survive a
          round trip into a concept's detail view and back. */}
      <div className={openConceptId ? "hidden" : ""}>
      <Card>
        <CardHeader className="flex-col items-start gap-2">
          <CardTitle>Filter &amp; sort</CardTitle>
          <div className="flex flex-wrap items-center gap-2">
            <Input
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Filter by title"
              autoComplete="off"
              className="w-40"
              data-testid="all-concepts-search-input"
            />
            <select
              value={deckFilter}
              onChange={(event) => setDeckFilter(event.target.value)}
              className="h-9 rounded-md border border-[hsl(var(--border))] bg-[hsl(var(--background))] px-2 text-sm"
              data-testid="all-concepts-deck-filter"
            >
              <option value="">All decks</option>
              <option value={UNASSIGNED_FILTER}>No deck</option>
              {decks.map((deck) => (
                <option key={deck.deck_id} value={deck.deck_id}>
                  {deck.title}
                </option>
              ))}
            </select>
            <select
              value={isConceptFilter}
              onChange={(event) => setIsConceptFilter(event.target.value as TriState)}
              className="h-9 rounded-md border border-[hsl(var(--border))] bg-[hsl(var(--background))] px-2 text-sm"
              data-testid="all-concepts-is-concept-filter"
            >
              <option value="any">Is concept: Any</option>
              <option value="yes">Is concept: Yes</option>
              <option value="no">Is concept: No</option>
            </select>
            <select
              value={inRoamFilter}
              onChange={(event) => setInRoamFilter(event.target.value as TriState)}
              className="h-9 rounded-md border border-[hsl(var(--border))] bg-[hsl(var(--background))] px-2 text-sm"
              data-testid="all-concepts-in-roam-filter"
            >
              <option value="any">In roam: Any</option>
              <option value="yes">In roam: Yes</option>
              <option value="no">In roam: No</option>
            </select>
            <label className="flex items-center gap-1 text-sm text-[hsl(var(--muted-foreground))]">
              Modified from
              <Input
                type="date"
                value={dateFrom}
                onChange={(event) => setDateFrom(event.target.value)}
                className="w-36"
                data-testid="all-concepts-date-from-input"
              />
            </label>
            <label className="flex items-center gap-1 text-sm text-[hsl(var(--muted-foreground))]">
              to
              <Input
                type="date"
                value={dateTo}
                onChange={(event) => setDateTo(event.target.value)}
                className="w-36"
                data-testid="all-concepts-date-to-input"
              />
            </label>
            <select
              value={sortOrder}
              onChange={(event) => setSortOrder(event.target.value as SortOrder)}
              className="h-9 rounded-md border border-[hsl(var(--border))] bg-[hsl(var(--background))] px-2 text-sm"
              data-testid="all-concepts-sort-select"
            >
              <option value="updated_desc">Last modified (newest)</option>
              <option value="updated_asc">Last modified (oldest)</option>
              <option value="name_asc">Name (A-Z)</option>
              <option value="name_desc">Name (Z-A)</option>
            </select>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <label className="flex items-center gap-1 text-sm">
              <input
                type="checkbox"
                checked={allFilteredSelected}
                onChange={toggleSelectAll}
                disabled={filtered.length === 0}
                data-testid="all-concepts-select-all"
              />
              Select all
            </label>
            {selectedRows.length > 0 && (
              <label className="flex items-center gap-1 text-sm text-[hsl(var(--muted-foreground))]">
                {selectedRows.length} selected -- assign deck
                <select
                  defaultValue=""
                  onChange={(event) => {
                    if (event.target.value) handleBulkAssign(event.target.value);
                  }}
                  disabled={assigning}
                  className="h-9 rounded-md border border-[hsl(var(--border))] bg-[hsl(var(--background))] px-2 text-sm"
                  data-testid="all-concepts-bulk-assign-select"
                >
                  <option value="" disabled>
                    Choose a deck…
                  </option>
                  {decks.map((deck) => (
                    <option key={deck.deck_id} value={deck.deck_id}>
                      {deck.title}
                    </option>
                  ))}
                </select>
              </label>
            )}
          </div>
        </CardHeader>
        <CardContent className="space-y-2" data-testid="all-concepts-list">
          {filtered.length === 0 && <p className="text-sm text-[hsl(var(--muted-foreground))]">No cards match.</p>}
          {filtered.map((row) => (
            <div
              key={row.card_id}
              className={`flex flex-wrap items-center justify-between gap-2 rounded-md border p-3 ${
                row.concept_id ? "cursor-pointer" : ""
              } ${
                row.card_id === lastOpenedConceptId
                  ? "border-[hsl(var(--primary))] bg-[hsl(var(--accent))]"
                  : "border-[hsl(var(--border))]"
              }`}
              onClick={() => {
                if (!row.concept_id) return;
                setLastOpenedConceptId(row.concept_id);
                setOpenConceptId(row.concept_id);
              }}
              data-testid="all-concepts-item"
            >
              <input
                type="checkbox"
                checked={selected.has(row.card_id)}
                onChange={() => toggleSelected(row.card_id)}
                onClick={(event) => event.stopPropagation()}
                className="flex-shrink-0"
                data-testid="all-concepts-item-checkbox"
              />
              <div className="min-w-0 break-words">
                <div className="font-medium" data-testid="all-concepts-item-title">
                  {row.title}
                </div>
                <div className="text-xs text-[hsl(var(--muted-foreground))]">
                  {row.deck_id
                    ? row.deck_title
                    : row.concept_id
                      ? "No deck -- not scheduled for review"
                      : "Not yet a concept -- assign a deck to create one"}{" "}
                  -- last modified {formatDate(row.updated_at)}
                </div>
              </div>
              <div className="flex flex-shrink-0 items-center gap-2" onClick={(event) => event.stopPropagation()}>
                {row.roam_node_id && (
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => setRoamViewerNodeId(row.roam_node_id)}
                    data-testid="all-concepts-open-in-roam-button"
                  >
                    Open in Roam
                  </Button>
                )}
                <select
                  value={row.deck_id ?? ""}
                  onChange={(event) => handleDeckChange(row, event.target.value)}
                  disabled={assigning}
                  className="h-9 rounded-md border border-[hsl(var(--border))] bg-[hsl(var(--background))] px-2 text-sm"
                  data-testid="all-concepts-assign-select"
                >
                  <option value="">No deck</option>
                  {decks.map((deck) => (
                    <option key={deck.deck_id} value={deck.deck_id}>
                      {deck.title}
                    </option>
                  ))}
                </select>
              </div>
            </div>
          ))}
        </CardContent>
      </Card>
      </div>
      {openConceptId && (
        <ConceptDetailView conceptId={openConceptId} onBack={() => setOpenConceptId(null)} />
      )}
      {roamViewerNodeId && (
        <RoamViewer key={roamViewerNodeId} nodeId={roamViewerNodeId} onClose={() => setRoamViewerNodeId(null)} />
      )}
    </div>
  );
}
