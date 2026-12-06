"""Identify commodity sections before schedule mapping."""

import re
from typing import Literal

Commodity = Literal["power", "natural_gas", "sewer", "water"]
CommodityScope = Literal["all", "power", "natural_gas", "sewer", "water"]
COMMODITY_LABELS = {
    "power": "electric power",
    "natural_gas": "natural gas",
    "sewer": "sewer and wastewater",
    "water": "water",
}

COMMODITY_HEADING = re.compile(
    r"(?im)^[ \t]*(?:#{1,6}[ \t]+)?"
    r"(?P<commodity>electric(?:ity| power)?|natural[ \t]+gas|gas|sewer|wastewater|water)"
    r"[ \t]+(?:services?[ \t]+)?(?:rate[ \t]+schedules?|tariffs?|rates)"
    r"(?=[ \t]*(?:$|[:–—-]|effective\b|ordinance\b|resolution\b))"
)

HEADING_COMMODITIES = {
    "electric": "power",
    "electricity": "power",
    "electric power": "power",
    "natural gas": "natural_gas",
    "gas": "natural_gas",
    "sewer": "sewer",
    "wastewater": "sewer",
    "water": "water",
}


def commodity_pages(pages, commodity: Commodity):
    """Preserve indices and remove clearly out-of-scope text before extraction."""
    active = None
    selected_pages, trusted, excluded = [], set(), set()
    for index, page in enumerate(pages, 1):
        selected = []
        unclassified = False
        cursor = 0
        for heading in COMMODITY_HEADING.finditer(page):
            section = page[cursor : heading.start()]
            if active in {None, commodity} and section.strip():
                selected.append(section)
                unclassified |= active is None
            active = HEADING_COMMODITIES[
                " ".join(heading["commodity"].casefold().split())
            ]
            cursor = heading.start()
        section = page[cursor:]
        if active in {None, commodity} and section.strip():
            selected.append(section)
            unclassified |= active is None
        content = "\n".join(selected)
        selected_pages.append(content)
        if content and not unclassified:
            trusted.add(index)
        if not content and page.strip():
            excluded.add(index)
    return selected_pages, trusted, excluded
