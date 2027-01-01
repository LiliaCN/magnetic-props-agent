from datetime import datetime, timezone
from typing import Literal, Optional
from pydantic import BaseModel, Field

AlloyFamily = Literal[
    "ferritic_ss",                 # e.g., AISI 430, 409, 446 (400-series)
    "martensitic_ss",              # e.g., AISI 410, 420, or non-400-series 17-4 PH, 15-5 PH, 13-8 Mo
    "fe_ni_invar",                 # e.g., Invar 36 (Fe-36Ni), Super Invar
    "fe_ni_permalloy",             # e.g., Permalloy 78/80, Mu-metal, NiFeMo
    "am_comparable_soft_magnetic", # Comparable soft-magnetic alloys used in AM (e.g., Fe-Si, Fe-Co)
]

FrequencyBand = Literal[
    "dc_quasi_static",
    "power_50_60hz",
    "intermediate_khz",
    "megahertz_mhz",
    "radiofrequency_rf",
]

ManufacturingRoute = Literal[
    "rolling",            # Cold or hot rolling (required traditional route)
    "traditional_other",  # Second traditional route: forging, casting, MIM, powder metallurgy
    "lpbf",               # Laser Powder Bed Fusion (required AM route)
    "other",
]
class PaperReviewAudit(BaseModel):
    """Audit record for every retrieved paper—whether included, excluded, or flagged."""

    doi: str
    title: str
    publication_year: int
    source_database: Literal["openalex", "semantic_scholar", "arxiv", "crossref", "manual"]
    inspection_scope: Literal["title_abstract_only", "full_text_pdf", "full_text_html", "tables_missing"] = Field(
        ..., description="Exact portion of the article inspected by the agent"
    )
    decision: Literal["include", "exclude", "needs_human_review"] = Field(
        ..., description="Screening or extraction verdict"
    )
    decision_rationale: str = Field(
        ..., description="Concrete reason for inclusion/exclusion (e.g., 'Reports mu_r vs. cold-rolling % for 316L')"
    )
    uncertainties: list[str] = Field(
        default_factory=list,
        description="Ambiguities encountered (e.g., 'Units for Hc unclear', 'Phase fraction not quantified', 'Paywalled full text')",
    )
    confidence: Literal["high", "medium", "low"] = Field(
        ..., description="Agent self-assessed confidence in the extracted data"
    )

class AlloyMagneticMeasurement(BaseModel):
    """Single validated magnetic measurement at a defined alloy, route, temperature, and frequency."""

    alloy_designation: str = Field(
        ..., description="Exact grade/name, e.g., AISI 430, AISI 410, 17-4 PH, Invar 36, Permalloy 80"
    )
    is_400_series_ss: Optional[bool] = Field(
        None, description="True if 400-series stainless steel (409, 410, 420, 430), False if non-400 (e.g., 17-4 PH)"
    )
    alloy_family: AlloyFamily
    composition_wt_pct: dict[str, float] = Field(
        ..., description="Element symbols mapped to weight percent, e.g., {'Fe': 81.0, 'Cr': 17.5, 'Si': 0.5}"
    )
    form_factor: Literal["bulk", "sheet_strip", "lamination", "powder", "am_printed_part"] = Field(
        ..., description="Bulk/sheet/AM geometry only; thin films and 2D materials are strictly excluded"
    )
    manufacturing_route: ManufacturingRoute
    processing_details: str = Field(
        ..., description="Rolling reduction %, annealing T/time, LPBF laser power/scan speed, heat treatment"
    )
    microstructure_notes: Optional[str] = Field(
        None, description="Grain size, texture, retained austenite %, delta-ferrite, porosity, internal stress"
    )
    test_temperature_k: float = Field(..., gt=0, description="Measurement temperature in Kelvin (293-300 K = RT)")
    temperature_regime: Literal["room_temperature", "elevated_temperature"]
    frequency_hz: Optional[float] = Field(None, ge=0, description="Exact test frequency in Hz (0 for DC)")
    frequency_band: FrequencyBand

    # Intrinsic vs. processing-dependent magnetic properties
    saturation_magnetization_t_or_emu_g: Optional[str] = Field(
        None, description="Intrinsic Ms / Bs with units (e.g., '1.58 T' or '165 emu/g')"
    )
    curie_temperature_k: Optional[float] = Field(None, gt=0, description="Intrinsic Curie temperature TC in Kelvin")
    magnetostriction_ppm: Optional[float] = Field(None, description="Saturation magnetostriction lambda_s in ppm")
    relative_permeability: Optional[float] = Field(None, gt=0, description="Initial or max relative permeability mu_r")
    coercivity_a_per_m: Optional[float] = Field(None, ge=0, description="Coercivity Hc in A/m")
    core_loss_w_per_kg: Optional[float] = Field(None, ge=0, description="Total core/eddy/hysteresis loss in W/kg")
    complex_permeability_or_skin_depth: Optional[str] = Field(
        None, description="High-frequency mu'/mu'' or skin depth metrics in MHz/RF regimes"
    )

    model_type: Literal["none_experimental_only", "dft_ml_potential", "calphad", "phenomenological"] = Field(
        "none_experimental_only", description="Mathematical model type used or validated in this record"
    )
    model_details: Optional[str] = Field(
        None, description="Model name/equations (e.g., Bertotti loss separation, Jiles-Atherton, spin-lattice DFT)"
    )

class PaperAuditRecord(BaseModel):
    """Complete provenance, screening decision, uncertainty log, and extracted data for one source."""

    timestamp_utc: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    source_origin: Literal["onedrive_magnetismo", "yahoo_email", "openalex", "semantic_scholar", "arxiv", "crossref"]
    source_identifier: str = Field(
        ..., description="DOI if available, or file path / Yahoo email subject + date"
    )
    doi: Optional[str] = Field(None, description="Canonical DOI when known")
    title: str
    publication_year: Optional[int] = None
    recency_tier: Literal["foundational", "intermediate", "recent_under_5yr"] = Field(
        ..., description="'recent_under_5yr' for 2022-2026 publications"
    )
    is_peer_reviewed: bool = Field(..., description="False for blogs, news, non-peer-reviewed reports")
    inspection_scope: Literal["title_abstract_only", "full_text_pdf", "partial_text_tables_missing"] = Field(
        ..., description="Exact portion of the document read by the agent"
    )
    decision: Literal["include", "exclude", "needs_human_review"]
    exclusion_or_inclusion_reason: str = Field(
        ..., description="Explicit justification (e.g., 'Excluded: austenitic 316L', 'Excluded: sputtered thin film')"
    )
    uncertainties: list[str] = Field(
        default_factory=list,
        description="Specific ambiguities, missing experimental parameters, or paywall gaps",
    )
    confidence: Literal["high", "medium", "low"]
    measurements: list[AlloyMagneticMeasurement] = Field(default_factory=list)
