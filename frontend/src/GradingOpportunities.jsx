import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import {
  checkGradingCard,
  getGradingOpportunities,
  getSavedGradingOpportunities,
  searchCards,
} from "./api.js";
import { cardTitle, gemRate, money, variantLabel } from "./format.js";

// Your grading cost per card, remembered on this device. Unset = the
// backend's default (GRADING_COST, $30).
const COST_KEY = "gradingCostPerCard";

function savedCost() {
  try {
    const value = window.localStorage.getItem(COST_KEY);
    return value === null || value === "" ? null : Number(value);
  } catch {
    return null;
  }
}

function saveCost(value) {
  try {
    if (value === null) {
      window.localStorage.removeItem(COST_KEY);
    } else {
      window.localStorage.setItem(COST_KEY, String(value));
    }
  } catch {
    // Not saved; the cost still applies until the page reloads.
  }
}

function signedMoney(value) {
  if (value === null || value === undefined) {
    return "—";
  }
  return `${value < 0 ? "−" : "+"}${money(Math.abs(value))}`;
}

function tone(value) {
  return value > 0 ? "positive" : value < 0 ? "negative" : "flat";
}

function multiple(value) {
  return value === null || value === undefined ? "—" : `${value.toFixed(1)}x`;
}

const LABEL_TONES = {
  "Excellent Opportunity": "excellent",
  "Strong Opportunity": "strong",
  "Moderate Opportunity": "moderate",
  "High Risk": "risky",
  "Not Worth Grading": "skip",
  "Not Enough Data": "unavailable",
};

// The chances behind the expected net, for its sub-line.
function odds(row) {
  return row.psa10_chance !== null && row.psa10_chance !== undefined
    ? `${row.psa10_chance.toFixed(0)}% chance of a 10`
    : null;
}

// PokeInvest asks for "Prices by PokeInvest" wherever its prices appear.
function PokeInvestCredit() {
  return (
    <a href="https://www.pokeinvest.io" target="_blank" rel="noreferrer">
      Prices by PokeInvest
    </a>
  );
}

const SORTS = {
  score: { label: "Opportunity score", value: (row) => row.score },
  expected_net: { label: "Expected net", value: (row) => row.expected_net },
  psa10_value: { label: "PSA 10 value", value: (row) => row.psa10_value },
  raw_value: { label: "Raw value", value: (row) => row.raw_value },
  psa10_multiple: { label: "PSA 10 multiple", value: (row) => row.psa10_multiple },
  psa10_net: { label: "PSA 10 net upside", value: (row) => row.psa10_net },
  psa9_net: { label: "PSA 9 outcome", value: (row) => row.psa9_net },
  gem_rate: { label: "Gem rate", value: (row) => row.gem_rate },
  name: { label: "Card name", value: (row) => cardTitle(row.card).toLowerCase() },
};

function sortRows(rows, key) {
  const value = SORTS[key].value;

  return [...rows].sort((a, b) => {
    // Cards without graded prices always go last.
    if (a.available !== b.available) {
      return a.available ? -1 : 1;
    }

    const left = value(a);
    const right = value(b);
    if (left === null || left === undefined) return 1;
    if (right === null || right === undefined) return -1;
    if (typeof left === "string") return left.localeCompare(right);
    return right - left;
  });
}

function zoomDetails(row) {
  return {
    grade: "RAW",
    valueEach: row.raw_value,
    variant: row.card.variant,
    grading: row,
  };
}

// "of 1,234 graded" under a gem rate (or under "—" when too few are graded
// for one).
function gradedCount(row) {
  return row.psa_graded ? `of ${row.psa_graded.toLocaleString("en-US")} graded` : null;
}

function LabelPill({ row }) {
  if (!row.available) {
    return <span className="grading-label unavailable">Graded pricing unavailable</span>;
  }

  return (
    <span className={`grading-label ${LABEL_TONES[row.label] || ""}`} title={row.risk_note}>
      {row.label}
    </span>
  );
}

// On phones, where each row is a card, `visibleRows` limits how many show at
// once; the rest scroll. The height is measured from the rendered cards,
// since their height varies.
function useVisibleRows(scrollRef, visibleRows, rows) {
  useLayoutEffect(() => {
    const box = scrollRef.current;
    if (!box) {
      return undefined;
    }

    function measure() {
      const cards = box.querySelectorAll("tbody tr");
      const phone = window.matchMedia("(max-width: 620px)").matches;

      if (!visibleRows || !phone || cards.length <= visibleRows) {
        box.style.maxHeight = "";
        return;
      }

      const first = cards[0];
      const last = cards[visibleRows - 1];
      box.style.maxHeight = `${last.offsetTop + last.offsetHeight - first.offsetTop + 2}px`;
    }

    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [scrollRef, visibleRows, rows]);
}

function OpportunityTable({ rows, onZoom, visibleRows }) {
  const scrollRef = useRef(null);
  useVisibleRows(scrollRef, visibleRows, rows);

  return (
    <div
      className={`collection-scroll ${visibleRows ? "grading-scroll" : ""}`}
      ref={scrollRef}
    >
      <table className="collection-table grading-table">
        <thead>
          <tr>
            <th>Card</th>
            <th>Raw</th>
            <th>PSA 9</th>
            <th>PSA 10</th>
            <th>PSA 10 premium</th>
            <th>PSA 10 net</th>
            <th>PSA 9 net</th>
            <th title="Share of PSA-graded copies that got a PSA 10 (PSA population report, via PokeTrace)">
              Gem rate
            </th>
            <th title="What grading nets on average, from each grade's chance in PSA's population report">
              Expected
            </th>
            <th>Score</th>
          </tr>
        </thead>

        <tbody>
          {rows.map((row) => (
            <tr
              key={row.card.id}
              className="grading-row"
              onClick={() => onZoom(row.card, zoomDetails(row))}
            >
              <td className="cell-card">
                <div className="table-card-cell">
                  {row.card.image_url && <img src={row.card.image_url} alt="" />}

                  <div>
                    <strong>{cardTitle(row.card)}</strong>
                    <span>
                      {row.card.set_name || "Unknown set"}
                      {variantLabel(row.card.variant) ? ` · ${variantLabel(row.card.variant)}` : ""}
                      {row.quantity > 1 ? ` · ×${row.quantity}` : ""}
                    </span>
                    <LabelPill row={row} />
                    {row.small_hit && <span className="variant-pill small-hit-pill">Small hit</span>}
                  </div>
                </div>
              </td>

              <td data-label="Raw">{money(row.raw_value)}</td>

              {row.available ? (
                <>
                  <td data-label="PSA 9">
                    {money(row.psa9_value)}
                    {row.psa9_multiple !== null && (
                      <span className="grading-sub">{multiple(row.psa9_multiple)}</span>
                    )}
                  </td>
                  <td data-label="PSA 10">
                    {money(row.psa10_value)}
                    <span className="grading-sub">{multiple(row.psa10_multiple)}</span>
                  </td>
                  <td data-label="PSA 10 premium">
                    {signedMoney(row.psa10_premium)}
                    <span className="grading-sub">
                      {row.psa10_premium_pct !== null ? `${row.psa10_premium_pct.toFixed(0)}%` : ""}
                    </span>
                  </td>
                  <td data-label="PSA 10 net" className={tone(row.psa10_net)}>{signedMoney(row.psa10_net)}</td>
                  <td data-label="PSA 9 net" className={tone(row.psa9_net)}>{signedMoney(row.psa9_net)}</td>
                  <td data-label="Gem rate">
                    {gemRate(row.gem_rate)}
                    {gradedCount(row) && <span className="grading-sub">{gradedCount(row)}</span>}
                  </td>
                  <td data-label="Expected" className={tone(row.expected_net)}>
                    {signedMoney(row.expected_net)}
                    {odds(row) && <span className="grading-sub">{odds(row)}</span>}
                  </td>
                  <td data-label="Score">
                    <strong>{row.score}</strong>
                  </td>
                </>
              ) : (
                <td colSpan={8} className="grading-unavailable cell-wide">
                  {row.unavailable_reason}
                </td>
              )}

            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// Look up any card - owned or not - and see its grading outlook: its raw
// price from the card search, PSA 9 / PSA 10 from recent sales of that exact
// card and PSA's population report. Scored exactly like your own raw cards.
function GradingChecker({ gradingCost }) {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState(null);
  const [checked, setChecked] = useState(null);
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  async function check(card) {
    setBusy("Checking…");
    setError("");
    setChecked(card);
    try {
      setResult(await checkGradingCard(card, gradingCost));
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy("");
    }
  }

  async function search(event) {
    event.preventDefault();
    const text = query.trim();
    if (text.length < 2) {
      return;
    }

    setResult(null);
    setError("");

    setBusy("Searching…");
    try {
      const data = await searchCards(text);
      const found = data.results || [];
      setResults(found);
      setBusy("");
      if (found.length === 1) {
        await check(found[0]);
      }
    } catch (err) {
      setError(err.message);
      setBusy("");
    }
  }

  // A new grading cost re-checks the card on screen.
  useEffect(() => {
    if (result && checked) {
      check(checked);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [gradingCost]);

  return (
    <div className="grading-checker">
      <form className="search-form" onSubmit={search}>
        <input
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Card name and number, e.g. Hoothoot TG12"
          aria-label="Check a card's grading outlook"
        />
        <button type="submit" disabled={Boolean(busy)}>
          {busy || "Check"}
        </button>
      </form>

      {error && <div className="status error">{error}</div>}

      {results && results.length === 0 && (
        <div className="empty-state small">No cards matched that search.</div>
      )}

      {results && results.length > 1 && !result && (
        <div className="checker-results">
          {results.map((card) => (
            <button
              type="button"
              key={card.poketrace_id}
              className="search-suggestion"
              onClick={() => check(card)}
              disabled={Boolean(busy)}
            >
              {card.image_url ? <img src={card.image_url} alt="" /> : <span className="search-suggestion-thumb" />}

              <span className="search-suggestion-copy">
                <strong>{card.name}</strong>
                <span>
                  {card.set_name}
                  {card.card_number ? ` · #${card.card_number}` : ""}
                  {variantLabel(card.variant) ? ` · ${variantLabel(card.variant)}` : ""}
                </span>
              </span>

              <span className="search-suggestion-price">{money(card.raw_market_estimate)}</span>
            </button>
          ))}
        </div>
      )}

      {result && (
        <div className="checker-result">
          {result.card.image_url && <img src={result.card.image_url} alt="" />}

          <div className="checker-body">
            <div className="checker-title">
              <strong>{result.card.name}</strong>
              <span>
                {result.card.set_name}
                {result.card.card_number ? ` · #${result.card.card_number}` : ""}
                {results && results.length > 1 && (
                  <>
                    {" · "}
                    <button type="button" className="text-button" onClick={() => setResult(null)}>
                      Back to results
                    </button>
                  </>
                )}
              </span>
              <span>
                <LabelPill row={result} />
                {result.available && ` Score ${result.score}/100`}
              </span>
            </div>

            {result.available ? (
              <>
                <div className="checker-grid">
                  {[
                    ["Raw", money(result.raw_value), null],
                    ["PSA 9", money(result.psa9_value), multiple(result.psa9_multiple)],
                    ["PSA 10", money(result.psa10_value), multiple(result.psa10_multiple)],
                    ["PSA 10 net", signedMoney(result.psa10_net), null, tone(result.psa10_net)],
                    ["PSA 9 net", signedMoney(result.psa9_net), null, tone(result.psa9_net)],
                    ["Gem rate", gemRate(result.gem_rate), gradedCount(result)],
                    ["Expected", signedMoney(result.expected_net), odds(result), tone(result.expected_net)],
                    ["Grading cost", money(result.grading_cost), null],
                  ].map(([label, value, sub, valueTone]) => (
                    <div key={label}>
                      <span>{label}</span>
                      <strong className={valueTone || ""}>{value}</strong>
                      {sub && <small>{sub}</small>}
                    </div>
                  ))}
                </div>

                <p className="grading-outcomes-note">{result.risk_note}</p>

                <ul className="checker-parts">
                  {result.score_parts.map((part) => (
                    <li key={part.name}>
                      {part.name}: {part.points}/{part.max} · {part.detail}
                    </li>
                  ))}
                </ul>
              </>
            ) : (
              <p className="grading-outcomes-note">{result.unavailable_reason}</p>
            )}

            {result.population_note && <p className="grading-outcomes-note">{result.population_note}</p>}

            {result.credits?.includes("PokeInvest") && (
              <p className="grading-outcomes-note">
                Some PSA prices: <PokeInvestCredit />.
              </p>
            )}

            <p className="grading-outcomes-note">
              PSA prices are the median of recent eBay sales (last 30 days). Market opportunity
              only. Actual grade depends on card condition.
            </p>
          </div>
        </div>
      )}
    </div>
  );
}

// Raw cards you own, ranked by how much a PSA 10 (and a PSA 9) would be
// worth over the raw card plus grading. Built from stored prices only.
function GradingOpportunities({ refreshKey, onZoom }) {
  const [report, setReport] = useState(null);
  const [error, setError] = useState("");
  const [cost, setCost] = useState(savedCost);
  const [costDraft, setCostDraft] = useState("");
  const [showAll, setShowAll] = useState(false);
  const [showChecker, setShowChecker] = useState(false);
  const [sortKey, setSortKey] = useState("score");
  const [filters, setFilters] = useState({
    minPsa10: "",
    minMultiple: "",
    minNet: "",
    set: "",
    language: "",
    variant: "",
  });

  useEffect(() => {
    let cancelled = false;

    if (!report) {
      getSavedGradingOpportunities(cost).then((saved) => {
        if (saved && !cancelled) {
          setReport((current) => current || saved);
          setCostDraft((current) => current || String(saved.grading_cost));
        }
      });
    }

    getGradingOpportunities(cost)
      .then((result) => {
        if (!cancelled) {
          setReport(result);
          setCostDraft(String(result.grading_cost));
          setError("");
        }
      })
      .catch((err) => !cancelled && setError(err.message));

    return () => {
      cancelled = true;
    };
  }, [refreshKey, cost]);

  useEffect(() => {
    if (!showAll) {
      return undefined;
    }
    function handleKeyDown(event) {
      if (event.key === "Escape") {
        setShowAll(false);
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [showAll]);

  const rows = report?.opportunities || [];

  const options = useMemo(() => {
    const unique = (pick) =>
      [...new Set(rows.map(pick).filter(Boolean))].sort((a, b) => a.localeCompare(b));
    return {
      sets: unique((row) => row.card.set_name),
      languages: unique((row) => row.language),
      variants: unique((row) => row.card.variant),
    };
  }, [rows]);

  const visible = useMemo(() => {
    const atLeast = (value, min) =>
      min === "" || (value !== null && value !== undefined && value >= Number(min));

    return sortRows(
      rows.filter(
        (row) =>
          atLeast(row.psa10_value, filters.minPsa10) &&
          atLeast(row.psa10_multiple, filters.minMultiple) &&
          atLeast(row.psa10_net, filters.minNet) &&
          (!filters.set || row.card.set_name === filters.set) &&
          (!filters.language || row.language === filters.language) &&
          (!filters.variant || row.card.variant === filters.variant)
      ),
      sortKey
    );
  }, [rows, filters, sortKey]);

  function applyCost(event) {
    event.preventDefault();
    const value = costDraft.trim() === "" ? null : Number(costDraft);
    if (value !== null && (Number.isNaN(value) || value < 0)) {
      return;
    }
    saveCost(value);
    setCost(value);
  }

  const lastRefresh = report?.last_refresh?.finished_at;
  const top = rows.filter((row) => row.available).slice(0, 5);
  const setFilter = (key) => (event) =>
    setFilters((current) => ({ ...current, [key]: event.target.value }));

  return (
    <section className="analytics-panel grading-panel">
      <div className="grading-heading">
        <div>
          <p className="eyebrow">GRADING OPPORTUNITIES</p>
          <h3>Raw cards with grading upside</h3>
          {report && (
            <small>
              {report.available} of {report.raw_cards} raw cards have graded prices · grading cost{" "}
              {money(report.grading_cost)} per card
            </small>
          )}
          {report && (
            <small>
              PSA prices update daily, about 20 cards at a time (PokemonPriceTracker,
              recent eBay sales for the rest), and gem rates weekly from PSA's
              population report
              {lastRefresh
                ? ` · last ${new Date(lastRefresh).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}`
                : ""}
              .
            </small>
          )}
        </div>

        <div className="grading-heading-actions">
          <button
            type="button"
            className="secondary-button grading-view-all"
            onClick={() => setShowChecker((open) => !open)}
            aria-expanded={showChecker}
          >
            {showChecker ? "Hide checker" : "Check any card"}
          </button>

          {rows.length > 0 && (
            <button type="button" className="secondary-button grading-view-all" onClick={() => setShowAll(true)}>
              View all
            </button>
          )}
        </div>
      </div>

      {showChecker && <GradingChecker gradingCost={report?.grading_cost ?? cost} />}

      {error && <div className="status error">{error}</div>}

      {report && top.length === 0 && (
        <div className="empty-state small">
          None of your raw cards have stored PSA 9 / PSA 10 prices yet.
        </div>
      )}

      {top.length > 0 && (
        <>
          <OpportunityTable rows={top} onZoom={onZoom} visibleRows={2} />
          {top.length > 2 && (
            <small className="sync-more grading-more">
              {top.length - 2} more · scroll the list, or View all for every card
            </small>
          )}
        </>
      )}

      <p className="analytics-note">
        Market opportunity only. Actual grade depends on card condition.
        {rows.some((row) => row.credits?.includes("PokeInvest")) && (
          <>
            {" "}Some PSA prices: <PokeInvestCredit />.
          </>
        )}
      </p>

      {showAll && report && (
        <div
          className="modal-backdrop"
          onClick={(event) => event.target === event.currentTarget && setShowAll(false)}
        >
          <div className="modal grading-modal" role="dialog" aria-modal="true" aria-label="Grading opportunities">
            <div className="modal-heading">
              <div>
                <p className="eyebrow">GRADING OPPORTUNITIES</p>
                <h2>All raw cards</h2>
                <span>
                  {report.available} of {report.raw_cards} have graded prices
                </span>
              </div>

              <button type="button" className="close-button" aria-label="Close" onClick={() => setShowAll(false)}>
                ×
              </button>
            </div>

            <div className="grading-controls">
              <form className="grading-cost" onSubmit={applyCost}>
                <label>
                  Grading cost per card
                  <input
                    type="number"
                    min="0"
                    step="1"
                    value={costDraft}
                    onChange={(event) => setCostDraft(event.target.value)}
                    onBlur={applyCost}
                  />
                </label>
              </form>

              <label>
                Sort by
                <select value={sortKey} onChange={(event) => setSortKey(event.target.value)}>
                  {Object.entries(SORTS).map(([key, sort]) => (
                    <option key={key} value={key}>
                      {sort.label}
                    </option>
                  ))}
                </select>
              </label>

              <label>
                Min PSA 10 value
                <input type="number" min="0" value={filters.minPsa10} onChange={setFilter("minPsa10")} />
              </label>

              <label>
                Min PSA 10 multiple
                <input type="number" min="0" step="0.5" value={filters.minMultiple} onChange={setFilter("minMultiple")} />
              </label>

              <label>
                Min net upside
                <input type="number" value={filters.minNet} onChange={setFilter("minNet")} />
              </label>

              {[
                ["set", "Set", options.sets, (value) => value],
                ["language", "Language", options.languages, (value) => value],
                ["variant", "Variant", options.variants, (value) => variantLabel(value) || value],
              ].map(([key, label, choices, show]) => (
                <label key={key}>
                  {label}
                  <select value={filters[key]} onChange={setFilter(key)}>
                    <option value="">All</option>
                    {choices.map((choice) => (
                      <option key={choice} value={choice}>
                        {show(choice)}
                      </option>
                    ))}
                  </select>
                </label>
              ))}
            </div>


            {visible.length === 0 ? (
              <div className="empty-state small">No cards match these filters.</div>
            ) : (
              <OpportunityTable rows={visible} onZoom={onZoom} />
            )}

            <p className="analytics-note">
              {report.score_explanation}
              {rows.some((row) => row.credits?.includes("PokeInvest")) && (
                <>
                  {" "}Some PSA prices: <PokeInvestCredit />.
                </>
              )}
            </p>
          </div>
        </div>
      )}

    </section>
  );
}

export default GradingOpportunities;
