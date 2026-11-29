"""Shared tariff extraction schema, PDF text reader, and model prompt."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Annotated, BinaryIO, List, Literal, Optional

from pydantic import BaseModel, Field
from pypdf import PdfReader

log = logging.getLogger(__name__)
# The workbench already records this version on scans. The active prompt is unchanged.
PROMPT_VERSION = "poc_v1+workbench_v3"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def collapse_ws(s: str) -> str:
    return re.sub(
        r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", s.replace("\r", ""))
    ).strip()


class Citation(BaseModel):
    field: str
    page: int
    snippet: str


class EligibilityRules(BaseModel):
    demand_kw_max: Optional[float] = None
    service_voltage: Optional[str] = None
    geography: Optional[str] = None
    metering: Optional[str] = None


class Eligibility(BaseModel):
    summary: str
    rules: EligibilityRules = Field(default_factory=EligibilityRules)
    exclusions: Optional[str] = None


Clock = Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]


class TimeWindow(BaseModel):
    start: Clock | None = None
    end: Clock | Literal["24:00"] | None = None
    days: list[Literal["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]] = Field(
        default_factory=list
    )
    season: str | None = None
    months: list[Annotated[int, Field(ge=1, le=12)]] = Field(default_factory=list)
    season_start: str | None = Field(
        default=None, pattern=r"^(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$"
    )
    season_end: str | None = Field(
        default=None, pattern=r"^(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$"
    )
    timezone: str | None = None
    holiday_rule: str | None = None
    source: Citation | None = None


class RatePeriod(BaseModel):
    name: str
    windows: list[TimeWindow] = Field(default_factory=list)


class ChargeApplicability(BaseModel):
    phase: Literal[1, 3] | None = None
    periods: list[str] = Field(default_factory=list)


class Charge(BaseModel):
    type: str
    value: Optional[float] = None
    unit: Optional[str] = None
    structure: Optional[str] = None
    applicability: ChargeApplicability = Field(default_factory=ChargeApplicability)
    tiers: Optional[list] = None
    notes: Optional[str] = None


class Schedule(BaseModel):
    schedule_name: str
    schedule_code: Optional[str] = None
    effective_date: Optional[str] = None
    customer_class: Optional[str] = None
    eligibility: Eligibility
    service_phase: Literal[1, 3] | None = None
    periods: list[RatePeriod] = Field(default_factory=list)
    charges: List[Charge]
    citations: List[Citation]


class ExtractionPayload(BaseModel):
    schedules: List[Schedule]


def build_prompt(schedule_text: str) -> str:
    log.debug("Building extraction prompt (chars=%d)", len(schedule_text))

    # Keep the schema concrete and small-model-friendly.
    schema_hint = {
        "schedules": [
            {
                "schedule_name": "string",
                "schedule_code": "string|null",
                "effective_date": "string|null",
                "customer_class": "string|null",
                "eligibility": {
                    "summary": "string",
                    "rules": {
                        "demand_kw_max": "number|null",
                        "service_voltage": "string|null",
                        "geography": "string|null",
                        "metering": "string|null",
                    },
                    "exclusions": "string|null",
                },
                "charges": [
                    {
                        "type": "customer|energy|demand|other",
                        "value": "number|null",
                        "unit": "string|null",
                        "structure": "flat|tiered|tou|seasonal|null",
                        "tiers": "array|null",
                        "notes": "string|null",
                    }
                ],
                "citations": [
                    {
                        "field": "schedule_name",
                        "page": 1,
                        "snippet": "verbatim supporting text",
                    }
                ],
            }
        ]
    }

    scope = (
        "Extract actual utility rate schedules from the tariff excerpt. "
        "An index entry or a reference to another schedule is not a schedule. "
        "Return an empty schedules array if the excerpt contains no schedule."
    )

    schedule_hint = schema_hint["schedules"][0]
    schedule_hint["service_phase"] = "1|3|null"
    schedule_hint["periods"] = [
        {
            "name": "string",
            "windows": [
                {
                    "start": "HH:MM|null",
                    "end": "HH:MM or 24:00|null",
                    "days": ["Mon|Tue|Wed|Thu|Fri|Sat|Sun"],
                    "season": "string|null",
                    "months": ["month number 1-12"],
                    "season_start": "MM-DD|null",
                    "season_end": "MM-DD|null",
                    "timezone": "tariff clock convention|null",
                    "holiday_rule": "string|null",
                    "source": {
                        "field": "periods",
                        "page": 1,
                        "snippet": "verbatim text",
                    },
                }
            ],
        }
    ]
    schedule_hint["charges"][0]["applicability"] = {
        "phase": "1|3|null",
        "periods": ["exact period names"],
    }

    # IMPORTANT: spell out "no code fences" because many models default to ```json
    return f"""
You are an information extraction engine. {scope}

OUTPUT REQUIREMENTS (must follow exactly):
- Output MUST be a single JSON object, and MUST start with '{{' and end with '}}'.
- Do NOT output markdown. Do NOT wrap in ``` or ```json. Do NOT include explanations.
- The JSON MUST match this schema shape (keys, nesting, arrays):
{json.dumps(schema_hint, indent=2)}

CITATION RULES:
- Every non-null field must be supported by at least one citation in "citations".
- Citation objects:
  - field: the exact field name or dot-path (examples: "schedule_name", "eligibility.summary", "charges[0].value")
  - page: 1-based page number from the excerpt markers (e.g., "--- PAGE 7 ---" means page=7)
  - snippet: a short verbatim excerpt that supports the value
- If you are not confident, use null and do NOT cite.

CHARGE RULES:
- Include customer charge, energy charge, and demand charge if present.
- Set structure for each charge. Use "tiers" for quantity tiers only.
- If you cannot reliably structure tiers, set tiers=null and include a short description in notes.
- Use periods and applicability for TOU and seasonal rules, leaving tiers for quantity tiers. Include each separate peak window, preserve overlapping Base and Peak rules, and record the exact time basis and holiday treatment. Use 00:00 to 24:00 for all hours. Emit separate charges for single-phase and three-phase amounts with applicability.phase 1 and 3.

TARIFF EXCERPT:
<<<BEGIN EXCERPT>>>
{schedule_text}
<<<END EXCERPT>>>
""".strip()


def read_pdf_pages(
    source: str | BinaryIO,
    *,
    max_pages: int | None = None,
    page_range: tuple[int, int] | None = None,
) -> List[str]:
    log.debug("Reading PDF %s", source)
    reader = PdfReader(source)
    if max_pages is not None and len(reader.pages) > max_pages:
        raise ValueError(f"PDFs must have {max_pages} pages or fewer.")
    first, last = page_range or (1, len(reader.pages))
    if page_range and not 1 <= first <= last <= len(reader.pages):
        raise ValueError("Requested PDF page range is outside the document.")
    pages: List[str] = [""] * len(reader.pages)
    for i in range(first - 1, last):
        p = reader.pages[i]
        try:
            text = p.extract_text() or ""
        except Exception as e:
            log.warning("Failed extracting page %d: %s", i + 1, e)
            text = ""
        pages[i] = text
    log.debug("Extracted %d pages from PDF", len(pages))
    return pages
