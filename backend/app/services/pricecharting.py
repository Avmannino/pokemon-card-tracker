"""PriceCharting card page links.

PriceCharting now refuses automated requests, so the app no longer reads
its pages. Older price snapshots from it (and the PriceCharting link a card
was given then) are still in the database; this matches them to the card's
link, the same way however the URL was written.
"""

from urllib.parse import urlsplit, urlunsplit


def page_url(url: str | None) -> str | None:
    """The card page a saved URL points to, without its search query or
    anchor. None when it isn't a PriceCharting card page."""
    if not url:
        return None

    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()

    if parts.scheme not in ("http", "https"):
        return None
    if host != "pricecharting.com" and not host.endswith(".pricecharting.com"):
        return None
    if not parts.path.startswith("/game/"):
        return None

    return urlunsplit(("https", "www.pricecharting.com", parts.path, "", ""))
