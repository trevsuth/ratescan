"""Document mapping and evidence checks for tariff extraction."""

import json
import re
from calendar import month_name

from api.extraction import (
    ADD_ON_CHARGE_TYPES,
    Charge,
    ChargeApplicability,
    Citation,
    RatePeriod,
    Schedule,
    TimeWindow,
)

HEADING = re.compile(
    r"^[ \t]*(Standard Rate Rider|Standard Rate|Rate Schedule|Rider|Adjustment Clause)[ \t]{2,}([^\n]+)",
    re.IGNORECASE | re.MULTILINE,
)
NAMED_SECTION = re.compile(
    r"(?im)^[ \t]*(Terms and Conditions|Standard Rate)[ \t]*\n[ \t]*([^\n]+)"
)
CONTENTS = re.compile(
    r"(?im)^\s*(?:table of contents|index of schedules|general index)[ \t]*$"
)
PHASE_PRICE = re.compile(
    r"\$\s*([\d,]+\.\d+)\s+(single|three|[13])\s*[-–]?\s*phase\b[^\n]*",
    re.IGNORECASE,
)
MAIN_CHARGE = re.compile(r"\bbasic service charge per day\b", re.IGNORECASE)
PHASE_TERM = r"\b(single|three|[13])\s*[-–‑]?\s*phase\b"
SERVICE_PHASE_MENTION = re.compile(PHASE_TERM, re.IGNORECASE)
SERVICE_PHASE_ALTERNATIVES = re.compile(
    r"\b(?:single|three|[13])\s*(?:and|or|/)\s*(?:single|three|[13])"
    r"\s*[-–‑]?\s*phase\b",
    re.IGNORECASE,
)
SERVICE_PHASE_STATEMENT = re.compile(
    r"(?:^[ \t]*|[.!?]\s+)(?P<quote>"
    r"(?:available\s+(?:in|at|as)\s+|"
    r"(?:(?:residential|commercial|electric|electrical)\s+)?"
    r"service\s+(?:shall|will)\s+be\s+(?:supplied|provided)\s+"
    r"(?:in|at|as)\s+(?:a nominal voltage of\s+[\d/.,\s]+(?:volts?|v)\s*,\s*)?)"
    + PHASE_TERM
    + ")",
    re.IGNORECASE | re.MULTILINE,
)
CHAR_BUDGET = 12500
NUMBERED_HEADING = re.compile(
    r"(?m)^[ \t]*(?:#{1,6}[ \t]+)?(\d{2,5}),[ \t]+"
    r"([A-Z][A-Z &/()-]*?)(,[ \t]*(?i:continued))?[ \t]*$"
)
SHARED_ELECTRIC_DIVIDEND = re.compile(
    r"(?i)(?:#{1,6}[ \t]+)?\bCity Dividend for Utility Ownership\s+"
    r"All electric services\b"
)
MONTH_NUMBERS = {
    name.casefold(): index for index, name in enumerate(month_name) if name
}
SEASON_MONTH_HEADING = re.compile(
    r"(?im)^[ \t]*(?:#{1,6}[ \t]+)?(?:(energy|demand)[ \t]+charge[ \t]+)?"
    r"(spring|summer|fall|autumn|winter)"
    r"(?:[ \t]+rate)?[ \t]*\(([a-z]+)[ \t]*[-–—][ \t]*([a-z]+)\)[ \t]*$"
)
SEASON_TIER_ROW = re.compile(
    r"\b(?:(first|next)\s+([\d,]+)\s+(kwh|kw)|all\s+addi(?:ti|Ɵ)onal\s+(kwh|demand))"
    r"[\s|]+(\$?\s*[\d,]+(?:\.\d+)?)(?:\s+per\s+(kwh|kw))?",
    re.IGNORECASE,
)
NON_TIER_HEADING = re.compile(
    r"(?im)^[ \t]*#{1,6}[ \t]+(?![ \t]*(?:first\b|next\b|all[ \t]+addi))"
)
PERCENT_AMOUNT = re.compile(r"(-?\d[\d,]*(?:\.\d+)?)\s*(?:%|percent\b)", re.IGNORECASE)
ENERGY_SEASON_COLUMNS = re.compile(
    r"(?im)^[ \t]*(?:#{1,6}[ \t]+)?Energy[ \t]+Charge[ \t]+"
    r"(summer|winter|spring|fall|autumn)[ \t]+(summer|winter|spring|fall|autumn)[ \t]*$"
    r"\s+First\s+(\d[\d,]*)\s+hours\s+of\s+demand\s+"
    r"\$\s*(\d+\.\d+)\s+\$\s*(\d+\.\d+)\s+"
    r"All\s+additional\s+energy\s+\$\s*(\d+\.\d+)\s+\$\s*(\d+\.\d+)"
    r"(?![\d.])(?!(?:[ \t]*\$))"
)


def month_range(first, last):
    first = MONTH_NUMBERS.get(first.casefold())
    last = MONTH_NUMBERS.get(last.casefold())
    if first and last:
        return [(first - 1 + step) % 12 + 1 for step in range((last - first) % 12 + 1)]
    return []


def printed_season_months(pages, start, end):
    seasons = {}
    for page in pages[start : end + 1]:
        for _, season, first, last in SEASON_MONTH_HEADING.findall(page):
            if months := month_range(first, last):
                seasons.setdefault(season.casefold(), set()).add(frozenset(months))
    return {
        season: ranges.pop() for season, ranges in seasons.items() if len(ranges) == 1
    }


def printed_season_columns(pages, start, end):
    """Read a two-column demand-hours energy table with explicit season labels."""
    month_headings = {}
    for index in range(start, end + 1):
        for heading in SEASON_MONTH_HEADING.finditer(pages[index]):
            _, season, first, last = heading.groups()
            if months := month_range(first, last):
                month_headings.setdefault(season.casefold(), []).append(
                    (months, index + 1, heading[0].strip())
                )
    for index in range(start, end + 1):
        for match in ENERGY_SEASON_COLUMNS.finditer(pages[index]):
            left, right, boundary, first_left, first_right, more_left, more_right = (
                match.groups()
            )
            seasons = (left.casefold(), right.casefold())
            if seasons[0] == seasons[1] or any(
                len({tuple(entry[0]) for entry in month_headings.get(season, [])}) != 1
                for season in seasons
            ):
                continue
            for season, first, more in zip(
                seasons, (first_left, first_right), (more_left, more_right)
            ):
                months, page, quote = month_headings[season][0]
                yield (
                    season.title(),
                    months,
                    index + 1,
                    page,
                    quote,
                    int(boundary.replace(",", "")),
                    float(first),
                    float(more),
                    match[0].strip(),
                )


def seasonal_column_context(pages, start, end):
    rows = [
        f"PDF page {table_page}, {season}, billing months {months}: "
        f"energy per kWh is {first} for the first {boundary} hours of demand; "
        f"all additional energy is {more} per kWh. Tier basis: hours of demand."
        for season, months, table_page, _, _, boundary, first, more, _ in printed_season_columns(
            pages, start, end
        )
    ]
    if len(rows) != 2:
        return ""
    return (
        "RateScan has already captured the two energy charges listed below from the PDF. "
        "Omit these two energy charges from your response. Extract all other base rates, "
        "including customer charges and separate summer and winter demand charges when present.\n"
        + "\n".join(rows)
        + "\n\n"
    )


def printed_season_tiers(pages, start, end):
    """Yield complete kWh or kW tier tables beneath explicit month headings."""
    for page_index in range(start, end + 1):
        page = pages[page_index]
        for heading in SEASON_MONTH_HEADING.finditer(page):
            kind, season, first, last = heading.groups()
            months = month_range(first, last)
            if not months:
                continue
            tail = page[heading.end() :]
            end_heading = NON_TIER_HEADING.search(tail)
            if end_heading:
                tail = tail[: end_heading.start()]
            # A second season can be a plain-text heading.
            if next_season := SEASON_MONTH_HEADING.search(tail):
                tail = tail[: next_season.start()]
            rows = list(SEASON_TIER_ROW.finditer(tail))
            if not rows or (rows[0][1] or "").casefold() != "first":
                continue
            basis = rows[0][3].casefold()
            charge_kind = "energy" if basis == "kwh" else "demand"
            if kind and kind.casefold() != charge_kind:
                continue
            upper = 0
            tiers = []
            for index, row in enumerate(rows):
                (
                    ordinal,
                    quantity,
                    quantity_unit,
                    additional_unit,
                    printed_rate,
                    rate_unit,
                ) = row.groups()
                if index and ordinal and ordinal.casefold() == "first":
                    break
                row_basis = quantity_unit or (
                    "kw" if additional_unit.casefold() == "demand" else additional_unit
                )
                if (
                    row_basis.casefold() != basis
                    or (rate_unit and rate_unit.casefold() != basis)
                    or (not rate_unit and not printed_rate.startswith("$"))
                ):
                    break
                value = float(printed_rate.replace("$", "").replace(",", "").strip())
                if not quantity:
                    tiers.append((basis, None, value))
                    yield (
                        charge_kind,
                        tuple(tiers),
                        season.title(),
                        months,
                        page_index + 1,
                        heading[0].strip(),
                    )
                    break
                upper += int(quantity.replace(",", ""))
                tiers.append((basis, upper, value))
    for (
        season,
        months,
        _,
        page,
        quote,
        boundary,
        first,
        more,
        _,
    ) in printed_season_columns(pages, start, end):
        tiers = (("hours of demand", boundary, first), ("hours of demand", None, more))
        yield "energy", tiers, season, months, page, quote


def preserve_season_columns(schedule, pages, start, end):
    columns = list(printed_season_columns(pages, start, end))
    if len(columns) != 2:
        return
    table_rates = {
        rate for _, _, _, _, _, _, first, more, _ in columns for rate in (first, more)
    }
    retained = []
    indices = {}
    for index, charge in enumerate(schedule.charges):
        if (
            charge.type.casefold() == "energy"
            and charge.tiers
            and any(
                isinstance(tier, dict) and tier.get("basis") == "hours of demand"
                for tier in charge.tiers
            )
            and all(
                isinstance(tier, dict)
                and isinstance(tier.get("value"), (int, float))
                and tier["value"] in table_rates
                for tier in charge.tiers
            )
        ):
            continue
        indices[index] = len(retained)
        retained.append(charge)
    citations = []
    for cite in schedule.citations:
        match = CHARGE_FIELD.fullmatch(cite.field)
        if match:
            index = int(match[1])
            if index not in indices:
                continue
            cite = cite.model_copy(
                update={"field": f"charges[{indices[index]}]{match[2]}"}
            )
        citations.append(cite)
    for _, _, table_page, _, _, boundary, first, more, table in columns:
        index = len(retained)
        retained.append(
            Charge(
                type="energy",
                unit="per kWh",
                structure="tiered",
                tiers=[
                    {
                        "basis": "hours of demand",
                        "limit": "bounded",
                        "upper_bound": boundary,
                        "value": first,
                    },
                    {"basis": "hours of demand", "limit": "open_ended", "value": more},
                ],
            )
        )
        citations.append(
            Citation(field=f"charges[{index}].tiers", page=table_page, snippet=table)
        )
    schedule.charges = retained
    schedule.citations = citations
    for index, (season, months, _, page, quote, *_) in enumerate(
        columns, len(retained) - len(columns)
    ):
        attach_season_period(schedule, index, season, months, page, quote)


def bind_season_tiers(schedule, pages, start, end):
    tables = {}
    for kind, tiers, season, months, page, quote in printed_season_tiers(
        pages, start, end
    ):
        tables.setdefault((kind, tiers), []).append((season, months, page, quote))
    for index, charge in enumerate(schedule.charges):
        if not charge.tiers or not all(
            isinstance(tier, dict)
            and isinstance(tier.get("basis"), str)
            and isinstance(tier.get("value"), (int, float))
            and isinstance(tier.get("upper_bound"), (int, float, type(None)))
            and tier.get("limit") in ("bounded", "open_ended")
            for tier in charge.tiers
        ):
            continue
        signature = tuple(
            (tier["basis"].casefold(), tier.get("upper_bound"), tier["value"])
            for tier in charge.tiers
        )
        matches = tables.get((charge.type.casefold(), signature), [])
        if len(matches) != 1:
            continue
        season, months, page, quote = matches[0]
        # Keep explicit clock, weekday, holiday, and date restrictions intact.
        linked = {normalized(name) for name in charge.applicability.periods}
        if any(
            not window.covers_whole_months()
            for period in schedule.periods
            if normalized(period.name) in linked
            for window in period.windows
        ):
            continue
        attach_season_period(schedule, index, season, months, page, quote)


def attach_season_period(schedule, index, season, months, page, quote):
    period = next(
        (
            period
            for period in schedule.periods
            if len(period.windows) == 1
            and period.windows[0].covers_whole_months()
            and set(period.windows[0].months) == set(months)
        ),
        None,
    )
    evidence = Citation(field="periods", page=page, snippet=quote)
    if period is None:
        names = {normalized(period.name) for period in schedule.periods}
        name = (
            season
            if normalized(season) not in names
            else f"{season} (billing months {', '.join(map(str, months))})"
        )
        if normalized(name) in names:
            return
        period = RatePeriod(
            name=name,
            windows=[TimeWindow(season=season, months=months, source=evidence)],
        )
        schedule.periods.append(period)
    else:
        period.windows[0].source = evidence
    charge = schedule.charges[index]
    charge.applicability.timing = "periods"
    charge.applicability.periods = [period.name]
    cite = evidence.model_copy(
        update={"field": f"charges[{index}].applicability.periods"}
    )
    if cite not in schedule.citations:
        schedule.citations.append(cite)


def numbered_schedule_excerpts(page):
    """Split an unambiguous page of numbered schedule headings."""
    headings = list(NUMBERED_HEADING.finditer(page))
    if not headings or headings[0][3] or headings[0].start() > 500:
        return {}
    starts = {}
    previous = None
    for heading in headings:
        code = heading[1]
        if heading[3]:
            if code != previous:
                return {}
            continue
        if code in starts:
            return {}
        starts[code] = heading.start()
        previous = code
    if len(starts) < 2:
        return {}

    preamble = page[: headings[0].start()].strip()
    dividend = SHARED_ELECTRIC_DIVIDEND.search(page, headings[-1].end())
    end = dividend.start() if dividend else len(page)
    shared = page[end:].strip()
    excerpts = {}
    for code, start, stop in zip(
        starts, starts.values(), [*list(starts.values())[1:], end]
    ):
        excerpts[code] = "\n\n".join(
            filter(None, (preamble, page[start:stop].strip(), shared))
        )
    return excerpts


def document_map(pages, *, excluded_pages=()):
    """Account for every page and group consecutive repeated schedule headings."""
    starts = index_evidence(pages)
    ranges = []
    for number, page in enumerate(pages, 1):
        if number in excluded_pages:
            ranges.append(
                {
                    "kind": "non_schedule",
                    "code": None,
                    "page_start": number,
                    "page_end": number,
                    "boundary_note": "Outside selected commodity.",
                }
            )
            continue
        numbered = numbered_schedule_excerpts(page)
        next_heading = (
            NUMBERED_HEADING.search(pages[number])
            if numbered and number < len(pages)
            else None
        )
        if (
            numbered
            and not starts.get(number)
            and not CONTENTS.search(page)
            and not (next_heading and next_heading[1] in numbered)
        ):
            ranges.extend(
                {
                    "kind": "schedule",
                    "code": code,
                    "page_start": number,
                    "page_end": number,
                    "split_by_schedule": True,
                }
                for code in numbered
            )
            continue
        headings = list(
            dict.fromkeys(
                re.sub(r"\s*-\s*", "-", match[2].strip())
                for match in HEADING.finditer(page)
                if match[2].strip()
            )
        )
        headings.extend(
            code for code in SIMPLE_HEADING.findall(page) if code not in headings
        )
        indexed = starts.get(number, set())
        conflict = bool(
            headings
            and indexed
            and not {code_key(code) for code in indexed}.intersection(
                code_key(code) for code in headings
            )
        )
        if not headings and len(indexed) == 1:
            headings.extend(indexed)
        if CONTENTS.search(page):
            kind, headings = "non_schedule", []
        elif headings:
            kind = "schedule"
        else:
            kind = "unresolved"
        title = NAMED_SECTION.search(page) if kind == "unresolved" else None
        if title and title[1].casefold() == "standard rate":
            kind, headings = "schedule", [title[2].strip()]
        code = headings[0] if len(headings) == 1 else None
        if title and kind == "unresolved":
            code = title[2].strip()
        if conflict:
            headings = list(dict.fromkeys([*headings, *sorted(indexed)]))
        if len(headings) > 1:
            kind, code = "unresolved", None
        last = ranges[-1] if ranges else None
        if (
            last
            and last["kind"] == kind
            and last["code"] == code
            and len(headings) < 2
            and not last.get("headings")
            and not last.get("split_by_schedule")
        ):
            last["page_end"] = number
        else:
            ranges.append(
                {
                    "kind": kind,
                    "code": code,
                    "page_start": number,
                    "page_end": number,
                    **({"headings": headings} if len(headings) > 1 else {}),
                    **(
                        {"boundary_note": "Index and page heading disagree."}
                        if conflict
                        else {}
                    ),
                    **({"index_start": True} if indexed and kind == "schedule" else {}),
                }
            )
    bridged = []
    for index, section in enumerate(ranges):
        previous = bridged[-1] if bridged else None
        following = ranges[index + 1] if index + 1 < len(ranges) else None
        if (
            section["kind"] == "unresolved"
            and section["code"] is None
            and not section.get("headings")
            and previous
            and following
            and previous["kind"] == following["kind"] == "schedule"
            and previous["code"] == following["code"]
            and not previous.get("split_by_schedule")
            and not following.get("split_by_schedule")
        ):
            previous["page_end"] = section["page_end"]
        elif (
            previous
            and previous["kind"] == section["kind"] == "schedule"
            and previous["code"] == section["code"]
            and not previous.get("split_by_schedule")
            and not section.get("split_by_schedule")
        ):
            previous["page_end"] = section["page_end"]
        else:
            bridged.append(section)
    return bridged


def extraction_ranges(pages, mapping):
    for section in mapping:
        if section["kind"] == "non_schedule":
            continue
        start = section["page_start"] - 1
        size = 0
        for index in range(start, section["page_end"]):
            size_after = size + len(pages[index])
            if size and size_after > CHAR_BUDGET:
                yield start, index - 1
                start, size_after = index, len(pages[index])
            size = size_after
        yield start, section["page_end"] - 1


def normalized(text):
    return " ".join(text.replace("\u00ad", "").split()).casefold()


def phase_prices(pages, start, end):
    for index in range(start, end + 1):
        page = pages[index]
        heading = MAIN_CHARGE.search(page)
        if not heading:
            continue
        for match in PHASE_PRICE.finditer(page[heading.end() :].split("\n\n", 1)[0]):
            phase = 1 if match[2].lower() in {"single", "1"} else 3
            yield index + 1, phase, float(match[1].replace(",", "")), match[0]


def stated_service_phase(pages, start, end):
    """Find a cited service statement only when the range supports one phase."""
    mentions, support = set(), None
    for index in range(start, end + 1):
        page = pages[index]
        if SERVICE_PHASE_ALTERNATIVES.search(page):
            return None
        mentions.update(
            1 if name.casefold() in {"single", "1"} else 3
            for name in SERVICE_PHASE_MENTION.findall(page)
        )
        if support is None and (match := SERVICE_PHASE_STATEMENT.search(page)):
            support = (
                1 if match[2].casefold() in {"single", "1"} else 3,
                index + 1,
                match["quote"],
            )
    return support if support and mentions == {support[0]} else None


def preserve_phase_charges(schedule, pages, start, end):
    prices = list(phase_prices(pages, start, end))
    if not prices:
        return
    for page, phase, amount, quote in prices:
        for index, charge in enumerate(schedule.charges):
            if (
                charge.type == "customer"
                and charge.value == amount
                and (charge.applicability.phase in {None, phase})
            ):
                charge.applicability.phase = phase
                break
        else:
            index = len(schedule.charges)
            schedule.charges.append(
                Charge(
                    type="customer",
                    value=amount,
                    unit="$/day",
                    applicability=ChargeApplicability(phase=phase),
                )
            )
        for field in ("value", "applicability.phase"):
            schedule.citations.append(
                Citation(
                    field=f"charges[{index}].{field}",
                    page=page,
                    snippet=quote,
                )
            )
    if {price[1] for price in prices} == {1, 3}:
        schedule.service_phase = None


def add_on_evidence_issues(charge, index, citations, pages, start, end, base_tiers):
    prefix = f"charges[{index}]"
    unit = normalized(charge.unit or "")
    evidence = [
        (cite.field, normalized(cite.snippet))
        for cite in citations
        if cite.field.startswith(prefix + ".")
        and start + 1 <= cite.page <= end + 1
        and normalized(cite.snippet)
        and normalized(cite.snippet) in normalized(pages[cite.page - 1])
    ]
    issues = []
    if charge.value is not None and ("%" in unit or re.search(r"\bpercent", unit)):
        if not any(
            charge.value == float(raw.replace(",", ""))
            for field, quote in evidence
            if field == f"{prefix}.value"
            for raw in PERCENT_AMOUNT.findall(quote)
        ):
            issues.append(
                f"{prefix}.value: no source quote supports the stated percentage."
            )

    printed_basis = {
        "city_dividend": "total bill",
        "primary_metering_discount": "energy billed",
    }.get(charge.type.casefold())
    if printed_basis and (
        printed_basis not in unit
        or not any(printed_basis in quote for _, quote in evidence)
    ):
        issues.append(f"{prefix}.unit: cite the add-on's billing basis.")

    if charge.tiers and json.dumps(charge.tiers, sort_keys=True) in base_tiers:
        name = charge.type.casefold().replace("_", " ")
        if not any(
            field.startswith(f"{prefix}.tiers")
            and name in quote
            and re.search(r"\b(first|next|additional|tier)\b", quote)
            for field, quote in evidence
        ):
            issues.append(
                f"{prefix}.tiers: repeats base-rate tiers without source support for add-on tiers."
            )
    return issues


def validate_schedule(data, pages, start, end, *, reconcile_rows=True):
    schedule = Schedule.model_validate(data)
    issues = source_row_issues(schedule, pages, start, end) if reconcile_rows else []
    windows = [window for period in schedule.periods for window in period.windows]
    citations = schedule.citations + [
        window.source for window in windows if window.source
    ]
    for cite in citations:
        if not start + 1 <= cite.page <= end + 1:
            issues.append(
                f"{cite.field}: source page falls outside this extraction range."
            )
        elif not normalized(cite.snippet) or normalized(cite.snippet) not in normalized(
            pages[cite.page - 1]
        ):
            issues.append(f"{cite.field}: quote not found on PDF page {cite.page}.")
    periods = {period.name.casefold(): period for period in schedule.periods}
    seasonal_months = printed_season_months(pages, start, end)
    seen = {}
    base_tiers = {
        json.dumps(charge.tiers, sort_keys=True)
        for charge in schedule.charges
        if charge.type.casefold() not in ADD_ON_CHARGE_TYPES and charge.tiers
    }
    for index, charge in enumerate(schedule.charges):
        path = f"charges[{index}].value"
        kind, value, unit, phase, names_key, tiers = charge_key(charge)
        slot = (
            kind,
            unit,
            phase or schedule.service_phase,
            names_key,
            normalized(charge.notes or ""),
        )
        price = (value, tiers)
        if slot in seen:
            if seen[slot] == price:
                issues.append(f"{path}: duplicate charge with the same applicability.")
            else:
                issues.append(
                    f"{path}: conflicting charges share type, unit, and applicability."
                )
        else:
            seen[slot] = price
        if any(
            isinstance(tier, dict) and tier.get("limit") == "open_ended"
            for tier in (charge.tiers or [])[:-1]
        ):
            issues.append(f"charges[{index}].tiers: an open-ended tier must be last.")
        amount_cites = [cite for cite in schedule.citations if cite.field == path]
        if kind in ADD_ON_CHARGE_TYPES:
            issues.extend(
                add_on_evidence_issues(
                    charge, index, schedule.citations, pages, start, end, base_tiers
                )
            )
        if charge.value is not None:
            if not amount_cites:
                issues.append(f"{path}: missing amount citation.")
            elif not any(
                charge.value
                in (
                    float(raw.replace(",", ""))
                    for raw in re.findall(r"-?\d[\d,]*(?:\.\d+)?", cite.snippet)
                )
                for cite in amount_cites
            ):
                issues.append(
                    f"{path}: the cited text does not contain the extracted amount."
                )
        names = charge.applicability.periods
        if not names and (
            charge.structure in {"tou", "seasonal"}
            or (seasonal_months and charge.type.casefold() == "energy" and charge.tiers)
        ):
            issues.append(f"{path}: no TOU or seasonal period assigned.")
        for name in names:
            period = periods.get(name.casefold())
            if period is None or not period.windows:
                issues.append(f"{path}: incomplete applicability for {name}.")
            if period:
                season = re.match(r"\w+", period.name.casefold())
                expected_months = seasonal_months.get(season[0]) if season else None
                if (
                    expected_months
                    and {month for window in period.windows for month in window.months}
                    != expected_months
                ):
                    issues.append(
                        f"{path}: {name} must list the months printed in the tariff."
                    )
    for period in schedule.periods:
        for window in period.windows:
            if window.source is None:
                issues.append(f"{period.name}: missing period citation.")
            if not window.is_month_only() and (
                window.start is None or window.end is None
            ):
                issues.append(f"{period.name}: missing start or end time.")
    return {"status": "issues" if issues else "passed", "issues": issues}


def preserve_base_peak_periods(schedule, pages, start, end):
    """Read the Base/Peak table when its weekday and weekend rows are explicit."""
    season_rows = re.compile(
        r"(?im)^\s*(Summer Months of April through October|"
        r"All Other Months of November continuously through March)\s*\n"
        r"\s*Base\s+Peak\s*\n\s*Weekdays\s+All Hours[ \t]+([^\n]+)"
        r"\n\s*\n?\s*Weekends\s+All Hours"
    )
    times = r"(\d{1,2})(?::(\d{2}))?\s*(AM|PM)"
    clock_range = re.compile(times + r"\s*[-–]\s*" + times, re.IGNORECASE)

    def clock(hour, minute, meridiem):
        return f"{int(hour) % 12 + (12 if meridiem.upper() == 'PM' else 0):02d}:{int(minute or 0):02d}"

    for index in range(start, end + 1):
        text = pages[index]
        rows = list(season_rows.finditer(text))
        if len(rows) != 2 or "Eastern Standard Time year-round" not in text:
            continue
        holiday = re.search(
            r"If a legal holiday falls on a weekday, it will be considered a weekday\.",
            text,
        )
        base, peak = [], []
        for row in rows:
            summer = row[1].startswith("Summer")
            weekday = ["Mon", "Tue", "Wed", "Thu", "Fri"]
            context = {
                "season": "Summer" if summer else "All Other Months",
                "months": list(range(4, 11)) if summer else [11, 12, 1, 2, 3],
                "timezone": "Eastern Standard Time year-round",
                "holiday_rule": holiday[0] if holiday else None,
                "source": Citation(
                    field="periods", page=index + 1, snippet=row[0].strip()
                ),
            }
            base.append(
                TimeWindow(
                    start="00:00", end="24:00", days=weekday + ["Sat", "Sun"], **context
                )
            )
            for window in clock_range.finditer(row[2]):
                peak.append(
                    TimeWindow(
                        start=clock(*window.groups()[:3]),
                        end=clock(*window.groups()[3:]),
                        days=weekday,
                        **context,
                    )
                )
        if len(peak) != 3:
            continue
        schedule.periods = [
            period
            for period in schedule.periods
            if period.name.casefold() not in {"base", "peak"}
        ] + [
            RatePeriod(name="Base", windows=base),
            RatePeriod(name="Peak", windows=peak),
        ]
        for name in ("Base", "Peak"):
            pattern = re.compile(rf"(?im)^\s*{name} Hours\s*:\s*\$\s*([\d,]+\.\d+)\b")
            for source_index in range(start, end + 1):
                match = pattern.search(pages[source_index])
                if not match:
                    continue
                amount = float(match[1].replace(",", ""))
                for charge_index, charge in enumerate(schedule.charges):
                    if charge.type == "demand" and charge.value == amount:
                        charge.applicability.periods = [name]
                        break
                else:
                    charge_index = len(schedule.charges)
                    schedule.charges.append(
                        Charge(
                            type="demand",
                            value=amount,
                            unit="$/kW",
                            structure="tou",
                            applicability=ChargeApplicability(periods=[name]),
                        )
                    )
                schedule.citations.append(
                    Citation(
                        field=f"charges[{charge_index}].value",
                        page=source_index + 1,
                        snippet=match[0].strip(),
                    )
                )
        return


INDEX_ROW = re.compile(
    r"(?m)^\s*([A-Z][A-Za-z0-9-]*)[ \t]+[^\n]+?[ \t]{2,}(\d+(?:\.\d+)?)\s*$"
)
SHEET = re.compile(
    r"(?im)^\s*(?!cancel(?:ing|ling)\b)[^\n]*?\b(?:Original|Revised|Revision)\b[^\n]*?\bSheet\s+(?:No\.?\s*)?(\d+)\s*(\.\s*\d+)?\s*$"
)
SIMPLE_HEADING = re.compile(r"(?m)^\s*Rate Schedule[ \t]+([A-Z][A-Z0-9-]*)\s*$")
CHARGE_FIELD = re.compile(r"charges\[(\d+)\](.*)")


def index_evidence(pages):
    """Match TOC references to printed sheets only when the sheet start is unique."""
    sheets = {}
    for number, page in enumerate(pages, 1):
        match = SHEET.search(page)
        if match:
            label = match[1] + re.sub(r"\s+", "", match[2] or "")
            sheets.setdefault(label, []).append(number)

    starts = {}
    for page in pages:
        if not CONTENTS.search(page):
            continue
        for code, label in INDEX_ROW.findall(page):
            matches = sheets.get(label, [])
            if len(matches) == 1:
                starts.setdefault(matches[0], set()).add(code)
    return starts


def code_key(value):
    return re.sub(r"\s+", "", value or "").casefold()


def charge_key(charge):
    return (
        charge.type.casefold(),
        charge.value,
        normalized(charge.unit or ""),
        charge.applicability.phase,
        tuple(sorted(code_key(name) for name in charge.applicability.periods)),
        json.dumps(charge.tiers, sort_keys=True),
    )


def append_fragment(schedule, fragment):
    indices = {}
    for index, charge in enumerate(fragment.charges):
        existing = next(
            (
                i
                for i, item in enumerate(schedule.charges)
                if charge_key(item) == charge_key(charge)
            ),
            None,
        )
        if existing is None:
            existing = len(schedule.charges)
            schedule.charges.append(charge)
        indices[index] = existing
    for period in fragment.periods:
        existing = next(
            (
                item
                for item in schedule.periods
                if code_key(item.name) == code_key(period.name)
            ),
            None,
        )
        if existing is None:
            schedule.periods.append(period)
        else:
            for window in period.windows:
                if window not in existing.windows:
                    existing.windows.append(window)
    for cite in fragment.citations:
        match = CHARGE_FIELD.fullmatch(cite.field)
        if match:
            if int(match[1]) not in indices:
                continue
            cite = cite.model_copy(
                update={"field": f"charges[{indices[int(match[1])]}]{match[2]}"}
            )
        if cite not in schedule.citations:
            schedule.citations.append(cite)
    for field in ("schedule_code", "effective_date", "customer_class", "service_phase"):
        if getattr(schedule, field) is None:
            setattr(schedule, field, getattr(fragment, field))
    for field in ("summary", "exclusions"):
        if not getattr(schedule.eligibility, field):
            setattr(schedule.eligibility, field, getattr(fragment.eligibility, field))
    for field in type(schedule.eligibility.rules).model_fields:
        if getattr(schedule.eligibility.rules, field) is None:
            setattr(
                schedule.eligibility.rules,
                field,
                getattr(fragment.eligibility.rules, field),
            )


def assemble_schedules(fragments, section, pages):
    expected = code_key(section["code"]) if section["kind"] == "schedule" else ""
    assembled = {}
    fragments = [Schedule.model_validate(data) for data in fragments]
    codes_by_name = {}
    for fragment in fragments:
        if fragment.schedule_code:
            codes_by_name.setdefault(code_key(fragment.schedule_name), set()).add(
                code_key(fragment.schedule_code)
            )
    for fragment in fragments:
        key = code_key(fragment.schedule_code)
        name = code_key(fragment.schedule_name)
        if expected and (not key or key == expected):
            key = expected
        elif not key and len(codes_by_name.get(name, ())) == 1:
            key = next(iter(codes_by_name[name]))
        key = key or name
        if key not in assembled:
            assembled[key] = fragment
        else:
            append_fragment(assembled[key], fragment)
    start, end = section["page_start"] - 1, section["page_end"] - 1
    if expected in assembled:
        primary = assembled[expected]
        if section.get("split_by_schedule") and not primary.schedule_code:
            primary.schedule_code = section["code"]
            primary.citations.append(
                Citation(field="schedule_code", page=start + 1, snippet=section["code"])
            )
        preserve_phase_charges(primary, pages, start, end)
        if primary.service_phase is None and (
            evidence := stated_service_phase(pages, start, end)
        ):
            phase, page, quote = evidence
            if all(
                charge.applicability.phase in {None, phase}
                for charge in primary.charges
            ):
                primary.service_phase = phase
                primary.citations.append(
                    Citation(field="service_phase", page=page, snippet=quote)
                )
        preserve_base_peak_periods(primary, pages, start, end)
        preserve_season_columns(primary, pages, start, end)
        bind_season_tiers(primary, pages, start, end)
    return [item.model_dump() for item in assembled.values()]


def source_row_issues(schedule, pages, start, end):
    """Compare independently recognized source rows with the assembled schedule."""
    expected = Schedule(
        schedule_name="source rows",
        eligibility={"summary": ""},
        charges=[],
        citations=[],
    )
    preserve_phase_charges(expected, pages, start, end)
    preserve_base_peak_periods(expected, pages, start, end)
    issues = []
    if (
        schedule.service_phase is not None
        and (evidence := stated_service_phase(pages, start, end))
        and schedule.service_phase != evidence[0]
    ):
        issues.append(
            f"service_phase: the service statement specifies {evidence[0]}-phase service."
        )
    for source in expected.charges:
        condition = source.applicability
        found = any(
            charge.type == source.type
            and charge.value == source.value
            and charge.applicability.phase == condition.phase
            and {code_key(name) for name in charge.applicability.periods}
            == {code_key(name) for name in condition.periods}
            for charge in schedule.charges
        )
        if not found:
            label = (
                f"{condition.phase}-phase"
                if condition.phase
                else ", ".join(condition.periods)
            )
            issues.append(
                f"Missing or mismatched source row for {source.type} {label} ({source.value:g})."
            )
    expected_phase_amounts = {
        charge.value: charge.applicability.phase
        for charge in expected.charges
        if charge.applicability.phase is not None
        and sum(item.value == charge.value for item in expected.charges) == 1
    }
    for charge in schedule.charges:
        phase = expected_phase_amounts.get(charge.value)
        if (
            charge.type == "customer"
            and phase
            and charge.applicability.phase not in {None, phase}
        ):
            issues.append(
                f"Source row for customer charge {charge.value:g} specifies {phase}-phase service."
            )
    for period in expected.periods:
        actual = next(
            (
                item
                for item in schedule.periods
                if code_key(item.name) == code_key(period.name)
            ),
            None,
        )
        for window in period.windows:
            if not actual or not any(
                (item.start, item.end, item.days, item.months)
                == (window.start, window.end, window.days, window.months)
                for item in actual.windows
            ):
                issues.append(
                    f"Missing {period.name} window for {window.season}: {window.start}–{window.end}."
                )
    return issues
