# Pokémon Card Market Tracker

A free-first personal Pokémon card collection tracker built with:

- React + Vite + JavaScript
- Python + FastAPI
- Supabase PostgreSQL
- PokeTrace Free API for raw US market pricing

## What this first version does

- Search Pokémon cards.
- Add raw or PSA 8/9/10 copies to your collection.
- Pull raw pricing automatically twice a day (once AM, once PM) from:
  - eBay raw sold-sale averages returned by PokeTrace.
  - TCGPlayer raw market data returned by PokeTrace.
- Store every price pull as a historical snapshot.
- Calculate a current market estimate from the newest value from each source.
- Manually add PSA 8–10 values from legitimate public comps without scraping.
- Calculate your known collection value from the grade you actually own.

## Important free-tier limitation

PokeTrace Free includes raw US pricing but not graded pricing. The project does
not scrape PSA because you should not build the project around prohibited
automated access. PSA values are therefore manual in this MVP.

The graded-value portion is already modeled as source snapshots, so a future
free/authorized graded API can be plugged in without changing the database or
frontend concept.

---

# 1. Install prerequisites

On Windows, install:

1. Python 3.12 or newer.
2. Node.js LTS.
3. Git is optional but recommended.

Verify in PowerShell:

```powershell
python --version
node --version
npm --version
```

---

# 2. Create the free Supabase project

Go to:

https://supabase.com/dashboard

1. Sign in or create an account.
2. Click **New project**.
3. Pick or create an organization.
4. Project name: `pokemon-card-tracker`
5. Choose a strong database password and save it somewhere secure.
6. Pick a nearby region.
7. Make sure the project is on the **Free** plan.
8. Create the project.

## Run the database schema

In your Supabase project:

1. Open **SQL Editor** in the left sidebar.
2. Click **New query**.
3. Open this local file:
   `supabase/schema.sql`
4. Copy the entire file into the SQL editor.
5. Click **Run**.
6. You should see a successful completion message.

## Get the Supabase URL and secret key

Supabase has moved to newer API key types.

1. In the project dashboard, click **Connect**.
2. Copy your **Project URL**.
3. Then go to **Settings → API Keys**.
4. Look for **Publishable and secret API keys**.
5. If your project does not have them, click **Create new API keys**.
6. Copy the key beginning with:
   `sb_secret_`
7. Never put that secret key in the React frontend or commit it to GitHub.

You will use:

```text
SUPABASE_URL=https://YOUR_PROJECT_REF.supabase.co
SUPABASE_SECRET_KEY=sb_secret_...
```

---

# 3. Create the free PokeTrace account

Go to:

https://poketrace.com/dashboard

1. Create an account.
2. Confirm your email if requested.
3. Stay on the **Free** plan.
4. In the dashboard, create a new API key.
5. Name it:
   `pokemon-card-tracker`
6. Copy the key. It should begin with:
   `pc_`
7. No paid subscription is required for the raw-price functionality used here.

You will use:

```text
POKETRACE_API_KEY=pc_...
```

The Free plan has a daily request limit and a burst rate limit. The project's
scheduled price pull deliberately waits between requests.

---

# 4. Configure the backend

Open PowerShell in the project root.

Create a Python virtual environment:

```powershell
python -m venv .venv
```

If PowerShell blocks activation, run this for the current terminal only:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

Activate the environment:

```powershell
.\.venv\Scripts\Activate.ps1
```

Install the backend packages:

```powershell
pip install -r .\backend\requirements.txt
```

Copy the environment template:

```powershell
Copy-Item .\backend\.env.example .\backend\.env
```

Open:

```text
backend/.env
```

Replace the placeholders with your real values:

```env
SUPABASE_URL=https://YOUR_PROJECT_REF.supabase.co
SUPABASE_SECRET_KEY=sb_secret_YOUR_REAL_SECRET_KEY
POKETRACE_API_KEY=pc_YOUR_REAL_POKETRACE_KEY
FRONTEND_ORIGIN=http://localhost:5173
```

Save the file.

---

# 5. Start the backend

In PowerShell:

```powershell
cd .\backend
```

Make sure the virtual environment is still active.

Run:

```powershell
uvicorn app.main:app --reload --port 8000
```

Leave this terminal open.

Test it in your browser:

```text
http://localhost:8000/health
```

Expected response:

```json
{"status":"ok"}
```

FastAPI's local interactive API docs are at:

```text
http://localhost:8000/docs
```

---

# 6. Configure and start the React frontend

Open a SECOND PowerShell window.

Go to the frontend folder:

```powershell
cd PATH\TO\pokemon-card-tracker\frontend
```

Install packages:

```powershell
npm install
```

Copy the frontend environment template:

```powershell
Copy-Item .\.env.example .\.env
```

The default file should contain:

```env
VITE_API_BASE_URL=http://localhost:8000
```

Start Vite:

```powershell
npm run dev
```

Open the URL Vite prints, normally:

```text
http://localhost:5173
```

---

# 7. Add your first card

1. Use the search box.
2. Search for something specific, such as:
   `Glaceon GX`
3. Find the correct set/card number.
4. Click **Add**.
5. Choose what you own:
   - Raw
   - PSA 8
   - PSA 9
   - PSA 10
6. Enter quantity.
7. Optionally enter what you paid.
8. Click **Add Card**.

When a card is added, the backend immediately asks PokeTrace for current raw
data and stores separate source snapshots.

---

# 8. Add PSA 8–10 values for free

This part is manual in the first version because the free PokeTrace API does
not return graded values.

A practical public source is PSA CardFacts.

Go to:

https://www.psacard.com/cardfacts

1. Search for the exact card.
2. Be extremely careful about:
   - year
   - language
   - set
   - card number
   - holo/non-holo
   - 1st Edition
   - Unlimited
   - Shadowless
3. Open the exact CardFacts page.
4. Find **Prices By Grade**.
5. For the first version, use the **Average Price** column.
6. In this app, click **PSA values** beside the card.
7. Leave the source name as:
   `PSA CardFacts — Average Price`
8. Paste the exact CardFacts page URL into **Source page URL**.
9. Enter the values for PSA 8, PSA 9 and PSA 10.
10. Click **Save PSA Values**.

If you later add a second legitimate source, use a different source name.
The app will calculate the median of the newest value from each source.

**Fill from recent sales** fills PSA 8, 9 and 10 with the median of the
card's recent eBay PSA sales (last 30 days, via The Card API) for you to
check and save. Prices you save are yours and stay as they are.

**Refresh Graded Cards keeps refreshed prices current.** A graded card
whose price was last set by a refresh (from its PriceCharting page before
PriceCharting started refusing automated requests in December 2026, or from
recent sales since) gets the grade you own updated from its recent PSA
sales. The collection then shows **recent eBay sales** instead of
**Manual**.

## Slab photos

Graded cards can show a photo of your actual slab. Raw cards keep the card
art.

1. Run `supabase/migrations/2026-10-17_slab_images.sql` in the Supabase SQL
   Editor.
2. Add your photos to `slab-photos/` as described in
   `slab-photos/README.md`, then run `python3 scripts/slab_photos.py`.
3. Set the card's cert number in Supabase: the `psa_cert_number` column of
   its `collection_items` row.

Graded cards without a photo show the card art in a drawn slab. Changing a
card's variant keeps its cert number.

---

# 9. How prices refresh

Prices are pulled from the pricing APIs **only** in these cases. Loading or
refreshing the page never calls them; it only reads what's saved in Supabase.

1. **Twice a day** by the GitHub Action (`.github/workflows/price-sync.yml`),
   which wakes the Render backend and calls `POST /api/refresh-now`.
2. When you press **Refresh Prices** (same endpoint, 15-minute cooldown).
3. When you add a card or change its variant (one PokeTrace request for that
   card).
4. When you press **Refresh Graded Cards**, which only updates your graded
   cards' PSA prices from recent sales (below). Nothing else ever triggers
   it.
5. When you press **SYNC SMALL HITS** in the Small Hits drawer (after
   confirming). It prices only your small hits (cards kept in the drawer,
   e.g. ones worth under $2); nothing else ever prices them. Small hits
   still count toward your collection value and charts. After every sync (and
   when you save PSA values), cards are re-sorted by value: under $2 each
   moves into Small Hits, $2 or more back to the main collection.

Searching is also live: each search is one PokeTrace request.

What a sync does:

- **Raw** prices come from PokeTrace, looked up 20 TCGPlayer products per
  request. A product's response includes every variant, and each card is
  matched to its exact saved PokeTrace id and variant. A different variant
  is never used in its place. A card held in several collection rows is
  looked up once.
- **Raw prices** cover up to 300 cards per sync (about 15 PokeTrace
  requests, since 20 cards fit in one).
- **Quota safety:** PokeTrace reports its remaining requests in response
  headers, and the app stores them. A sync stops when PokeTrace is down to
  20 requests, leaving room for searches and new cards.
- Graded cards' PSA prices are updated by **Refresh Graded Cards** (below),
  never by a sync.

What **Refresh Graded Cards** does: each card you own graded is looked up
on [PokemonPriceTracker](https://www.pokemonpricetracker.com) first
(`POKEMONPRICETRACKER_API_KEY`; free plan, 100 credits a day, 2 per card,
personal use). It has eBay and Fanatics Collect sales by grade from about
the last 90 days, found by the card's TCGPlayer product (Japanese cards in
its Japanese catalog). The grade you own gets its recent weighted price, or
the median of its sales; a card whose printing it can't tell apart from
another (a Holo sharing a product with its Reverse Holo) isn't priced from
it. A refresh stops asking it a few credits before the day's 100 are used.

Any grade it has no price for (no key set, credits used up, card not found)
is searched on The Card API once (`CARDAPI_KEY`, the same key the sports
section uses; free, 5,000 sale records a day). A sale counts only when its title has the
card's Pokémon and number (159/156 or #159, never 14/132 for a #132), its
language and its variant (Reverse Holo, 1st Edition), and it's PSA-graded
with a confirmed price. The grade you own gets the median of its last 10
sales from the past 30 days, when there are at least 2; otherwise it keeps
its price. Prices you typed yourself are never changed. Only the medians
are kept, never the sales (The Card API's terms).

---

# 10. How the valuation works

Only the newest snapshot from each source counts. Then, per grade:

1. **Your manual entry wins.** A PSA value you enter overrides automated data
   for that grade. Several manual entries are blended by median. A value
   updated by Refresh Graded Cards counts as your entry and replaces the
   one it came from. It's charted as a market move, not a
   correction.
2. **Raw cards** use Near Mint prices for the exact variant only:
   - TCGPlayer's Near Mint market price is the primary signal.
   - eBay's Near Mint 30-day sold median confirms it. When the two agree,
     eBay is blended in, up to 50/50. The further apart they are, the less
     eBay counts. Past a 50% difference it isn't used at all, and the value is
     flagged as low-confidence. The weighting is continuous, so a value
     never jumps just because two sources crossed a threshold.
   - Other conditions (LP, MP, ...) and other variants are never used.
3. **Graded prices** without a manual entry (a raw card's PSA 9 / PSA 10, for
   Grading Opportunities) come from recent PSA sales: PokemonPriceTracker
   first, then The Card API (see Grading Opportunities). A PSA 8 or PSA 9 is
   never priced from another grading company's 8s and 9s. Older stored TCGGO
   prices count only when they come from at least 3 sales and the card's
   product has a single variant. Otherwise the value is left blank, with the
   reason.

**Details** on a collection card shows how each value was reached: the
method, confidence, each source's value, sale count and date, and whether it
was used, blended in or excluded (and why).

**Variants:** every PokeTrace card id is one variant. Search results, the Add
form and the collection show the variant, and warn when the same card also
comes as another variant. A card whose printing has other variants shows
**Confirm variant** until you confirm or correct it. Correcting it is booked
like a trade: the wrong variant leaves at its value and the right one joins
at its own. The performance chart shows no gain or loss from the
correction, and each card's price history stays a single variant. Old
snapshots are left untouched on the old card. Prices you entered by hand for
graded grades carry over, since they describe the card you own.

---

## Portfolio performance and Grading Opportunities

The chart and the performance boxes above it (Today, Past Week, Past
Month, All Time) show market performance only: price changes of cards
while you held them. Cards added count at their market value when added,
and cards removed at their value when removed, so neither ever shows as
a gain or loss. Behind the scenes each range is split into
`total change = market movement + cards added + cards removed`, from the
ownership history (`collection_events`). **Biggest Portfolio Contributors**
(under the chart, all time) lists the cards whose price
moves added or took away the most dollars (price change x copies held).

**Grading Opportunities** ranks the raw cards you own by what a PSA 10 and
a PSA 9 would be worth over the raw card plus a grading cost ($30 by
default; set `GRADING_COST` on the backend, or change it on the page).
Labels come from grading's **expected** net: each grade's chance from PSA's
population report (a 10 counted at 80% of the gem rate, since people send
in their best copies; an 8 or lower at the raw price) times its price,
minus the raw price and grading. High Risk means an expected loss or about
break-even (under a fifth of the grading cost), or a PSA 9 that gives back
less than half of the raw price plus grading. Raw cards still missing a PSA
9 or PSA 10 price get one from PokeInvest (`POKEINVEST_API_KEY`, free key,
500 calls a month; up to 10 cards a day, Reverse Holo and 1st Edition cards
skipped), shown with "Prices by PokeInvest" as its terms ask. It
only uses stored prices for the same card and variant, and shows "Graded
pricing unavailable" otherwise. Its PSA 9 / PSA 10 prices come from
PokemonPriceTracker (as for Refresh Graded Cards), about 20 raw cards a day,
those looked up longest ago first, with only the credits a Refresh Graded
Cards of every graded card won't need. Every 3 days The Card API's recent PSA
sales (matched as for Refresh Graded Cards) fill in the cards
PokemonPriceTracker hasn't priced in the past week. A PSA 8 or PSA 9 is
never priced from PriceCharting's old Grade 8 / Grade 9 prices, which count
every grading company's cards; its PSA 10 (PSA only) still counts until a
newer price replaces it. The gem rate comes from PSA's population report via
PokeTrace (free on every plan, one request per card, each card at most once
a week). The GitHub Action `.github/workflows/grading-data.yml` runs it all
daily at 8:37 PM Eastern, just after the daily resets (PokemonPriceTracker
at 00:00 UTC, PokeTrace at 7 PM Eastern). Small Hits are left out, except
chase rarities (Illustration Rare, Special Illustration Rare, Ultra Rare,
Hyper/Secret Rare, Art Rare, Special Art Rare and the like - the list is
`CHASE_RARITIES` in `backend/app/services/grading.py`), which show with a
**Small hit** tag; any small hit of those rarities is included
automatically, now or when it's added later. A card
with too few recent sales keeps its last price, and otherwise falls back to
stored TCGGO prices. **Check any card** looks up any card the
same way, from the card search. The score formula is in
`backend/app/services/grading.py` and explained on the page. Market
opportunity only; the actual grade depends on the card's condition.

## Sports cards

The **Sports** section (below the collection) tracks sports cards with
[CardSight AI](https://cardsight.ai) (free plan: 750 calls a month). Values
are the median of each grade's most recent eBay auction sales (up to 10)
from the past year. Each raw card also gets the same grading score as the
Pokémon cards. Each card's prices are a cache that the daily refresh
replaces, because CardSight's terms don't allow keeping price history.
Sports cards still count in the known collection value, the chart and the
performance numbers. For those, only the sports collection's total is
recorded after each change (`sports_value_history`), never card prices.
Cards added, removed, regraded or given your own value count like
deposits and withdrawals. Price moves found by a refresh count as gains or
losses, and Biggest Portfolio Contributors lists them as one "Sports
cards" entry.

Setup:

1. Run `supabase/migrations/2026-11-28_sports_cards.sql` and
   `supabase/migrations/2026-11-29_sports_value_history.sql` in the Supabase SQL editor.
2. Add `CARDSIGHT_API_KEY` to `backend/.env` and to the Render service's environment.
3. The GitHub Action `.github/workflows/sports-prices.yml` reprices every
   sports card daily at 9:17 ET. That's one call per 100 cards, so about 30 to 60 calls a month.

Calls: a search is 1 call. **Show values** prices up to 100 search results in 1 call.
Opening a card to add it is 1 call, or free if you checked it in the last few hours.
Adding it after that is free. **Refresh Prices** is 1 call per 100 cards. The app
counts its own calls and stops at 735 a month. CardSight's dashboard has the
true count. For a card with no sales, use **Edit → Your value**.

Some sets aren't in CardSight's catalog (for example 2003 Upper Deck
Yankees 100th Anniversary is listed with no cards). Use **Can't find your
card? Add it by hand** in the Add Card window. A card added by hand is
never sent to CardSight.

**Recent sales fallback ([The Card API](https://www.thecardapi.com), free:
5,000 sale records a day, sales from the last 30 days).** Cards added by
hand, and CardSight cards with fewer than 3 sales for a grade you own, are
looked up by title (player, set and number). The lookup runs when the card
is added and on each daily refresh. Each grade's value comes from whichever
source has more sales behind it, and the table marks Card API counts with
"30 days". Your own value (**Edit → Your value**) always wins when set. The
Card API's free terms don't allow storing its sale records, so only the
app's own figures are kept (median, number of sales, last sale date). Setup:
run `supabase/migrations/2026-11-29_sports_sales_prices.sql` and add
`CARDAPI_KEY` to `backend/.env` and Render.

# 11. Current project structure

```text
pokemon-card-tracker/
├── .gitignore
├── README.md
├── .github/workflows/        # scheduled price syncs, Grading Opportunities, keep-alive
├── supabase/
│   ├── schema.sql
│   └── migrations/
├── scripts/slab_photos.py
├── backend/
│   ├── .env.example
│   ├── requirements.txt
│   ├── tests/
│   └── app/
│       ├── main.py            # the API
│       ├── sports_api.py      # the Sports section's API
│       ├── cache.py           # built responses, kept until something changes
│       ├── config.py
│       ├── db.py
│       ├── schemas.py
│       └── services/
│           ├── poketrace.py           # raw prices, card search, PSA populations
│           ├── pokemonpricetracker.py # PSA prices from recent sales
│           ├── graded_sales.py        # PSA prices from The Card API's sales
│           ├── cardapi.py             # The Card API client
│           ├── cardsight.py           # sports catalog and prices
│           ├── sports.py
│           ├── sports_versions.py
│           ├── price_sync.py          # syncs and refreshes
│           ├── valuation.py           # how a value is worked out
│           ├── portfolio.py           # performance and the dashboard
│           ├── grading.py             # Grading Opportunities
│           ├── pricecharting.py       # matching old PriceCharting links
│           └── state_store.py
└── frontend/
    ├── .env.example
    ├── index.html
    ├── package.json
    ├── vite.config.js
    └── src/
        ├── main.jsx
        ├── App.jsx / App.css
        ├── Dashboard.jsx, GradingOpportunities.jsx, SportsCards.jsx, ...
        ├── api.js
        └── format.js
```

---

# 12. Security notes

- Never commit `backend/.env`.
- Never put `SUPABASE_SECRET_KEY` in a Vite variable.
- Never put `POKETRACE_API_KEY` in the React frontend.
- All third-party API calls happen in FastAPI.
- The Supabase tables have Row Level Security enabled and no public policies.
- The backend's Supabase secret key is intentionally server-only.

---

# 13. What I would build next

The next version should add:

- card detail pages
- price-history charts from our own saved snapshots
- profit/loss vs purchase price
- collection sorting/filtering
- exact card-variant confirmation
- CSV import/export
- additional free/authorized pricing adapters
- sports-card support using the same collection and snapshot model
