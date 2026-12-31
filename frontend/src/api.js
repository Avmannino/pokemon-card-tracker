import cardImages from "./cardImages.json";

// Your own card images by card id, replacing the catalog's image_url.
function applyCardImages(value) {
  if (Array.isArray(value)) {
    value.forEach(applyCardImages);
  } else if (value && typeof value === "object") {
    if ("image_url" in value && cardImages[value.id]) {
      value.image_url = `${import.meta.env.BASE_URL}${cardImages[value.id]}`;
    }

    Object.values(value).forEach(applyCardImages);
  }

  return value;
}

const API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL || "http://localhost:8000";

// What the page opens with. The last response to each is kept in this
// browser, so your cards show straight away while fresh ones load.
const SAVED_PATHS = ["/api/collection", "/api/portfolio/dashboard", "/api/grading-opportunities"];
const SAVED_RESPONSES = "saved-responses";

function saveResponse(path, response) {
  if (!response.ok || !SAVED_PATHS.includes(path.split("?")[0])) {
    return;
  }

  // Unavailable in some private windows; the page just loads without it.
  try {
    const copy = response.clone();
    caches
      .open(SAVED_RESPONSES)
      .then((saved) => saved.put(`${API_BASE_URL}${path}`, copy))
      .catch(() => {});
  } catch {
    // Nothing saved.
  }
}

// The last response saved for a GET path, or null.
async function savedResponse(path) {
  try {
    const saved = await caches.open(SAVED_RESPONSES);
    const response = await saved.match(`${API_BASE_URL}${path}`, { ignoreVary: true });
    return response ? applyCardImages(await response.json()) : null;
  } catch {
    return null;
  }
}

async function request(path, options = {}) {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    // Always the server's current data, never a copy the browser kept.
    cache: "no-store",
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  });

  if (!options.method) {
    saveResponse(path, response);
  }

  let payload = null;

  try {
    payload = await response.json();
  } catch {
    payload = null;
  }

  if (!response.ok) {
    const detail =
      payload?.detail ||
      `Request failed with HTTP ${response.status}`;
    throw new Error(detail);
  }

  return applyCardImages(payload);
}

export function searchCards(query) {
  const params = new URLSearchParams({ q: query });
  return request(`/api/search?${params.toString()}`);
}

export function getCollection() {
  return request("/api/collection");
}

export function getSavedCollection() {
  return savedResponse("/api/collection");
}

export function getPortfolioDashboard() {
  return request("/api/portfolio/dashboard");
}

export function getSavedPortfolioDashboard() {
  return savedResponse("/api/portfolio/dashboard");
}

// Raw cards ranked by grading upside, from stored prices only. `gradingCost`
// null = the backend's default.
export function getGradingOpportunities(gradingCost = null) {
  return request(gradingOpportunitiesPath(gradingCost));
}

export function getSavedGradingOpportunities(gradingCost = null) {
  return savedResponse(gradingOpportunitiesPath(gradingCost));
}

function gradingOpportunitiesPath(gradingCost) {
  const params = gradingCost === null ? "" : `?grading_cost=${encodeURIComponent(gradingCost)}`;
  return `/api/grading-opportunities${params}`;
}

// Grading checker: any card from the card search - owned or not - and its
// grading outlook from recent PSA sales, without adding it.
export function checkGradingCard(card, gradingCost = null) {
  const params =
    gradingCost === null || gradingCost === undefined
      ? ""
      : `?grading_cost=${encodeURIComponent(gradingCost)}`;
  return request(`/api/grading-checker/card${params}`, {
    method: "POST",
    body: JSON.stringify({
      poketrace_id: card.poketrace_id,
      name: card.name,
      card_number: card.card_number,
      set_name: card.set_name,
      variant: card.variant,
      rarity: card.rarity,
      image_url: card.image_url,
      tcgplayer_id: card.tcgplayer_id ? String(card.tcgplayer_id) : null,
      raw_value: card.raw_market_estimate ?? null,
    }),
  });
}

// A card's PSA 8 / 9 / 10 prices from its recent sales (nothing is saved).
export function getRecentGradedPrices(cardId) {
  return request(`/api/cards/${cardId}/recent-graded-prices`);
}

export function addCollectionItem(payload) {
  return request("/api/collection", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

// Sets how many copies of a card you hold (1 or more); more copies count as
// cards added, fewer as cards removed.
export function setCollectionQuantity(itemId, quantity) {
  return request(`/api/collection/${itemId}`, {
    method: "PATCH",
    body: JSON.stringify({ quantity }),
  });
}

// Removes `quantity` copies (all of them if omitted).
export function deleteCollectionItem(itemId, quantity) {
  const params = quantity ? `?quantity=${quantity}` : "";

  return request(`/api/collection/${itemId}${params}`, {
    method: "DELETE",
  });
}

// Confirms (same id) or corrects (another variant of the printing) which
// variant a collection card is.
export function setCollectionVariant(itemId, poketraceId) {
  return request(`/api/collection/${itemId}/variant`, {
    method: "POST",
    body: JSON.stringify({ poketrace_id: poketraceId }),
  });
}

export function getRefreshStatus() {
  return request("/api/refresh-status");
}

// Starts a real price sync in the background; poll getRefreshStatus() for
// progress.
export function startSync() {
  return request("/api/refresh-now", {
    method: "POST",
  });
}

// Updates your graded cards' PSA prices from recent sales in the
// background; only ever started by the Refresh Graded Cards button.
export function startGradedRefresh() {
  return request("/api/refresh-graded", {
    method: "POST",
  });
}

// Prices the cards in the Small Hits drawer in the background; only ever
// started by its SYNC SMALL HITS button.
export function startSmallHitsSync() {
  return request("/api/refresh-small-hits", {
    method: "POST",
  });
}

// --- Sports section (CardSight AI) ---

// Your sports cards from saved data; never calls CardSight.
export function getSportsCollection() {
  return request("/api/sports/collection");
}

// One CardSight call (repeats within the hour are free).
export function searchSportsCards({ name, year, number, set }) {
  const params = new URLSearchParams({ name: name.trim() });
  if (year?.trim()) params.set("year", year.trim());
  if (number?.trim()) params.set("number", number.trim());
  if (set?.trim()) params.set("set", set.trim());
  return request(`/api/sports/search?${params.toString()}`);
}

// Values and grading outlook for up to 100 cards: at most one CardSight
// call, none for cards checked recently.
export function getSportsPrices(cardsightIds) {
  return request("/api/sports/prices", {
    method: "POST",
    body: JSON.stringify({ cardsight_ids: cardsightIds }),
  });
}

export function addSportsCard(payload) {
  return request("/api/sports/items", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

// A card CardSight doesn't have, with your own value.
export function addSportsManualCard(payload) {
  return request("/api/sports/manual-items", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

// Only the fields given change; manual_value null clears your own value.
export function updateSportsCard(itemId, fields) {
  return request(`/api/sports/items/${itemId}`, {
    method: "PATCH",
    body: JSON.stringify(fields),
  });
}

export function deleteSportsCard(itemId) {
  return request(`/api/sports/items/${itemId}`, { method: "DELETE" });
}

// Reprices every sports card (one CardSight call per 100 cards).
export function refreshSportsPrices() {
  return request("/api/sports/refresh", { method: "POST" });
}

// CardSight's catalog image, for a card with no sale photo.
export function sportsImageUrl(cardsightId) {
  return `${API_BASE_URL}/api/sports/image/${cardsightId}`;
}

export function saveGradedValues(cardId, payload) {
  return request(`/api/cards/${cardId}/graded-values`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
