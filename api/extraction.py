"""Shared tariff extraction schema, PDF text reader, and model prompt."""

from __future__ import annotations

import json
import logging
import re
from calendar import monthrange
from datetime import datetime, timezone
from functools import lru_cache
from io import BytesIO
from time import perf_counter
from typing import Annotated, Any, BinaryIO, List, Literal, Optional, TypedDict

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    FiniteFloat,
    TypeAdapter,
    model_validator,
    with_config,
)
from pydantic.json_schema import SkipJsonSchema, WithJsonSchema
from pypdf import PdfReader, PdfWriter

from api.commodities import COMMODITY_LABELS, Commodity

log = logging.getLogger(__name__)
pdf_log = logging.getLogger("uvicorn.error.ratescan.pdf")
# The workbench already records this version on scans. The active prompt is unchanged.
PROMPT_VERSION = "poc_v1+workbench_v9"
ChargePass = Literal["base", "add_on"]
BASE_CHARGE_TYPES = ("customer", "energy", "demand", "lighting", "other")
ADD_ON_CHARGE_TYPES = (
    "minimum_bill",
    "minimum_bill_horsepower_rate",
    "power_cost_adjustment",
    "city_dividend",
    "primary_metering_discount",
    "transformer_ownership_discount",
    "adjustment",
    "discount",
    "rider",
    "surcharge",
    "credit",
    "fee",
    "tax",
)
CHARGE_TYPES = {"base": BASE_CHARGE_TYPES, "add_on": ADD_ON_CHARGE_TYPES}
PdfParser = Literal["pypdf", "markitdown", "docling"]
DEFAULT_PDF_PARSER: PdfParser = "docling"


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
ALL_WEEKDAYS = frozenset(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"))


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

    def is_month_only(self) -> bool:
        return (
            bool(self.months)
            and (not self.days or set(self.days) == ALL_WEEKDAYS)
            and self.start is None
            and self.end is None
        )

    def covers_whole_months(self) -> bool:
        if (
            not self.months
            or (self.days and set(self.days) != ALL_WEEKDAYS)
            or (self.start, self.end) not in {(None, None), ("00:00", "24:00")}
            or self.timezone
            or self.holiday_rule
        ):
            return False
        if not self.season_start and not self.season_end:
            return True
        if not self.season_start or not self.season_end:
            return False
        first, first_day = map(int, self.season_start.split("-"))
        last, last_day = map(int, self.season_end.split("-"))
        months = {
            (first - 1 + step) % 12 + 1 for step in range((last - first) % 12 + 1)
        }
        return (
            first_day == 1
            and last_day == monthrange(2000, last)[1]
            and months == set(self.months)
        )


class RatePeriod(BaseModel):
    name: str
    windows: list[TimeWindow] = Field(default_factory=list)


class ChargeApplicability(BaseModel):
    phase: Literal[1, 3] | None = None
    periods: list[str] = Field(default_factory=list)
    timing: Literal["all_year", "periods"] | None = None

    @model_validator(mode="after")
    def validate_timing(self):
        if self.timing == "periods" and not self.periods:
            raise ValueError("Period-based charges require at least one period name.")
        if self.timing == "all_year" and self.periods:
            raise ValueError("Year-round charges cannot also name periods.")
        return self


StructuredApplicability = Annotated[
    ChargeApplicability,
    WithJsonSchema(
        {
            "anyOf": [
                {
                    "type": "object",
                    "properties": {
                        "timing": {"const": timing},
                        "phase": {"enum": [1, 3, None]},
                        "periods": {
                            "type": "array",
                            "items": {"type": "string", "minLength": 1},
                            **bounds,
                        },
                    },
                    "required": ["timing", "periods"],
                    "additionalProperties": False,
                }
                for timing, bounds in (
                    ("all_year", {"maxItems": 0}),
                    ("periods", {"minItems": 1}),
                )
            ]
        },
        mode="validation",
    ),
]


@with_config(ConfigDict(extra="forbid"))
class BoundedTier(TypedDict):
    limit: Literal["bounded"]
    upper_bound: FiniteFloat
    basis: Annotated[str, Field(min_length=1)]
    value: FiniteFloat


@with_config(ConfigDict(extra="forbid"))
class OpenEndedTier(TypedDict):
    limit: Literal["open_ended"]
    basis: Annotated[str, Field(min_length=1)]
    value: FiniteFloat


typed_tier = TypeAdapter(BoundedTier | OpenEndedTier)


def legacy_tier(value):
    if isinstance(value, dict) and "limit" in value:
        return typed_tier.validate_python(value)
    if isinstance(value, dict) and "value" in value and "limit" not in value:
        for key, basis in (
            ("up_to_kwh", "kWh"),
            ("up_to_kw", "kW"),
            ("up_to_hours_of_demand", "hours of demand"),
        ):
            if key in value:
                value = {
                    "upper_bound": value[key],
                    "basis": basis,
                    "value": value["value"],
                }
                break
        if set(value) == {"upper_bound", "basis", "value"}:
            if value["upper_bound"] is None:
                return {
                    "limit": "open_ended",
                    "basis": value["basis"],
                    "value": value["value"],
                }
            return {"limit": "bounded", **value}
    return value


# Existing scans can contain arbitrary tier dictionaries. Only expose the typed
# format in the schema sent to the model.
StoredTier = Annotated[
    BoundedTier | OpenEndedTier | SkipJsonSchema[Any],
    Field(union_mode="left_to_right"),
    BeforeValidator(legacy_tier),
]
BillingUnit = Annotated[
    str,
    Field(description="Billing basis such as per month, per day, per kWh, or per kW."),
]


def require_applicability(schema):
    schema["required"].append("applicability")


class Charge(BaseModel):
    model_config = ConfigDict(json_schema_extra=require_applicability)

    type: str
    value: Optional[float] = None
    unit: BillingUnit | None = None
    structure: Optional[str] = None
    applicability: StructuredApplicability = Field(default_factory=ChargeApplicability)
    tiers: list[StoredTier] | None = None
    notes: Optional[str] = None


class Schedule(BaseModel):
    schedule_name: str
    commodity: Commodity | None = Field(
        default=None, exclude_if=lambda commodity: commodity is None
    )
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


def build_prompt(
    schedule_text: str,
    *,
    commodity: Commodity | None = None,
    charge_pass: ChargePass | None = None,
) -> str:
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
                        "unit": "billing basis such as per month, per day, per kWh, per kW|null",
                        "structure": "flat|tiered|tou|seasonal|null",
                        "tiers": [
                            {
                                "limit": "bounded",
                                "upper_bound": "cumulative quantity limit",
                                "basis": "kWh, kW, hours of demand, or other quantity unit",
                                "value": "numeric rate for this tier",
                            },
                            {
                                "limit": "open_ended",
                                "basis": "same quantity unit",
                                "value": "numeric rate for all additional usage",
                            },
                        ],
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
    if commodity:
        scope += (
            f" Extract only {COMMODITY_LABELS[commodity]} schedules. "
            f"For each confirmed schedule set commodity to {commodity!r}. "
            "Use the excerpt to confirm the commodity. Skip schedules whose commodity "
            "cannot be established from the excerpt."
        )
        schema_hint["schedules"][0]["commodity"] = commodity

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
        "timing": "all_year|periods",
        "periods": ["exact period names"],
    }
    charge_scope = (
        "- Include customer charge, energy charge, and demand charge if present."
    )
    if charge_pass:
        schedule_hint["charges"][0]["type"] = "|".join(CHARGE_TYPES[charge_pass])
        if charge_pass == "base":
            charge_scope = (
                "- Extract the core customer, energy, demand, and lighting prices. "
                "Leave minimum bills, discounts, adjustments, and riders for the add-on pass.\n"
                "- Read each labeled seasonal table on its own. For two seasons with different "
                "rates, return two energy charge objects. Each carries just that season's tiers "
                "and one period name. Start a new charge after an open-ended tier."
            )
        else:
            charge_scope = (
                "- Extract add-ons only: minimum bills, discounts, riders, and adjustments. "
                "Scan the whole excerpt, including prose and shared provisions. "
                "Use an empty schedules array when there are no add-ons.\n"
                "- A fixed minimum bill is a minimum_bill even when it equals the customer charge. "
                "Use power_cost_adjustment with value null and unit per kWh when the tariff "
                "references a variable energy adjustment without a fixed amount. "
                "Use city_dividend for a named city dividend and percent of total bill for its "
                "unit when that is the stated base. For percent units, record the printed number "
                "in percentage points, for example 5% becomes value 5. Use positive magnitudes "
                "for explicitly named discounts. "
                "Use notes for adjustment formulas, eligibility, or exceptions."
            )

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
{charge_scope}
- For unit, use the billing basis printed in the tariff, such as "per month" or "per kWh".
- For tiers such as "First 300 kWh", use limit "bounded" and upper_bound 300. For "All additional kWh", use limit "open_ended" and omit upper_bound. Never invent a ceiling for remaining usage. Set the charge value to null and put numeric rates in the tier values.
- For a seasonal charge, set applicability.timing to "periods" and list its period name in applicability.periods. Emit a separate charge for each season, even if both have a tier with the same rate. A period defined by June–October billing has a window with months [6, 7, 8, 9, 10]. Include the months from the source when it gives them.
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
    parser: PdfParser = "pypdf",
    job_id: str | None = None,
) -> list[str]:
    started = perf_counter()
    requested = f"{page_range[0]}–{page_range[1]}" if page_range else "all"
    pdf_log.info(
        "PDF parse started job=%s parser=%s pages=%s", job_id, parser, requested
    )
    stage = "opening PDF"
    try:
        reader = PdfReader(source)
        page_count = len(reader.pages)
        if max_pages is not None and page_count > max_pages:
            raise ValueError(f"PDFs must have {max_pages} pages or fewer.")
        first, last = page_range or (1, page_count)
        if page_range and not 1 <= first <= last <= page_count:
            raise ValueError("Requested PDF page range is outside the document.")
        stage = "extracting text"
        pages = (
            _parse_pdf_pages(reader, first, last, parser, job_id) if page_count else []
        )
    except Exception as exc:
        pdf_log.error(
            "PDF parse failed job=%s parser=%s pages=%s stage=%s error_type=%s elapsed_s=%.3f",
            job_id,
            parser,
            requested,
            stage,
            type(exc).__name__,
            perf_counter() - started,
        )
        raise

    lengths = [len(page.strip()) for page in pages[first - 1 : last]]
    empty_pages = [number for number, size in enumerate(lengths, first) if not size]
    pdf_log.info(
        "PDF parse finished job=%s parser=%s pages=%s document_pages=%d "
        "readable_pages=%d characters=%d elapsed_s=%.3f",
        job_id,
        parser,
        requested,
        page_count,
        len(lengths) - len(empty_pages),
        sum(lengths),
        perf_counter() - started,
    )
    if empty_pages:
        pdf_log.warning(
            "PDF pages without text job=%s parser=%s pages=%s",
            job_id,
            parser,
            empty_pages,
        )
    pdf_log.debug(
        "PDF page character counts job=%s parser=%s counts=%s",
        job_id,
        parser,
        dict(enumerate(lengths, first)),
    )
    return pages


def _parse_pdf_pages(
    reader: PdfReader, first: int, last: int, parser: PdfParser, job_id: str | None
) -> list[str]:
    pages = [""] * len(reader.pages)
    if parser == "docling":
        from docling.datamodel.base_models import ConversionStatus, DocumentStream

        reader.stream.seek(0)
        result = docling_converter().convert(
            DocumentStream(name="tariff.pdf", stream=BytesIO(reader.stream.read())),
            page_range=(first, last),
        )
        if result.status == ConversionStatus.PARTIAL_SUCCESS or result.errors:
            pdf_log.warning(
                "Docling conversion issues job=%s status=%s issues=%d",
                job_id,
                result.status.value,
                len(result.errors),
            )
        for page_number in range(first, last + 1):
            pages[page_number - 1] = result.document.export_to_markdown(
                page_no=page_number
            )
        return pages

    if parser == "markitdown":
        from markitdown import MarkItDown, StreamInfo

        converter = MarkItDown(enable_plugins=False)
        for index in range(first - 1, last):
            writer = PdfWriter()
            writer.add_page(reader.pages[index])
            with BytesIO() as page_pdf:
                writer.write(page_pdf)
                page_pdf.seek(0)
                pages[index] = converter.convert_stream(
                    page_pdf, stream_info=StreamInfo(extension=".pdf")
                ).markdown
        return pages

    for i in range(first - 1, last):
        p = reader.pages[i]
        try:
            text = p.extract_text() or ""
        except Exception as exc:
            log.warning(
                "PDF page parse failed job=%s parser=%s page=%d error_type=%s",
                job_id,
                parser,
                i + 1,
                type(exc).__name__,
            )
            text = ""
        pages[i] = text
    return pages


@lru_cache(maxsize=1)
def docling_converter():
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    return DocumentConverter(
        allowed_formats=[InputFormat.PDF],
        format_options={
            InputFormat.PDF: PdfFormatOption(
                pipeline_options=PdfPipelineOptions(do_ocr=False)
            )
        },
    )
