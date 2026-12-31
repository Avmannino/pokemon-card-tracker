import os
from datetime import time
from pathlib import Path

from dotenv import load_dotenv

ENV_PATH = Path(__file__).resolve().parents[1] / ".env"
load_dotenv(ENV_PATH)


def _clock_time(name: str, default: str) -> time:
    raw = os.getenv(name, default).strip()

    try:
        return time.fromisoformat(raw)
    except ValueError as exc:
        raise RuntimeError(
            f"{name} must look like HH:MM (24-hour), got {raw!r}."
        ) from exc


class Settings:
    def __init__(self) -> None:
        self.supabase_url = os.getenv("SUPABASE_URL", "").strip()
        self.supabase_secret_key = os.getenv("SUPABASE_SECRET_KEY", "").strip()
        self.poketrace_api_key = os.getenv("POKETRACE_API_KEY", "").strip()
        # Optional: the Sports section (CardSight AI catalog and prices) only
        # works when this is set.
        self.cardsight_api_key = os.getenv("CARDSIGHT_API_KEY", "").strip()
        # Optional: recent eBay sales (The Card API) for sports cards
        # CardSight has too little data on.
        self.cardapi_key = os.getenv("CARDAPI_KEY", "").strip()
        # Optional: PSA prices for your graded Pokémon cards from
        # PokemonPriceTracker, ahead of The Card API.
        self.pokemonpricetracker_api_key = os.getenv("POKEMONPRICETRACKER_API_KEY", "").strip()
        # Optional: PSA 9 / PSA 10 prices from PokeInvest for raw cards the
        # other sources have none for (free key, 500 calls a month).
        self.pokeinvest_api_key = os.getenv("POKEINVEST_API_KEY", "").strip()
        # Default grading cost per card for Grading Opportunities (the page
        # can use its own).
        try:
            self.grading_cost = float(os.getenv("GRADING_COST", "30"))
        except ValueError:
            self.grading_cost = 30.0
        self.frontend_origin = os.getenv(
            "FRONTEND_ORIGIN",
            "http://localhost:5173",
        ).strip()

        # The only two times of day (server-local) that prices are pulled
        # from PokeTrace.
        self.refresh_am_time = _clock_time("REFRESH_AM_TIME", "08:07")
        self.refresh_timezone = os.getenv(
            "REFRESH_TIMEZONE", "America/New_York"
        ).strip()
        self.refresh_pm_time = _clock_time("REFRESH_PM_TIME", "20:07")

        missing = []
        if not self.supabase_url:
            missing.append("SUPABASE_URL")
        if not self.supabase_secret_key:
            missing.append("SUPABASE_SECRET_KEY")
        if not self.poketrace_api_key:
            missing.append("POKETRACE_API_KEY")

        if missing:
            joined = ", ".join(missing)
            raise RuntimeError(
                f"Missing required environment variables: {joined}. "
                "Copy backend/.env.example to backend/.env and fill them in."
            )


settings = Settings()
