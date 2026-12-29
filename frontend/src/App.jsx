import { useEffect, useMemo, useRef, useState } from "react";

import {
  addCollectionItem,
  deleteCollectionItem,
  getCollection,
  getSavedCollection,
  getRefreshStatus,
  saveGradedValues,
  searchCards,
  setCollectionQuantity,
  setCollectionVariant,
  getRecentGradedPrices,
  startGradedRefresh,
  startSmallHitsSync,
  startSync,
} from "./api.js";
import CardZoomModal, { useCardZoom } from "./CardZoomModal.jsx";
import ItemImage, { slabPhoto } from "./ItemImage.jsx";
import Dashboard from "./Dashboard.jsx";
import SportsCards from "./SportsCards.jsx";
import {
  money,
  cardTitle,
  gradeLabel,
  percent,
  printingKey,
  variantLabel,
} from "./format.js";

// Grades you can own and track. PSA 7 isn't tracked.
const GRADES = ["RAW", "PSA_8", "PSA_9", "PSA_10"];
const SEARCH_PAGE_SIZE = 10;

// Search as you type: each new search is a PokeTrace request (250 a day),
// so it waits for a pause in typing and a few letters.
const SUGGEST_MIN_CHARS = 3;
const SUGGEST_DELAY_MS = 500;
const SUGGEST_LIMIT = 8;

// How long the Small Hits drawer takes to slide up or down.
const DRAWER_MS = 320;

function pullTime(iso) {
  return new Date(iso).toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function refreshStatusText(status) {
  if (!status) {
    return "";
  }

  if (status.syncing && status.progress) {
    const { kind, phase, done, total } = status.progress;

    if (phase === "finishing") {
      return "Updating your collection…";
    }

    if (kind === "graded_refresh") {
      return `Refreshing graded cards… ${done}/${total}`;
    }

    if (kind === "small_hits") {
      return `Syncing small hits… ${done}/${total}`;
    }

    if (kind === "grading_data") {
      return `Updating grading prices… ${done}/${total}`;
    }

    return `Syncing ${phase === "graded" ? "graded" : "raw"} prices… ${done}/${total}`;
  }

  const last = status.last_pull_at
    ? `Last synced ${pullTime(status.last_pull_at)}`
    : "Not synced yet";

  return `${last} · Next auto sync ${pullTime(status.next_pull_at)}`;
}

function gradedRefreshText(status) {
  const finished = status?.pricecharting?.finished_at;

  return finished
    ? `Graded cards last refreshed ${pullTime(finished)}`
    : "Graded cards only refresh when you press the button";
}

// Cards a sync moved across the $2 Small Hits line.
function movedText(moved) {
  const parts = [];

  if (moved?.to_small_hits) {
    parts.push(`${moved.to_small_hits} moved to Small Hits`);
  }
  if (moved?.to_collection) {
    parts.push(`${moved.to_collection} moved back to the collection`);
  }

  return parts.length ? ` ${parts.join(", ")}.` : "";
}

function smallHitsSyncSummary(status) {
  const run = status?.small_hits;

  if (!run) {
    return "Small hits sync finished.";
  }

  if (run.error) {
    return `Small hits sync stopped early: ${run.error}`;
  }

  return (
    `Small hits: prices updated for ${run.succeeded} of ${run.attempted} cards.` +
    (run.failed ? ` ${run.failed} failed.` : "") +
    (run.stopped_early ? ` ${run.stopped_early}` : "") +
    movedText(run.moved)
  );
}

function gradedRefreshSummary(status) {
  const run = status?.pricecharting;

  if (!run) {
    return "Graded refresh finished.";
  }

  if (run.error) {
    return `Graded refresh stopped early: ${run.error}`;
  }

  if (run.attempted === 0) {
    return run.skipped
      ? "Your graded cards all have prices you entered yourself, so none were changed."
      : "No graded cards to refresh.";
  }

  // Older runs only counted "updated" (re-saves at the same price included).
  const priced =
    run.changed === undefined
      ? `${run.updated} of ${run.attempted} updated from recent eBay sales`
      : `${run.changed} of ${run.attempted} got a new price from recent sales` +
        (run.unchanged ? `, ${run.unchanged} came out the same` : "");
  const tracker =
    (run.from_tracker
      ? ` PokemonPriceTracker priced ${run.from_tracker}` +
        (run.from_tracker < run.updated ? ", The Card API the rest." : ".")
      : "") + (run.tracker_stopped ? ` ${run.tracker_stopped}` : "");

  return (
    `Graded cards: ${priced}` +
    (run.blended
      ? ` (${run.blended} with too few to price on their own had their new sales averaged in).`
      : ".") +
    tracker +
    (run.no_price ? ` ${run.no_price} had too few recent sales to price and kept their last price.` : "") +
    (run.skipped ? ` ${run.skipped} you priced yourself were left alone.` : "") +
    (run.failed ? ` ${run.failed} failed.` : "") +
    (run.stopped_early ? ` ${run.stopped_early}` : "") +
    movedText(run.moved)
  );
}

function syncSummary(status) {
  const manual = status?.manual;

  if (!manual) {
    return "Sync finished.";
  }

  if (manual.error) {
    return `Sync stopped early: ${manual.error}`;
  }

  const { raw, graded } = manual;
  const parts = [`raw prices updated for ${raw.succeeded} of ${raw.attempted} cards`];

  if (graded.attempted > 0) {
    parts.push(`graded prices found for ${graded.with_data} of ${graded.attempted}`);
  }

  const problems = [raw, graded]
    .map((part) => part.stopped_early)
    .filter(Boolean);

  const failed = raw.failed + graded.failed;

  return (
    `Synced: ${parts.join("; ")}.` +
    (failed ? ` ${failed} failed.` : "") +
    (problems.length ? ` ${problems.join(" ")}` : "") +
    movedText(manual.moved)
  );
}

const WINDOW_NAMES = { "1D": "day", "1W": "week", "1M": "month" };

function shortDay(value) {
  return new Date(value).toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
  });
}

// One window's move of the grade you own - a PSA 10 shows PSA 10 movement,
// never the raw card's.
function ChangeCell({ change, window }) {
  if (!change) {
    return <span className="change-cell flat">—</span>;
  }

  const label = change.grade_label || gradeLabel(change.grade || "RAW");

  if (!change.has_history || change.change === null) {
    return (
      <span
        className="change-cell flat"
        title={`Not enough ${label} price history yet`}
      >
        —
      </span>
    );
  }

  const direction =
    change.change > 0 ? "up" : change.change < 0 ? "down" : "flat";
  const title =
    window === "ADDED"
      ? `${label} value per card since you added it on ${shortDay(change.added_at)}`
      : `${label} value ${window === "1D" ? "today, since midnight" : `over the past ${WINDOW_NAMES[window]}`}` +
        (change.since ? ` (since ${shortDay(change.since)}, its first price)` : "");

  return (
    <span className={`change-cell ${direction}`} title={title}>
      <strong>
        {change.change < 0 ? "−" : "+"}
        {money(Math.abs(change.change))}
      </strong>

      {change.change_pct !== null && <span>{percent(change.change_pct)}</span>}
    </span>
  );
}

function VariantPill({ variant }) {
  const label = variantLabel(variant);
  if (!label) {
    return null;
  }

  return (
    <span className={`variant-pill variant-${variant.toLowerCase()}`}>
      {label}
    </span>
  );
}

// What the zoom modal needs to explain an owned card's value.
function ownedDetails(item) {
  return {
    grade: item.ownership_grade,
    valueEach: item.owned_market_value_each,
    quantity: item.quantity,
    valuation: item.market_values?.[item.ownership_grade],
    variant: item.card.variant,
    item,
  };
}

function chunk(items, size) {
  const chunks = [];

  for (let index = 0; index < items.length; index += size) {
    chunks.push(items.slice(index, index + size));
  }

  return chunks;
}

// key === null means the column can't be sorted.
const COLLECTION_COLUMNS = [
  { key: "card", label: "Card", numeric: false },
  { key: "qty", label: "Qty", numeric: true },
  { key: "each", label: "Market Value", numeric: true },
  { key: "change_1D", label: "1D", numeric: true, window: "1D" },
  { key: "change_1W", label: "1W", numeric: true, window: "1W" },
  { key: "change_1M", label: "1M", numeric: true, window: "1M" },
  { key: "change_ADDED", label: "Since Added", numeric: true, window: "ADDED" },
  { key: "owned", label: "You Own", numeric: true },
  { key: "value", label: "Your Value", numeric: true },
  { key: null, label: "Actions", numeric: false },
];

function sortValue(item, key) {
  if (key.startsWith("change_")) {
    const change = item.owned_grade_changes?.[key.slice(7)];
    return change?.has_history ? change.change : null;
  }

  switch (key) {
    case "card":
      return cardTitle(item.card).toLowerCase();
    case "owned":
      return GRADES.indexOf(item.ownership_grade);
    case "each":
      return item.owned_market_value_each;
    case "qty":
      return item.quantity;
    case "value":
      return item.owned_market_value_total;
    default:
      return item.market_values?.[key]?.estimate;
  }
}

// `smallHit`: opened from the Small Hits drawer, so the card goes there.
// Your cards matching a search of your own collection. Every
// space-separated term must match somewhere on the item, so "lugia psa 9"
// narrows rather than widens.
function filterItems(items, query) {
  const terms = query.toLowerCase().split(/\s+/).filter(Boolean);

  if (terms.length === 0) {
    return items;
  }

  return items.filter((item) => {
    const haystack = [
      item.card.name,
      item.card.card_number,
      item.card.set_name,
      item.card.rarity,
      item.card.variant,
      gradeLabel(item.ownership_grade),
      item.notes,
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();

    return terms.every((term) => haystack.includes(term));
  });
}

function emptyAddForm(card = null, smallHit = false) {
  return {
    card,
    smallHit,
    quantity: 1,
    ownership_grade: "RAW",
    purchase_price: "",
    notes: "",
  };
}

const PSA_GRADES = ["PSA_8", "PSA_9", "PSA_10"];

// Opens the PSA values modal pre-filled from what you last entered for this
// card: the same source and URL (kept until you clear it with the X), and
// your current manual values, so updating is just changing the numbers.
function emptyPsaForm(item = null) {
  const manualEntries = PSA_GRADES.flatMap(
    (grade) => item?.market_values?.[grade]?.sources || []
  ).filter((source) => source.metadata?.entry_method === "manual");

  const latest = manualEntries.reduce(
    (newest, entry) =>
      !newest || (entry.observed_at || "") > (newest.observed_at || "")
        ? entry
        : newest,
    null
  );

  const currentValue = (grade) => {
    const values = item?.market_values?.[grade];
    return values?.is_manual && values.estimate !== null
      ? String(values.estimate)
      : "";
  };

  return {
    item,
    source: latest?.source || "PSA CardFacts — Average Price",
    source_url: latest?.source_url || "",
    psa_8: currentValue("PSA_8"),
    psa_9: currentValue("PSA_9"),
    psa_10: currentValue("PSA_10"),
  };
}

function App() {
  const [collection, setCollection] = useState({
    items: [],
    summary: {
      item_count: 0,
      known_market_total: 0,
      items_missing_owned_value: 0,
    },
  });

  const [query, setQuery] = useState("");
  const [collectionQuery, setCollectionQuery] = useState("");
  // Phones start on the gallery, which fits a narrow screen better.
  const [collectionView, setCollectionView] = useState(() =>
    window.matchMedia?.("(max-width: 620px)").matches ? "gallery" : "table"
  );
  const [sort, setSort] = useState({ key: "value", direction: "desc" });
  const searchInputRef = useRef(null);
  const [searchResults, setSearchResults] = useState([]);
  const [searchPage, setSearchPage] = useState(0);
  const [searching, setSearching] = useState(false);
  // Search-as-you-type: null (nothing to show), "loading", "error" or the
  // results for the current text.
  const [suggestions, setSuggestions] = useState(null);
  const [suggestOpen, setSuggestOpen] = useState(false);
  const [highlighted, setHighlighted] = useState(-1);
  const searchCache = useRef(new Map());
  const latestSuggestQuery = useRef("");
  const [loadingCollection, setLoadingCollection] = useState(true);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [syncing, setSyncing] = useState(false);
  const [gradedRefreshing, setGradedRefreshing] = useState(false);
  const [refreshStatus, setRefreshStatus] = useState(null);
  const watchingSync = useRef(false);
  // Refresh Prices waits out the server's cooldown after each run (the
  // scheduled sync counts too); this is when it can run again.
  const [syncReadyAt, setSyncReadyAt] = useState(0);
  const [clock, setClock] = useState(() => Date.now());
  const cooldownMinutes = Math.max(0, Math.ceil((syncReadyAt - clock) / 60000));
  // What the sync buttons report, shown under them: the page's status area
  // is far below the dashboard, out of sight.
  const [syncNotice, setSyncNotice] = useState(null);
  // The server's data version this page's data is from (undefined until the
  // first status). Another one means something changed elsewhere - another
  // device, a scheduled sync - and the page reloads its data.
  const dataVersion = useRef(undefined);
  const lastStatusCheck = useRef(0);
  // Counts changes picked up from elsewhere, for the parts that load their
  // own data (sports cards).
  const [remoteChanges, setRemoteChanges] = useState(0);
  // The page opened with last time's saved collection; fresh data is on
  // its way.
  const [showingSaved, setShowingSaved] = useState(false);
  // Also true when the page loads while a graded refresh is running.
  const gradedRunning =
    gradedRefreshing ||
    (syncing && refreshStatus?.progress?.kind === "graded_refresh");
  const smallHitsRunning =
    syncing && refreshStatus?.progress?.kind === "small_hits";

  // The Small Hits drawer: mounted while open or closing, shown (slid up)
  // once it's in the page, so it animates both ways.
  const [smallHitsMounted, setSmallHitsMounted] = useState(false);
  const [smallHitsShown, setSmallHitsShown] = useState(false);
  const drawerTimer = useRef(null);
  const backdropPressed = useRef(false);
  // The drawer's Add Card window (card search, then the usual Add form).
  const [smallHitSearchOpen, setSmallHitSearchOpen] = useState(false);
  // Searches the small hits you have (the Add Card window searches the
  // market).
  const [smallHitsQuery, setSmallHitsQuery] = useState("");
  const searchBackdropPressed = useRef(false);

  const [addForm, setAddForm] = useState(emptyAddForm());
  const [adding, setAdding] = useState(false);
  const [psaForm, setPsaForm] = useState(emptyPsaForm());
  // Collection rows whose quantity change is being saved.
  const [savingQty, setSavingQty] = useState({});
  const [savingPsa, setSavingPsa] = useState(false);
  const [fillingPsa, setFillingPsa] = useState(false);
  const [psaNote, setPsaNote] = useState("");
  useEffect(() => setPsaNote(""), [psaForm.item]);
  const [variantItem, setVariantItem] = useState(null);
  const [variantChoice, setVariantChoice] = useState("");
  const [savingVariant, setSavingVariant] = useState(false);
  const [dashboardVersion, setDashboardVersion] = useState(0);
  const { zoomedCard, openZoom, closeZoom } = useCardZoom();

  // Counts loads, so one overtaken by a newer load is ignored.
  const latestLoad = useRef(0);
  const collectionLoaded = useRef(false);

  // Refreshes in the background: the table stays on screen. On the page's
  // first load it opens with the cards saved from last time, and the
  // dashboard loads itself.
  async function loadCollection({ first = false } = {}) {
    latestLoad.current += 1;
    const thisLoad = latestLoad.current;

    if (first) {
      getSavedCollection().then((saved) => {
        if (saved && !collectionLoaded.current) {
          setCollection(saved);
          setLoadingCollection(false);
          setShowingSaved(true);
        }
      });
    }

    try {
      const data = await getCollection();
      if (thisLoad !== latestLoad.current) {
        return;
      }

      collectionLoaded.current = true;
      setShowingSaved(false);
      setCollection(data);
      if (!first) {
        setDashboardVersion((version) => version + 1);
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setLoadingCollection(false);
    }
  }

  // Polls until the backend finishes the sync that's running (ours, or the
  // scheduled one), then reloads the collection. Returns the final status.
  async function watchSync() {
    if (watchingSync.current) {
      return null;
    }

    watchingSync.current = true;
    setSyncing(true);

    try {
      let status = await getRefreshStatus();
      setRefreshStatus(status);

      while (status.syncing) {
        await new Promise((resolve) => setTimeout(resolve, 2000));
        status = await getRefreshStatus();
        setRefreshStatus(status);
      }

      dataVersion.current = status.data_version ?? null;
      await loadCollection();
      return status;
    } finally {
      watchingSync.current = false;
      setSyncing(false);
    }
  }

  async function loadRefreshStatus() {
    lastStatusCheck.current = Date.now();

    try {
      const status = await getRefreshStatus();
      setRefreshStatus(status);
      const version = status.data_version ?? null;

      // A sync is already running (e.g. the page was reloaded mid-sync, or
      // the scheduled pull just started), so pick up its progress.
      if (status.syncing) {
        watchSync();
      } else if (dataVersion.current === undefined) {
        dataVersion.current = version;
      } else if (version !== dataVersion.current && !watchingSync.current) {
        // Changed on another device (or by a scheduled sync): reload in the
        // background, the dashboard and sports cards with it.
        dataVersion.current = version;
        setRemoteChanges((count) => count + 1);
        loadCollection();
      }
    } catch {
      // Status is informational only; the collection view still works.
    }
  }

  useEffect(() => {
    loadCollection({ first: true });
    loadRefreshStatus();
  }, []);

  // Picks up changes made elsewhere without reloading the page: whenever
  // you come back to it (switching tabs or apps, unlocking the phone), and
  // every 30 seconds while it's on screen. Each check is one small request;
  // the data itself only reloads when it changed.
  useEffect(() => {
    function check() {
      if (
        document.visibilityState === "visible" &&
        Date.now() - lastStatusCheck.current > 5000
      ) {
        loadRefreshStatus();
      }
    }

    const timer = setInterval(check, 30000);
    document.addEventListener("visibilitychange", check);
    window.addEventListener("focus", check);
    window.addEventListener("pageshow", check);

    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", check);
      window.removeEventListener("focus", check);
      window.removeEventListener("pageshow", check);
    };
  }, []);

  useEffect(() => {
    const now = Date.now();
    setClock(now);
    setSyncReadyAt(now + (refreshStatus?.manual_available_in || 0) * 1000);
  }, [refreshStatus]);

  // Ticks while Refresh Prices is cooling down, so its countdown moves and
  // it turns back on by itself.
  useEffect(() => {
    if (syncReadyAt <= clock) {
      return undefined;
    }

    const timer = setTimeout(
      () => setClock(Date.now()),
      Math.min(syncReadyAt - clock, 15000)
    );
    return () => clearTimeout(timer);
  }, [syncReadyAt, clock]);

  // Pokemon and sports cards together.
  const ownedTotal = useMemo(
    () =>
      collection.summary?.combined_total ??
      collection.summary?.known_market_total ??
      0,
    [collection]
  );

  // Small hits live in their own drawer; the main table has the rest.
  const regularItems = useMemo(
    () => collection.items.filter((item) => !item.small_hit),
    [collection.items]
  );
  const smallHitItems = useMemo(
    () => collection.items.filter((item) => item.small_hit),
    [collection.items]
  );

  // Searching covers every Pokemon card you own, small hits included.
  const searchingCollection = collectionQuery.trim() !== "";
  const filteredItems = useMemo(
    () => filterItems(searchingCollection ? collection.items : regularItems, collectionQuery),
    [collection.items, regularItems, searchingCollection, collectionQuery]
  );
  const filteredSmallHits = useMemo(
    () => filterItems(smallHitItems, smallHitsQuery),
    [smallHitItems, smallHitsQuery]
  );

  // Cards with no price for a column sort to the bottom either way, so
  // flipping the direction never buries the priced ones.
  function sortRows(rows) {
    if (!sort.key) {
      return rows;
    }

    const direction = sort.direction === "asc" ? 1 : -1;

    return [...rows].sort((a, b) => {
      const left = sortValue(a, sort.key);
      const right = sortValue(b, sort.key);

      const leftMissing = left === null || left === undefined;
      const rightMissing = right === null || right === undefined;

      if (leftMissing || rightMissing) {
        return leftMissing && rightMissing ? 0 : leftMissing ? 1 : -1;
      }

      if (typeof left === "string") {
        return left.localeCompare(right) * direction;
      }

      return (left - right) * direction;
    });
  }

  const sortedItems = useMemo(() => sortRows(filteredItems), [filteredItems, sort]);
  const sortedSmallHits = useMemo(() => sortRows(filteredSmallHits), [filteredSmallHits, sort]);

  function toggleSort(column) {
    if (!column.key) {
      return;
    }

    setSort((current) =>
      current.key === column.key
        ? {
            key: column.key,
            direction: current.direction === "asc" ? "desc" : "asc",
          }
        // Money and counts are most useful highest-first; names A-Z.
        : { key: column.key, direction: column.numeric ? "desc" : "asc" }
    );
  }

  // Search results that are variants of the same printing, so each result
  // can show the variants it's easy to confuse it with.
  const searchVariants = useMemo(() => {
    const groups = {};

    for (const card of searchResults) {
      const key = printingKey(card);
      if (key) {
        groups[key] = [...(groups[key] || []), card];
      }
    }

    return groups;
  }, [searchResults]);

  function otherVariants(card) {
    return (searchVariants[printingKey(card)] || []).filter(
      (other) => other.poketrace_id !== card.poketrace_id
    );
  }

  const searchPages = useMemo(
    () => chunk(searchResults, SEARCH_PAGE_SIZE),
    [searchResults]
  );
  const totalSearchPages = Math.max(searchPages.length, 1);
  const currentSearchPage = Math.min(searchPage, totalSearchPages - 1);

  // Each search is a PokeTrace request, so a query is fetched once per page
  // load however often it's typed.
  async function cachedSearch(text) {
    const key = text.toLowerCase();

    if (!searchCache.current.has(key)) {
      const data = await searchCards(text);
      searchCache.current.set(key, data.results || []);
    }

    return searchCache.current.get(key);
  }

  // Search as you type: once typing pauses, the matches drop down under
  // the box.
  useEffect(() => {
    const text = query.trim();
    latestSuggestQuery.current = text;
    setHighlighted(-1);

    if (text.length < SUGGEST_MIN_CHARS) {
      setSuggestions(null);
      return undefined;
    }

    const cached = searchCache.current.get(text.toLowerCase());
    if (cached) {
      setSuggestions(cached);
      return undefined;
    }

    setSuggestions("loading");

    const timer = setTimeout(async () => {
      let results;
      try {
        results = await cachedSearch(text);
      } catch {
        results = "error";
      }

      if (latestSuggestQuery.current === text) {
        setSuggestions(results);
      }
    }, SUGGEST_DELAY_MS);

    return () => clearTimeout(timer);
  }, [query]);

  const suggestionList = Array.isArray(suggestions)
    ? suggestions.slice(0, SUGGEST_LIMIT)
    : [];

  // Opens the Add form for a dropdown match. Its full results stand in as
  // the search, so the form knows which other variants it could be.
  function pickSuggestion(card) {
    setSuggestOpen(false);
    setSearchResults(Array.isArray(suggestions) ? suggestions : [card]);
    setSearchPage(0);
    setAddForm(emptyAddForm(card, smallHitsMounted));
  }

  function handleSearchKeyDown(event) {
    if (event.key === "Escape") {
      if (suggestOpen) {
        event.stopPropagation();
      }
      setSuggestOpen(false);
      return;
    }

    if (!suggestionList.length) {
      return;
    }

    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      setSuggestOpen(true);
      setHighlighted((current) => {
        const step = event.key === "ArrowDown" ? 1 : -1;
        return (current + step + suggestionList.length) % suggestionList.length;
      });
    } else if (event.key === "Enter" && suggestOpen && highlighted >= 0) {
      event.preventDefault();
      pickSuggestion(suggestionList[highlighted]);
    }
  }

  async function handleSearch(event) {
    event.preventDefault();

    if (query.trim().length < 2) {
      return;
    }

    setSuggestOpen(false);
    setSearching(true);
    setError("");
    setMessage("");

    try {
      const results = await cachedSearch(query.trim());
      setSearchResults(results);
      setSearchPage(0);

      if (results.length === 0) {
        setMessage("No cards matched that search.");
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setSearching(false);
    }
  }

  function clearCardSearch() {
    setQuery("");
    setSearchResults([]);
    setSearchPage(0);
    setSuggestOpen(false);
  }

  // The drawer and the main page share one card search, so each starts
  // from a clear box.
  function openSmallHits() {
    clearCardSearch();
    // Reopened while still closing: keep it instead of removing it.
    clearTimeout(drawerTimer.current);
    setSmallHitsMounted(true);
    // Shown a frame after mounting, so it slides up instead of appearing.
    requestAnimationFrame(() =>
      requestAnimationFrame(() => setSmallHitsShown(true))
    );
  }

  function openSmallHitSearch() {
    clearCardSearch();
    setSmallHitSearchOpen(true);
    setTimeout(() => searchInputRef.current?.focus(), 0);
  }

  function closeSmallHitSearch() {
    clearCardSearch();
    setSmallHitSearchOpen(false);
  }

  function closeSmallHits() {
    setSmallHitSearchOpen(false);
    clearCardSearch();
    setSmallHitsShown(false);
    clearTimeout(drawerTimer.current);
    drawerTimer.current = setTimeout(() => setSmallHitsMounted(false), DRAWER_MS);
  }

  // While the drawer is open the page behind it doesn't scroll, and Escape
  // closes it (unless a window on top of it is open).
  useEffect(() => {
    if (!smallHitsMounted) {
      return undefined;
    }

    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";

    function handleKeyDown(event) {
      if (
        event.key !== "Escape" ||
        addForm.card ||
        psaForm.item ||
        variantItem ||
        zoomedCard
      ) {
        return;
      }

      if (smallHitSearchOpen) {
        closeSmallHitSearch();
      } else {
        closeSmallHits();
      }
    }

    window.addEventListener("keydown", handleKeyDown);
    return () => {
      document.body.style.overflow = previousOverflow;
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [smallHitsMounted, smallHitSearchOpen, addForm.card, psaForm.item, variantItem, zoomedCard]);

  // Small hits are only ever priced from the drawer, after you confirm.
  async function handleSmallHitsSync() {
    const cards = new Set(smallHitItems.map((item) => item.card_id)).size;
    const requests = Math.max(1, Math.ceil(cards / 20));

    const confirmed = window.confirm(
      `Are you sure you want to sync your ${cards} small hits?\n\n` +
        `This uses about ${requests} PokeTrace request${requests === 1 ? "" : "s"} ` +
        "of your 250 a day."
    );
    if (!confirmed) {
      return;
    }

    setError("");
    setMessage("");

    try {
      await startSmallHitsSync();
    } catch (err) {
      // Includes "already running" from the server.
      setError(err.message);
      loadRefreshStatus();
      return;
    }

    try {
      const status = await watchSync();
      setMessage(smallHitsSyncSummary(status));
    } catch (err) {
      setError(err.message);
    }
  }

  // − / + in the Qty column. The row updates right away; totals and the
  // dashboard catch up once the server has booked it (more copies count as
  // cards added, fewer as cards removed).
  async function changeQuantity(item, quantity) {
    if (quantity < 1 || savingQty[item.id]) {
      return;
    }

    setSavingQty((current) => ({ ...current, [item.id]: true }));
    setError("");
    setCollection((current) => ({
      ...current,
      items: current.items.map((row) =>
        row.id === item.id
          ? {
              ...row,
              quantity,
              owned_market_value_total:
                row.owned_market_value_each === null
                  ? null
                  : Math.round(row.owned_market_value_each * quantity * 100) / 100,
            }
          : row
      ),
    }));

    try {
      await setCollectionQuantity(item.id, quantity);
    } catch (err) {
      setError(err.message);
    } finally {
      setSavingQty((current) => {
        const next = { ...current };
        delete next[item.id];
        return next;
      });
      loadCollection();
    }
  }

  async function handleAdd(event) {
    event.preventDefault();

    if (!addForm.card || adding) {
      return;
    }

    setError("");
    setMessage("");

    try {
      const payload = {
        card: addForm.card,
        quantity: Number(addForm.quantity),
        ownership_grade: addForm.ownership_grade,
        purchase_price:
          addForm.purchase_price === ""
            ? null
            : Number(addForm.purchase_price),
        notes: addForm.notes.trim() || null,
        // You picked this variant with it shown above, so it's confirmed.
        variant_confirmed: true,
        variant_siblings: otherVariants(addForm.card).map((other) => ({
          poketrace_id: other.poketrace_id,
          variant: other.variant,
          image_url: other.image_url,
          rarity: other.rarity,
          raw_market_estimate: other.raw_market_estimate,
        })),
        small_hit: addForm.smallHit,
      };

      setAdding(true);
      const result = await addCollectionItem(payload);

      setAddForm(emptyAddForm());
      setQuery("");
      setSearchResults([]);
      searchInputRef.current?.focus();
      // Shown right away; the totals and dashboard catch up behind it.
      setCollection((current) => ({
        ...current,
        items: [result.item, ...current.items.filter((item) => item.id !== result.item.id)],
      }));
      loadCollection();

      // The backend places the card by its value, which may not be the
      // page you added it from.
      const placedSmall = Boolean(result.item?.small_hit);
      const moved = placedSmall !== Boolean(addForm.smallHit);

      setMessage(
        result.price_error
          ? `Card added, but its raw price could not be fetched: ${result.price_error}. ` +
            "It will fill in at the next scheduled pull."
          : moved
            ? placedSmall
              ? "Card added to Small Hits, since it's worth under $2."
              : "Card added to your main collection, since it's worth $2 or more."
            : placedSmall
              ? "Added to Small Hits."
              : "Card added and raw market price fetched."
      );
    } catch (err) {
      setError(err.message);
    } finally {
      setAdding(false);
    }
  }

  async function handleDelete(item) {
    let quantity = 1;

    if (item.quantity > 1) {
      const answer = window.prompt(
        `How many copies do you want to remove? You own ${item.quantity}.`,
        "1"
      );

      if (answer === null) {
        return;
      }

      quantity = Number(answer);

      if (
        !Number.isInteger(quantity) ||
        quantity < 1 ||
        quantity > item.quantity
      ) {
        setError(`Enter a whole number from 1 to ${item.quantity}.`);
        return;
      }
    }

    const place = item.small_hit ? "Small Hits" : "your collection";
    const what =
      quantity === item.quantity && quantity === 1
        ? cardTitle(item.card)
        : `${quantity} ${quantity === 1 ? "copy" : "copies"} of ${cardTitle(item.card)}`;

    if (!window.confirm(`Are you sure you want to remove ${what} from ${place}?`)) {
      return;
    }

    setError("");
    setMessage("");

    try {
      await deleteCollectionItem(item.id, quantity);
      if (quantity === item.quantity) {
        setCollection((current) => ({
          ...current,
          items: current.items.filter((row) => row.id !== item.id),
        }));
      }
      loadCollection();
      setMessage(
        quantity === 1
          ? "Card removed from your collection."
          : `Removed ${quantity} copies from your collection.`
      );
    } catch (err) {
      setError(err.message);
    }
  }

  // Your PSA prices re-read from their PriceCharting pages. Nothing else
  // ever triggers this.
  async function handleGradedRefresh() {
    setSyncNotice(null);
    setGradedRefreshing(true);

    try {
      try {
        await startGradedRefresh();
      } catch (err) {
        // "Already running" from the server.
        setSyncNotice({ tone: "error", text: err.message });
        loadRefreshStatus();
        return;
      }

      const status = await watchSync();
      const run = status?.pricecharting;
      setSyncNotice({
        tone: run?.error || run?.stopped_early || run?.failed ? "error" : "success",
        text: gradedRefreshSummary(status),
      });
    } catch (err) {
      setSyncNotice({ tone: "error", text: err.message });
    } finally {
      setGradedRefreshing(false);
    }
  }

  // Manual sync: pulls fresh prices now, on top of the twice-daily schedule.
  async function handleSyncNow() {
    setSyncNotice(null);

    try {
      await startSync();
    } catch (err) {
      // Includes "already running" and the cooldown message from the server.
      setSyncNotice({ tone: "error", text: err.message });
      loadRefreshStatus();
      return;
    }

    try {
      const status = await watchSync();
      setSyncNotice({
        tone: status?.manual?.error ? "error" : "success",
        text: syncSummary(status),
      });
    } catch (err) {
      setSyncNotice({ tone: "error", text: err.message });
    }
  }

  useEffect(() => {
    setVariantChoice(variantItem?.card.poketrace_id || "");
  }, [variantItem]);

  async function handleSaveVariant(event) {
    event.preventDefault();

    if (!variantItem || !variantChoice) {
      return;
    }

    const switching = variantChoice !== variantItem.card.poketrace_id;
    setSavingVariant(true);
    setError("");
    setMessage("");

    try {
      await setCollectionVariant(variantItem.id, variantChoice);
      setVariantItem(null);
      await loadCollection();
      setMessage(
        switching
          ? "Variant changed. Its price now comes from the variant you own."
          : "Variant confirmed."
      );
    } catch (err) {
      setError(err.message);
    } finally {
      setSavingVariant(false);
    }
  }

  // Fills the PSA form with the card's recent sales (median of the last 30
  // days' PSA 8 / 9 / 10 sales); you check them and save.
  async function fillPsaFromSales() {
    if (!psaForm.item) {
      return;
    }

    setFillingPsa(true);
    setPsaNote("");

    try {
      const result = await getRecentGradedPrices(psaForm.item.card.id);
      const value = (grade) =>
        result.prices?.[grade] ? String(result.prices[grade].value) : "";
      const found = ["PSA_8", "PSA_9", "PSA_10"].filter((grade) => result.prices?.[grade]);

      setPsaForm((current) => ({
        ...current,
        ...(found.length ? { source: result.source, source_url: "" } : {}),
        psa_8: value("PSA_8") || current.psa_8,
        psa_9: value("PSA_9") || current.psa_9,
        psa_10: value("PSA_10") || current.psa_10,
      }));
      setPsaNote(
        [
          ...found.map(
            (grade) =>
              `${gradeLabel(grade)}: median of ${result.prices[grade].used} recent sales`
          ),
          ...Object.values(result.notes || {}),
        ].join(" · ")
      );
    } catch (err) {
      setPsaNote(err.message);
    } finally {
      setFillingPsa(false);
    }
  }

  // Saves the PSA values you typed (or filled in from recent sales).
  async function handleSavePsa(event) {
    event.preventDefault();

    if (!psaForm.item) {
      return;
    }

    setError("");
    setMessage("");

    const toNumberOrNull = (value) =>
      value === "" ? null : Number(value);
    const url = psaForm.source_url.trim();
    const typed = [psaForm.psa_8, psaForm.psa_9, psaForm.psa_10].some((value) => value !== "");

    if (!typed) {
      setError("Enter at least one PSA value, or use Fill from recent sales.");
      return;
    }

    setSavingPsa(true);

    try {
      await saveGradedValues(psaForm.item.card.id, {
        source: psaForm.source.trim(),
        source_url: url || null,
        psa_8: toNumberOrNull(psaForm.psa_8),
        psa_9: toNumberOrNull(psaForm.psa_9),
        psa_10: toNumberOrNull(psaForm.psa_10),
        read_from_page: false,
      });

      setPsaForm(emptyPsaForm());
      setPsaNote("");
      await loadCollection();
      setMessage("PSA market values saved.");
    } catch (err) {
      setError(err.message);
    } finally {
      setSavingPsa(false);
    }
  }

  // The card search box, its dropdown and its results. The main page and
  // the Small Hits drawer show it one at a time, sharing its state.
  function renderCardSearch() {
    return (
      <>
        <form
          className="search-form"
          onSubmit={handleSearch}
        >
          <div className="search-input-wrap">
            <input
              ref={searchInputRef}
              value={query}
              onChange={(event) => {
                setQuery(event.target.value);
                setSuggestOpen(true);
              }}
              onFocus={() => setSuggestOpen(true)}
              onBlur={() => setSuggestOpen(false)}
              onKeyDown={handleSearchKeyDown}
              placeholder="Try: Glaceon GX, Charizard ex, Pikachu..."
              role="combobox"
              aria-expanded={suggestOpen && suggestions !== null}
              aria-controls="search-suggestions"
              autoComplete="off"
            />

            {suggestOpen && suggestions !== null && (
              <div
                id="search-suggestions"
                className="search-suggestions"
                role="listbox"
                // Keeps focus in the box, so choosing a match doesn't close
                // the list before the choice registers.
                onMouseDown={(event) => event.preventDefault()}
              >
                {suggestions === "loading" && (
                  <div className="search-suggestion-note">Searching…</div>
                )}

                {suggestions === "error" && (
                  <div className="search-suggestion-note">
                    Search isn't available right now. Press Search to try again.
                  </div>
                )}

                {Array.isArray(suggestions) && suggestions.length === 0 && (
                  <div className="search-suggestion-note">No matching cards.</div>
                )}

                {suggestionList.map((card, index) => (
                  <button
                    type="button"
                    key={card.poketrace_id}
                    role="option"
                    aria-selected={index === highlighted}
                    className={`search-suggestion ${
                      index === highlighted ? "highlighted" : ""
                    }`}
                    onMouseEnter={() => setHighlighted(index)}
                    onClick={() => pickSuggestion(card)}
                  >
                    {card.image_url ? (
                      <img src={card.image_url} alt="" loading="lazy" />
                    ) : (
                      <span className="search-suggestion-thumb" />
                    )}

                    <span className="search-suggestion-copy">
                      <strong>{cardTitle(card)}</strong>
                      <span>
                        {card.set_name || "Unknown set"}
                        {variantLabel(card.variant)
                          ? ` · ${variantLabel(card.variant)}`
                          : ""}
                      </span>
                    </span>

                    <span className="search-suggestion-price">
                      {money(card.raw_market_estimate)}
                    </span>
                  </button>
                ))}

                {suggestionList.length > 0 && (
                  <div className="search-suggestion-note">
                    Press Search for all {suggestions.length} results.
                  </div>
                )}
              </div>
            )}
          </div>

          <button
            type="submit"
            disabled={searching}
          >
            {searching ? "Searching…" : "Search"}
          </button>
        </form>

        {searchResults.length > 0 && (
          <>
            <div className="search-sort-note">
              Best matches first: card number, then name, then set (so
              "pikachu 28" or "glaceon gx 159" finds the exact card). Among
              equal matches, the newest set comes first.
            </div>

            <div className="search-results-viewport">
              <div
                className="search-results-track"
                style={{
                  width: `${totalSearchPages * 100}%`,
                  transform: `translateX(-${
                    (100 / totalSearchPages) * currentSearchPage
                  }%)`,
                }}
              >
                {searchPages.map((pageItems, pageIndex) => (
                  <div
                    className="search-results"
                    style={{ width: `${100 / totalSearchPages}%` }}
                    key={pageIndex}
                  >
                    {pageItems.map((card) => (
                      <article
                        className="search-result"
                        key={card.poketrace_id}
                      >
                        <div className="card-image-wrap">
                          {card.image_url ? (
                            <img
                              className="thumb-clickable"
                              src={card.image_url}
                              alt={cardTitle(card)}
                              onClick={() => openZoom(card)}
                            />
                          ) : (
                            <div className="image-placeholder">
                              No image
                            </div>
                          )}
                        </div>

                        <div className="search-result-copy">
                          <strong className="search-result-title">
                            {cardTitle(card)}
                          </strong>

                          <span>
                            {card.set_name || "Unknown set"}
                          </span>

                          <div className="search-result-meta">
                            <VariantPill variant={card.variant} />

                            {card.rarity && (
                              <span className="rarity-pill">
                                {card.rarity}
                              </span>
                            )}
                          </div>

                          {otherVariants(card).length > 0 && (
                            <span className="variant-also">
                              Also comes as{" "}
                              {otherVariants(card)
                                .map((other) => variantLabel(other.variant))
                                .join(", ")}
                            </span>
                          )}

                          <div className="search-market-value">
                            <span>Raw market estimate</span>

                            <strong>
                              {money(card.raw_market_estimate)}
                            </strong>
                          </div>
                        </div>

                        <button
                          type="button"
                          onClick={() =>
                            setAddForm(emptyAddForm(card, smallHitsMounted))
                          }
                        >
                          Add
                        </button>
                      </article>
                    ))}
                  </div>
                ))}
              </div>
            </div>

            {totalSearchPages > 1 && (
              <div className="search-pagination">
                <button
                  type="button"
                  className="secondary-button"
                  disabled={currentSearchPage === 0}
                  onClick={() =>
                    setSearchPage((page) => Math.max(0, page - 1))
                  }
                >
                  ‹ Prev
                </button>

                <div className="search-pagination-dots">
                  {searchPages.map((_, pageIndex) => (
                    <button
                      type="button"
                      key={pageIndex}
                      className={
                        pageIndex === currentSearchPage ? "active" : ""
                      }
                      aria-label={`Go to results page ${pageIndex + 1}`}
                      onClick={() => setSearchPage(pageIndex)}
                    />
                  ))}
                </div>

                <button
                  type="button"
                  className="secondary-button"
                  disabled={currentSearchPage === totalSearchPages - 1}
                  onClick={() =>
                    setSearchPage((page) =>
                      Math.min(totalSearchPages - 1, page + 1)
                    )
                  }
                >
                  Next ›
                </button>
              </div>
            )}
          </>
        )}
      </>
    );
  }

  function renderStatus() {
    if (!message && !error) {
      return null;
    }

    return (
        <section
          className="status-area"
          aria-live="polite"
        >
          {message && (
            <div className="status success">
              {message}
            </div>
          )}

          {error && (
            <div className="status error">
              {error}
            </div>
          )}
        </section>
      );
  }

  // The collection table, for the main collection or the small hits.
  // `markSmallHits`: label the small hits (a search of the whole collection
  // mixes them with the rest).
  function renderTable(rows, markSmallHits = false) {
    return (
          <div
            className="collection-scroll"
            hidden={rows.length === 0}
          >
            <table className="collection-table">
              <thead>
                <tr>
                  {COLLECTION_COLUMNS.map((column) => (
                    <th
                      key={column.label}
                      aria-sort={
                        sort.key === column.key
                          ? sort.direction === "asc"
                            ? "ascending"
                            : "descending"
                          : undefined
                      }
                    >
                      {column.key ? (
                        <button
                          type="button"
                          className={
                            sort.key === column.key
                              ? "sort-button active"
                              : "sort-button"
                          }
                          onClick={() => toggleSort(column)}
                        >
                          {column.label}

                          <span className="sort-caret">
                            {sort.key === column.key
                              ? sort.direction === "asc"
                                ? "▲"
                                : "▼"
                              : "↕"}
                          </span>
                        </button>
                      ) : (
                        column.label
                      )}
                    </th>
                  ))}
                </tr>
              </thead>

              <tbody>
                {rows.map((item) => (
                  <tr key={item.id}>
                    <td className="cell-card">
                      <div className="table-card-cell">
                        <ItemImage
                          item={item}
                          compact
                          onClick={() =>
                            openZoom(item.card, ownedDetails(item))
                          }
                        />

                        <div>
                          <strong>{cardTitle(item.card)}</strong>

                          <span>
                            {item.card.set_name ||
                              "Unknown set"}
                          </span>

                          <span className="table-variant-row">
                            <VariantPill variant={item.card.variant} />
                            {markSmallHits && item.small_hit && (
                              <span className="variant-pill small-hit-pill">Small hit</span>
                            )}

                            {item.variant_info?.needs_confirmation ? (
                              <button
                                type="button"
                                className="variant-confirm-button"
                                onClick={() => setVariantItem(item)}
                              >
                                Confirm variant
                              </button>
                            ) : item.variant_info?.options?.length > 1 ? (
                              <button
                                type="button"
                                className="text-button variant-change-link"
                                onClick={() => setVariantItem(item)}
                              >
                                Change
                              </button>
                            ) : null}
                          </span>
                        </div>
                      </div>
                    </td>

                    <td data-label="Qty">
                      <div className="qty-stepper">
                        <button
                          type="button"
                          aria-label={`One fewer ${cardTitle(item.card)}`}
                          title={item.quantity <= 1 ? "Use Remove to take the last copy out" : "One fewer"}
                          onClick={() => changeQuantity(item, item.quantity - 1)}
                          disabled={item.quantity <= 1 || savingQty[item.id]}
                        >
                          −
                        </button>

                        <strong className="qty-cell">
                          {item.quantity}
                        </strong>

                        <button
                          type="button"
                          aria-label={`One more ${cardTitle(item.card)}`}
                          title="One more"
                          onClick={() => changeQuantity(item, item.quantity + 1)}
                          disabled={savingQty[item.id]}
                        >
                          +
                        </button>
                      </div>
                    </td>

                    <td data-label="Market value">
                      <div className="price-cell">
                        <strong>
                          {money(
                            item.market_values?.[item.ownership_grade]
                              ?.estimate
                          )}
                        </strong>

                        {item.market_values?.[item.ownership_grade]?.is_manual ? (
                          item.market_values[item.ownership_grade].source_url ? (
                            <a
                              className="manual-source-link"
                              href={item.market_values[item.ownership_grade].source_url}
                              target="_blank"
                              rel="noreferrer"
                              title={
                                item.market_values[item.ownership_grade].auto_source
                                  ? "Updated from this page by Refresh Graded Cards"
                                  : "Open the source you entered this price from"
                              }
                            >
                              {item.market_values[item.ownership_grade].auto_source ||
                                "Manual"}
                            </a>
                          ) : item.market_values[item.ownership_grade].auto_source ? (
                            <span
                              className="manual-source-link"
                              title="Kept up to date by Refresh Graded Cards"
                            >
                              {item.market_values[item.ownership_grade].auto_source}
                            </span>
                          ) : (
                            <span
                              className="manual-source-link"
                              title="No source URL saved — add one via PSA values to link this"
                            >
                              Manual
                            </span>
                          )
                        ) : (
                          <button
                            type="button"
                            className="manual-source-link source-count-link"
                            title="See where this price came from"
                            onClick={() =>
                              openZoom(item.card, ownedDetails(item))
                            }
                          >
                            {item.market_values?.[item.ownership_grade]
                              ?.source_count || 0}{" "}
                            source
                            {(item.market_values?.[item.ownership_grade]
                              ?.source_count || 0) === 1
                              ? ""
                              : "s"}
                          </button>
                        )}
                      </div>
                    </td>

                    {COLLECTION_COLUMNS.filter((column) => column.window).map(
                      (column) => (
                        <td key={column.key} data-label={column.label}>
                          <ChangeCell
                            change={item.owned_grade_changes?.[column.window]}
                            window={column.window}
                          />
                        </td>
                      )
                    )}

                    <td data-label="You own">
                      <div className="owned-cell">
                        <strong>
                          {gradeLabel(
                            item.ownership_grade
                          )}
                        </strong>
                      </div>
                    </td>

                    <td data-label="Your value">
                      <strong>
                        {money(
                          item.owned_market_value_total
                        )}
                      </strong>
                    </td>

                    <td className="cell-actions">
                      <div className="action-stack">
                        <button
                          type="button"
                          className="text-button"
                          onClick={() =>
                            openZoom(item.card, ownedDetails(item))
                          }
                        >
                          Details
                        </button>

                        <button
                          type="button"
                          className="text-button"
                          onClick={() =>
                            setPsaForm(
                              emptyPsaForm(item)
                            )
                          }
                        >
                          PSA values
                        </button>

                        <button
                          type="button"
                          className="text-button danger"
                          onClick={() =>
                            handleDelete(item)
                          }
                        >
                          Remove
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
    );
  }

  return (
    <main className="app-shell">
      <section className="hero">
        <div className="portfolio-card">
          <div className="portfolio-card-copy">
            <span>Known collection value</span>

            <strong>{money(ownedTotal)}</strong>

            <small>Pokémon and sports cards</small>
          </div>

          <button
            type="button"
            className="small-hits-button desktop-only"
            onClick={openSmallHits}
          >
            Small Hits
          </button>
        </div>

        <div className="portfolio-card portfolio-part">
          <div className="portfolio-card-copy">
            <span>Pokémon</span>

            <strong>
              {money(
                collection.summary?.pokemon_total ??
                  collection.summary?.known_market_total ??
                  0
              )}
            </strong>

            <small>
              {collection.summary?.item_count || 0} entries · Small Hits{" "}
              {money(collection.summary?.small_hits_total || 0)}
            </small>
          </div>
        </div>

        <button
          type="button"
          className="portfolio-card portfolio-part sports-part"
          onClick={() =>
            document.getElementById("sports")?.scrollIntoView({ behavior: "smooth" })
          }
          title="Go to Sports"
        >
          <div className="portfolio-card-copy">
            <span>Sports cards</span>

            <strong>{money(collection.summary?.sports_total || 0)}</strong>

            <small>
              {collection.summary?.sports_card_count || 0}{" "}
              {collection.summary?.sports_card_count === 1 ? "card" : "cards"}
            </small>
          </div>
        </button>
      </section>

      <Dashboard
        refreshKey={dashboardVersion}
        actions={
          <div className="refresh-control">
            <div className="refresh-buttons">
              <button
                type="button"
                className="sync-button primary"
                onClick={handleSyncNow}
                disabled={syncing || cooldownMinutes > 0}
                title={
                  cooldownMinutes > 0
                    ? "Prices were synced recently. Refresh Prices can run once every 15 minutes."
                    : undefined
                }
              >
                {syncing && !gradedRunning && !smallHitsRunning
                  ? "Syncing…"
                  : cooldownMinutes > 0
                    ? `Refresh in ${cooldownMinutes} min`
                    : "Refresh Prices"}
              </button>

              <button
                type="button"
                className="sync-button"
                onClick={handleGradedRefresh}
                disabled={syncing}
              >
                {gradedRunning ? "Refreshing…" : "Refresh Graded Cards"}
              </button>

              {/* Asks "Are you sure?" first, like the drawer's button. */}
              <button
                type="button"
                className="sync-button"
                onClick={handleSmallHitsSync}
                disabled={syncing || smallHitItems.length === 0}
              >
                {smallHitsRunning ? "Syncing…" : "Sync Small Hits"}
              </button>
            </div>

            {syncNotice && (
              <small className={`refresh-notice ${syncNotice.tone}`} role="status">
                {syncNotice.text}
              </small>
            )}

            {showingSaved && <small>Showing your last saved values · updating…</small>}
            <small>{refreshStatusText(refreshStatus)}</small>
            <small>{gradedRefreshText(refreshStatus)}</small>
          </div>
        }
      />

      <section className="search-panel">
        <div className="panel-heading">
          <div>
            <h2>Add a card</h2>
          </div>

        </div>

        {!smallHitsMounted && renderCardSearch()}
      </section>

      {!smallHitsMounted && renderStatus()}

      <section className="collection-panel">
        <div className="panel-heading">
          <div>
            <p className="eyebrow">YOUR CARDS</p>
            <h2>Collection</h2>
          </div>

          <div className="collection-heading-actions">
            <button
              type="button"
              className="small-hits-button mobile-only"
              onClick={openSmallHits}
            >
              Small Hits
            </button>

            <div className="collection-meta">
              <span>
                Missing owned value:{" "}
                <strong>
                  {collection.summary
                    ?.items_missing_owned_value || 0}
                </strong>
              </span>
            </div>

            <div className="range-tabs" role="group" aria-label="Collection view">
              {[
                { key: "table", label: "Table" },
                { key: "gallery", label: "Gallery" },
              ].map(({ key, label }) => (
                <button
                  type="button"
                  key={key}
                  className={collectionView === key ? "active" : ""}
                  aria-pressed={collectionView === key}
                  onClick={() => setCollectionView(key)}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
        </div>

        {!loadingCollection && collection.items.length > 0 && (
          <div className="collection-search">
            <input
              type="search"
              value={collectionQuery}
              onChange={(event) =>
                setCollectionQuery(event.target.value)
              }
              placeholder="Search your collection by name, set, number, grade..."
              aria-label="Search your collection"
            />

            {searchingCollection && (
              <span>
                Showing {filteredItems.length} of{" "}
                {collection.items.length}
              </span>
            )}
            <div className="mobile-sort">
              <select
                value={sort.key}
                onChange={(event) => {
                  const column = COLLECTION_COLUMNS.find((each) => each.key === event.target.value);
                  setSort({ key: column.key, direction: column.numeric ? "desc" : "asc" });
                }}
                aria-label="Sort by"
              >
                {COLLECTION_COLUMNS.filter((column) => column.key).map((column) => (
                  <option key={column.key} value={column.key}>
                    Sort: {column.label}
                  </option>
                ))}
              </select>

              <button
                type="button"
                className="secondary-button"
                aria-label={sort.direction === "asc" ? "Ascending" : "Descending"}
                onClick={() =>
                  setSort((current) => ({
                    ...current,
                    direction: current.direction === "asc" ? "desc" : "asc",
                  }))
                }
              >
                {sort.direction === "asc" ? "↑" : "↓"}
              </button>
            </div>
          </div>
        )}

        {loadingCollection ? (
          <div className="empty-state">
            Loading collection…
          </div>
        ) : regularItems.length === 0 && !searchingCollection ? (
          <div className="empty-state">
            Search for a card above and add your first card.
          </div>
        ) : collectionView === "gallery" ? (
          <div
            className="collection-gallery"
            hidden={filteredItems.length === 0}
          >
            {sortedItems.map((item) => (
              <article className="gallery-card" key={item.id}>
                {item.card.image_url || slabPhoto(item) ? (
                  <ItemImage
                    item={item}
                    onClick={() => openZoom(item.card, ownedDetails(item))}
                  />
                ) : (
                  <div className="gallery-placeholder">No image</div>
                )}

                <strong className="gallery-title">
                  {cardTitle(item.card)}
                </strong>

                <span className="gallery-value">
                  {money(item.owned_market_value_total)}
                </span>

                <span className="gallery-grade">
                  {gradeLabel(item.ownership_grade)}
                  {variantLabel(item.card.variant)
                    ? ` · ${variantLabel(item.card.variant)}`
                    : ""}
                  {item.quantity > 1 ? ` · Qty ${item.quantity}` : ""}
                  {searchingCollection && item.small_hit ? " · Small hit" : ""}
                </span>
              </article>
            ))}
          </div>
        ) : (
          renderTable(sortedItems, searchingCollection)
        )}

        {!loadingCollection &&
          searchingCollection &&
          filteredItems.length === 0 && (
            <div className="empty-state">
              No cards in your collection match "
              {collectionQuery.trim()}".
            </div>
          )}
      </section>

      {/* Sports changes move the totals above and the chart. */}
      <SportsCards refreshKey={remoteChanges} onChange={() => loadCollection()} />

      {smallHitsMounted && (
        <div
          className={`modal-backdrop small-hits-backdrop ${smallHitsShown ? "open" : ""}`}
          // A click anywhere off the drawer slides it back down and closes
          // it; one that started inside it (e.g. selecting text) doesn't.
          onMouseDown={(event) => {
            backdropPressed.current = event.target === event.currentTarget;
          }}
          onClick={(event) => {
            if (backdropPressed.current && event.target === event.currentTarget) {
              closeSmallHits();
            }
            backdropPressed.current = false;
          }}
        >
          <section
            className="small-hits-drawer"
            role="dialog"
            aria-modal="true"
            aria-label="Small Hits"
          >
            <div className="small-hits-header">
              <div className="small-hits-summary">
                <p className="eyebrow">SMALL HITS</p>
                <h2>{money(collection.summary?.small_hits_total || 0)}</h2>
                <span>
                  {smallHitItems.length} {smallHitItems.length === 1 ? "card" : "cards"} ·
                  {refreshStatus?.small_hits?.finished_at
                    ? ` last synced ${pullTime(refreshStatus.small_hits.finished_at)}`
                    : " not synced here yet"}
                </span>
              </div>

              {/* Kept well away from the close button so closing never
                  starts a sync by accident. */}
              <button
                type="button"
                className="small-hits-sync-button"
                onClick={handleSmallHitsSync}
                disabled={syncing || smallHitItems.length === 0}
              >
                {smallHitsRunning ? "Syncing…" : "SYNC SMALL HITS"}
              </button>

              <button
                type="button"
                className="close-button small-hits-close"
                aria-label="Close Small Hits"
                onClick={closeSmallHits}
              >
                ×
              </button>
            </div>

            <div className="small-hits-body">
              {!smallHitSearchOpen && renderStatus()}

              <div className="small-hits-toolbar">
                <button
                  type="button"
                  className="sync-button primary"
                  onClick={openSmallHitSearch}
                >
                  + Add Card
                </button>
              </div>

              {smallHitItems.length > 0 && (
                <div className="collection-search">
                  <input
                    type="search"
                    value={smallHitsQuery}
                    onChange={(event) => setSmallHitsQuery(event.target.value)}
                    placeholder="Search your small hits by name, set, number..."
                    aria-label="Search your small hits"
                  />

                  {smallHitsQuery.trim() && (
                    <span>
                      Showing {filteredSmallHits.length} of {smallHitItems.length}
                    </span>
                  )}
                </div>
              )}

              {smallHitItems.length === 0 ? (
                <div className="empty-state">
                  Use Add Card to add your first small hit.
                </div>
              ) : filteredSmallHits.length === 0 ? (
                <div className="empty-state">
                  No small hits match "{smallHitsQuery.trim()}".
                </div>
              ) : (
                renderTable(sortedSmallHits)
              )}
            </div>
          </section>
        </div>
      )}

      {smallHitsMounted && smallHitSearchOpen && (
        <div
          className="modal-backdrop"
          onMouseDown={(event) => {
            searchBackdropPressed.current = event.target === event.currentTarget;
          }}
          onClick={(event) => {
            if (searchBackdropPressed.current && event.target === event.currentTarget) {
              closeSmallHitSearch();
            }
            searchBackdropPressed.current = false;
          }}
        >
          <div
            className="modal small-hit-search-modal"
            role="dialog"
            aria-modal="true"
            aria-label="Add a small hit"
          >
            <div className="modal-heading">
              <div>
                <p className="eyebrow">ADD TO SMALL HITS</p>
                <h2>Search Pokémon cards</h2>
                <span>Cards you add here go to Small Hits.</span>
              </div>

              <button
                type="button"
                className="close-button"
                aria-label="Close"
                onClick={closeSmallHitSearch}
              >
                ×
              </button>
            </div>

            {renderStatus()}

            {renderCardSearch()}
          </div>
        </div>
      )}

      {addForm.card && (
        <div className="modal-backdrop">
          <form
            className="modal"
            onSubmit={handleAdd}
          >
            <div className="modal-heading">
              <div>
                <p className="eyebrow">
                  {addForm.smallHit ? "ADD TO SMALL HITS" : "ADD TO COLLECTION"}
                </p>

                <h2>
                  {cardTitle(addForm.card)}
                </h2>

                <span>
                  {addForm.card.set_name}
                </span>

                <div className="add-variant-row">
                  <span>Variant:</span>
                  <VariantPill variant={addForm.card.variant} />
                </div>

                {otherVariants(addForm.card).length > 0 && (
                  <p className="variant-warning">
                    This card also comes as{" "}
                    {otherVariants(addForm.card)
                      .map((other) => variantLabel(other.variant))
                      .join(", ")}
                    , priced separately. Make sure this is the one you own.
                  </p>
                )}
              </div>

              <button
                type="button"
                className="close-button"
                onClick={() =>
                  setAddForm(emptyAddForm())
                }
              >
                ×
              </button>
            </div>

            <label>
              What do you own?

              <select
                value={addForm.ownership_grade}
                onChange={(event) =>
                  setAddForm((current) => ({
                    ...current,
                    ownership_grade:
                      event.target.value,
                  }))
                }
              >
                {GRADES.map((grade) => (
                  <option
                    value={grade}
                    key={grade}
                  >
                    {gradeLabel(grade)}
                  </option>
                ))}
              </select>
            </label>

            <label>
              Quantity

              <input
                type="number"
                min="1"
                max="100"
                value={addForm.quantity}
                onChange={(event) =>
                  setAddForm((current) => ({
                    ...current,
                    quantity: event.target.value,
                  }))
                }
              />
            </label>

            <label>
              Purchase price per card (optional)

              <input
                type="number"
                min="0"
                step="0.01"
                value={addForm.purchase_price}
                onChange={(event) =>
                  setAddForm((current) => ({
                    ...current,
                    purchase_price:
                      event.target.value,
                  }))
                }
                placeholder="25.00"
              />
            </label>

            <label>
              Notes (optional)

              <textarea
                value={addForm.notes}
                onChange={(event) =>
                  setAddForm((current) => ({
                    ...current,
                    notes: event.target.value,
                  }))
                }
                placeholder="Pulled from a Power Pack, bought at a show, etc."
              />
            </label>

            <div className="modal-actions">
              <button
                type="button"
                className="secondary-button"
                onClick={() =>
                  setAddForm(emptyAddForm())
                }
              >
                Cancel
              </button>

              <button type="submit" disabled={adding}>
                {adding ? "Adding…" : "Add Card"}
              </button>
            </div>
          </form>
        </div>
      )}

      {psaForm.item && (
        <div className="modal-backdrop">
          <form
            className="modal wide-modal"
            onSubmit={handleSavePsa}
          >
            <div className="modal-heading">
              <div>
                <p className="eyebrow">
                  PSA MARKET VALUES
                </p>

                <h2>
                  {cardTitle(psaForm.item.card)}
                </h2>

                <span>
                  Type values you checked yourself, or press Fill
                  from recent sales to start from the median of
                  this card's recent eBay PSA sales. Prices you
                  type stay as they are; ones filled from sales
                  are kept up to date by Refresh Graded Cards
                  only if a refresh set them.
                </span>
              </div>

              <button
                type="button"
                className="close-button"
                onClick={() =>
                  setPsaForm(emptyPsaForm())
                }
              >
                ×
              </button>
            </div>

            <label>
              Source name

              <input
                value={psaForm.source}
                onChange={(event) =>
                  setPsaForm((current) => ({
                    ...current,
                    source: event.target.value,
                  }))
                }
                required
              />
            </label>

            <label>
              Source page URL (recommended)

              <div className="url-input-row">
                <input
                  type="url"
                  value={psaForm.source_url}
                  onChange={(event) =>
                    setPsaForm((current) => ({
                      ...current,
                      source_url:
                        event.target.value,
                    }))
                  }
                  placeholder="https://..."
                />

                {psaForm.source_url && (
                  <button
                    type="button"
                    className="url-clear-button"
                    aria-label="Remove source URL"
                    title="Remove source URL"
                    onClick={() =>
                      setPsaForm((current) => ({
                        ...current,
                        source_url: "",
                      }))
                    }
                  >
                    ×
                  </button>
                )}
              </div>
            </label>

            <div className="grade-input-grid">
              {[
                "psa_8",
                "psa_9",
                "psa_10",
              ].map((field, index) => (
                <label key={field}>
                  PSA {index + 8}

                  <input
                    type="number"
                    min="0"
                    step="0.01"
                    value={psaForm[field]}
                    onChange={(event) =>
                      setPsaForm((current) => ({
                        ...current,
                        [field]:
                          event.target.value,
                      }))
                    }
                    placeholder="0.00"
                  />
                </label>
              ))}
            </div>

            {psaNote && <div className="modal-tip">{psaNote}</div>}

            <div className="modal-tip">
              Recommended starting point: on the exact
              PSA CardFacts page for the card, use the{" "}
              <strong>Average Price</strong> column for
              PSA 7, 8, 9 and 10. Make sure
              edition/variant matches exactly.
            </div>

            <div className="modal-actions">
              <button
                type="button"
                className="secondary-button"
                onClick={() =>
                  setPsaForm(emptyPsaForm())
                }
              >
                Cancel
              </button>

              <button
                type="button"
                className="secondary-button"
                onClick={fillPsaFromSales}
                disabled={savingPsa || fillingPsa}
                title="Fills PSA 8, 9 and 10 with the median of this card's recent eBay sales"
              >
                {fillingPsa ? "Looking up…" : "Fill from recent sales"}
              </button>

              <button type="submit" disabled={savingPsa}>
                Save PSA Values
              </button>
            </div>
          </form>
        </div>
      )}

      {variantItem && (
        <div className="modal-backdrop">
          <form className="modal" onSubmit={handleSaveVariant}>
            <div className="modal-heading">
              <div>
                <p className="eyebrow">WHICH VARIANT DO YOU OWN?</p>
                <h2>{cardTitle(variantItem.card)}</h2>
                <span>{variantItem.card.set_name}</span>
              </div>

              <button
                type="button"
                className="close-button"
                onClick={() => setVariantItem(null)}
              >
                ×
              </button>
            </div>

            <p className="modal-tip">
              Each variant has its own market price. Reverse Holo has the
              shine on the card body outside the artwork; Holo has it on the
              artwork.
            </p>

            <div className="variant-options">
              {(variantItem.variant_info?.options || []).map((option) => (
                <label
                  key={option.poketrace_id}
                  className={`variant-option ${
                    variantChoice === option.poketrace_id ? "selected" : ""
                  }`}
                >
                  <input
                    type="radio"
                    name="variant"
                    value={option.poketrace_id}
                    checked={variantChoice === option.poketrace_id}
                    onChange={() => setVariantChoice(option.poketrace_id)}
                  />

                  {option.image_url && (
                    <img src={option.image_url} alt={option.label || ""} />
                  )}

                  <span className="variant-option-copy">
                    <strong>{option.label || variantLabel(option.variant)}</strong>
                    <span>
                      {option.raw_market_estimate !== null &&
                      option.raw_market_estimate !== undefined
                        ? `Raw ${money(option.raw_market_estimate)}`
                        : "No raw price yet"}
                      {option.poketrace_id === variantItem.card.poketrace_id
                        ? " · saved now"
                        : ""}
                    </span>
                  </span>
                </label>
              ))}
            </div>

            <div className="modal-actions">
              <button
                type="button"
                className="secondary-button"
                onClick={() => setVariantItem(null)}
              >
                Cancel
              </button>

              <button type="submit" disabled={savingVariant || !variantChoice}>
                {savingVariant
                  ? "Saving…"
                  : variantChoice === variantItem.card.poketrace_id
                    ? "Confirm variant"
                    : "Switch variant"}
              </button>
            </div>
          </form>
        </div>
      )}

      <CardZoomModal card={zoomedCard} onClose={closeZoom} />
    </main>
  );
}

export default App;