"""What each version of a sports card is and how to tell it from the base
card, for "Which version do you have?".

Researched per set (Tiffany print runs, Desert Shield, 2004 Topps
parallels) with notes for single cards: known errors, promos, and versions
a card doesn't really have (a sale mislabeled "error") - those are left
out. Versions with no notes get a description from their name.
"""

import re
from typing import Any

from .cardsight import ERROR

BASE = None

_TOPPS_TIFFANY = (
    "{card} from the {year} Topps Tiffany factory set ({run}): a glossy front and "
    "bright white cardstock back, where the regular card has a matte front and a dull "
    "gray back. Tiffany sets were sold only through hobby dealers."
)
_DESERT_SHIELD = (
    "{card} with a gold-foil \"Operation Desert Shield\" emblem (a shield with a palm "
    "tree and flag) stamped on the front; otherwise the same card. About 6,500-7,000 "
    "of each were made, in packs Topps sent to US troops in the Gulf in 1991. Fake "
    "emblems are common: a real one is crisp with a rounded bottom point; a sharp, "
    "narrow point or fuzzy edges mean a counterfeit."
)

# (year, release in lower case) -> version -> (name, description). Version
# BASE is the regular card. {card} is "#569 Curt Schilling".
SETS: dict[tuple[str, str], dict[str | None, tuple[str | None, str]]] = {
    ("1987", "topps"): {
        BASE: (None, "The regular 1987 Topps {card}: wood-grain border, matte front, dull gray cardboard back."),
        "Tiffany": (None, _TOPPS_TIFFANY.replace("{run}", "about 30,000 made")),
    },
    ("1988", "topps"): {
        BASE: (None, "The regular 1988 Topps {card} from packs: matte front, dull gray cardboard back."),
        "Tiffany": (None, _TOPPS_TIFFANY.replace("{run}", "about 25,000 made")),
    },
    ("1989", "bowman"): {
        BASE: (
            None,
            "The regular 1989 Bowman {card}: the tall 2½ × 3¾ in. size, matte front, dull gray back.",
        ),
        "Tiffany": (
            "Tiffany (Collector's Edition)",
            "{card} from the 1989 Bowman Collector's Edition (Tiffany) factory set, only about "
            "6,000 made: the same tall size, but a glossy front and bright white back.",
        ),
    },
    ("1991", "topps"): {
        BASE: (
            None,
            "The regular 1991 Topps {card} from packs and factory sets: the Topps \"40 Years of "
            "Baseball\" logo, no gold-foil emblem, matte front, gray back.",
        ),
        "Desert Shield": (None, _DESERT_SHIELD),
        "Tiffany": (
            "Tiffany (Collector's Edition)",
            "{card} from the 1991 Topps Collector's Edition (Tiffany) factory set: a glossy "
            "front and bright white back, where the regular card is matte with a gray back. "
            "Topps cut production that year; estimates run 2,000-5,000 sets.",
        ),
    },
    ("1996", "finest"): {
        BASE: (
            None,
            "The regular 1996 Finest {card}: chrome front without the rainbow shine, and no "
            "\"Refractor\" on the back.",
        ),
        "Refractor": (
            None,
            "{card} Refractor: the front throws a rainbow shine when tilted under light, and "
            "\"Refractor\" is printed in small type on the back near the card number. Refractors "
            "fell about 1 in 12 packs for bronze cards, 1 in 48 for silver, 1 in 288 for gold.",
        ),
    },
    ("2004", "topps"): {
        BASE: (None, "The regular 2004 Topps {card}, with no serial number."),
        "Gold": (
            "Gold /2004",
            "{card} Gold parallel: serial-numbered on the card out of 2,004 (e.g. 0344/2004). "
            "About 1 in 8-11 hobby packs; cards #1-331 and #368-695 only.",
        ),
        "Black": (
            "Black /53",
            "{card} Black parallel: serial-numbered out of just 53, and only in HTA jumbo packs "
            "(about 1 in 12). Cards #1-331 and #368-695 only.",
        ),
    },
}

# Single cards, by (year, number, surname): version -> (name, description),
# and "drop": versions the card doesn't really have.
CARDS: dict[tuple[str, str, str], dict[Any, Any]] = {
    # 1988 Topps Future Stars #18 Al Leiter.
    ("1988", "18", "leiter"): {
        BASE: (
            "Corrected (Leiter pictured)",
            "Corrected version (18b): Al Leiter is pictured, with \"NY\" on his jersey and his "
            "left ear showing.",
        ),
        ERROR: (
            "Error (Steve George pictured)",
            "Error version (18a): the photo is really Yankees prospect Steve George, with no "
            "\"NY\" on the jersey and his right ear showing. Topps read the \"SG\" on George's "
            "glove as Leiter's No. 56 and fixed it partway through the print run.",
        ),
    },
    # 1988 Topps #300 Don Mattingly.
    ("1988", "300", "mattingly"): {
        "World of Baseball": (
            "World of Baseball promo",
            "One-card \"Topps World of Baseball\" promo of {card}: the front reads "
            "\"NEW YORK-A.L.\" instead of the Yankees name because it wasn't MLB-licensed "
            "(likely made for a planned UK set). It isn't in any regular 1988 Topps set.",
        ),
    },
    # 1991 Stadium Club #270 Ken Griffey Jr.: no catalogued error; one sale
    # was titled "Error".
    ("1991", "270", "griffey"): {"drop": [ERROR]},
}

# Any card, by version.
GENERIC: dict[str | None, str] = {
    BASE: "The regular {card} as issued in packs.",
    "Desert Shield": _DESERT_SHIELD,
    "Tiffany": (
        "{card} from the Tiffany factory set: a glossy front and bright white cardstock back, "
        "where the regular card has a matte front and a dull gray back."
    ),
    "O-Pee-Chee": (
        "{card} printed by O-Pee-Chee for Canada: the same photo with the O-Pee-Chee name on "
        "the card, usually with a bilingual English/French back."
    ),
    "World of Baseball": "A \"Topps World of Baseball\" promo of {card}, made outside the regular set.",
    ERROR: (
        "{card} sold as an error or variation. Nothing is catalogued for this card here, so "
        "compare yours with the sale listings before choosing it."
    ),
    "Refractor": (
        "{card} Refractor: a rainbow shine on the front when tilted, and usually \"Refractor\" "
        "printed on the back."
    ),
    "Numbered": "{card} with a serial number stamped on it (e.g. 25/99); the regular card has none.",
    "1 of 1": "A one-of-one {card}: the only copy, serial-numbered 1/1.",
    "Printing Plate": "The printing plate used to print {card}: metal, one of a kind.",
    "Members Only": "{card} from Stadium Club's Members Only issue, sold to club members by mail and marked \"Members Only\" on the front.",
    "First Day Issue": "{card} stamped \"First Day Issue\" in foil: from the first day of the print run, far fewer made.",
}


def _surname(name: str | None) -> str:
    words = [
        word for word in re.findall(r"[a-z]+", (name or "").split("/")[0].lower())
        if word not in {"jr", "sr", "ii", "iii", "mc", "rc"}
    ]
    return words[-1] if words else ""


def _set_notes(card: dict[str, Any]) -> dict[str | None, tuple[str | None, str]]:
    year = str(card.get("year") or "")[:4]
    release = (card.get("release_name") or "").strip().lower()
    if (year, release) in SETS:
        return SETS[(year, release)]
    # A card added by hand without its set: the year's only one with notes.
    if not release or release == "none":
        matches = [notes for (set_year, _), notes in SETS.items() if set_year == year]
        if len(matches) == 1:
            return matches[0]
    return {}


def _card_notes(card: dict[str, Any]) -> dict[Any, Any]:
    year = str(card.get("year") or "")[:4]
    number = (card.get("number") or "").strip().lstrip("#").lower()
    return CARDS.get((year, number, _surname(card.get("name"))), {})


def real_versions(card: dict[str, Any], labels: list[str]) -> list[str]:
    """`labels` without versions this card doesn't really have."""
    dropped = set(_card_notes(card).get("drop") or [])
    return [label for label in labels if label not in dropped]


def describe(card: dict[str, Any], version: str | None) -> dict[str, str]:
    """The version's name and how to tell it apart, for this card."""
    number = (card.get("number") or "").strip().lstrip("#")
    name = (card.get("name") or "").strip()
    ref = f"#{number} {name}" if number else name

    name_and_text = _card_notes(card).get(version) or _set_notes(card).get(version)
    label, text = name_and_text or (None, None)
    if not text:
        text = GENERIC.get(version) or (
            "{card} %s parallel, named \"%s\" in its sale titles: a different color or finish "
            "from the regular card, often serial-numbered." % (version, version)
        )
    return {
        "label": label or (version or "Base card"),
        "description": text.replace("{card}", ref).replace("{year}", str(card.get("year") or "")[:4]),
    }
