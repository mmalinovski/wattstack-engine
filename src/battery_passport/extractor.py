"""AI + heuristic battery datasheet extractor mapped to DIN DKE SPEC 99100.

Uses Google GenAI (`google-genai`) native PDF byte ingestion so multi-page English,
German, Dutch, Czech, and Chinese PDFs are parsed directly without heavy OCR/Poppler
dependencies (stays well under Railway Free Tier's 0.5 GB RAM budget).
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from src.battery_passport.schema import DIN_DKE_SPEC_99100_FIELDS, FIELD_BY_KEY
from src.config import Settings, get_settings

logger = logging.getLogger(__name__)


def _build_extraction_prompt(company_name: str, model_name: str) -> str:
    field_lines = "\n".join(
        f'- "{f.key}": {f.label_en} (unit: {f.unit or "text"}, cluster: {f.cluster_name})'
        for f in DIN_DKE_SPEC_99100_FIELDS
    )
    return (
        "You are an EU Battery Regulation (Regulation (EU) 2023/1542) and DIN DKE SPEC 99100 "
        "compliance auditor. Inspect the attached battery datasheet / compliance document for "
        f"company '{company_name}', model '{model_name}'.\n\n"
        "STRICT FACT-CHECK RULES:\n"
        "1. ONLY extract values explicitly stated in the document. NEVER invent, guess, or estimate.\n"
        "2. If a field is NOT present in the document, OMIT it or set value to null.\n"
        "3. Every extracted field MUST include a concise `citation` referencing the exact page "
        "or section (e.g., 'Datasheet p. 1 — Electrical Specs' or 'UN38.3 p. 2').\n"
        "4. Also detect `energy_kwh` (numeric float in kWh, e.g., 3.84 for 3840 Wh or 12.8V * 300Ah).\n\n"
        "Target DIN DKE SPEC 99100 attribute keys:\n"
        f"{field_lines}\n\n"
        "Return ONLY valid JSON with this exact structure:\n"
        "{\n"
        '  "detected_model_name": "string or null",\n'
        '  "energy_kwh": 3.84,\n'
        '  "fields": {\n'
        '    "<key>": {"value": "extracted value string", "citation": "Datasheet p. 1"}\n'
        "  }\n"
        "}\n"
    )


def _strip_json_fences(raw_text: str) -> str:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def extract_with_heuristics(
    *,
    raw_text: str,
    company_name: str,
    model_name: str,
    source_label: str = "Datasheet",
) -> tuple[dict[str, dict[str, Any]], float | None]:
    """Deterministic regex fallback for local testing or non-Gemini dry runs."""
    text = raw_text or ""
    fields: dict[str, dict[str, Any]] = {}
    energy_kwh: float | None = None

    def _set(key: str, value: str, citation: str) -> None:
        if key in FIELD_BY_KEY and value.strip():
            fields[key] = {
                "value": value.strip(),
                "status": "verified",
                "citation": citation,
                "source": "datasheet",
            }

    if company_name.strip():
        _set("manufacturer_name", company_name.strip(), f"{source_label} — Header")

    # Chemistry
    if re.search(r"LiFePO4|LFP|Lithium[- ]?Eisen[- ]?Phosphat|Lithium Iron Phosphate", text, re.I):
        _set("battery_chemistry", "LiFePO4 (LFP)", f"{source_label} — Chemistry")
    elif re.search(r"\bNMC\b|\bNCA\b|Li-?Ion", text, re.I):
        _set("battery_chemistry", "Lithium-Ion (NMC/Li-Ion)", f"{source_label} — Chemistry")

    # Nominal voltage
    v_match = re.search(r"(?:nominal\s*voltage|nennspannung|spannung)?\s*(\d{1,2}(?:[.,]\d)?)\s*V\b", text, re.I)
    voltage_val: float | None = None
    if v_match:
        voltage_str = v_match.group(1).replace(",", ".")
        try:
            voltage_val = float(voltage_str)
            _set("nominal_voltage_v", f"{voltage_val:g} V", f"{source_label} — Electrical Specs")
        except ValueError:
            pass

    # Rated capacity (Ah)
    ah_match = re.search(r"(\d{2,4}(?:[.,]\d)?)\s*Ah\b", text, re.I)
    ah_val: float | None = None
    if ah_match:
        ah_str = ah_match.group(1).replace(",", ".")
        try:
            ah_val = float(ah_str)
            _set("rated_capacity_ah", f"{ah_val:g} Ah", f"{source_label} — Electrical Specs")
        except ValueError:
            pass

    # Energy (Wh or kWh)
    kwh_match = re.search(r"(\d{1,3}(?:[.,]\d{1,2})?)\s*kWh\b", text, re.I)
    wh_match = re.search(r"(\d{3,5}(?:[.,]\d)?)\s*Wh\b", text, re.I)
    if kwh_match:
        energy_kwh = float(kwh_match.group(1).replace(",", "."))
        _set("certified_usable_energy_kwh", f"{energy_kwh:.2f} kWh", f"{source_label} — Energy")
    elif wh_match:
        wh_num = float(wh_match.group(1).replace(",", "."))
        energy_kwh = round(wh_num / 1000.0, 2)
        _set(
            "certified_usable_energy_kwh",
            f"{energy_kwh:.2f} kWh ({int(wh_num)} Wh)",
            f"{source_label} — Energy",
        )
    elif voltage_val and ah_val:
        energy_kwh = round((voltage_val * ah_val) / 1000.0, 2)
        _set(
            "certified_usable_energy_kwh",
            f"{energy_kwh:.2f} kWh",
            f"{source_label} — Derived from V × Ah",
        )

    if energy_kwh and energy_kwh > 2.0:
        _set(
            "battery_category",
            "Industrial Battery (>2 kWh) — Reg. (EU) 2023/1542",
            f"{source_label} — Capacity > 2 kWh",
        )

    # Weight
    kg_match = re.search(r"(\d{1,3}(?:[.,]\d{1,2})?)\s*kg\b", text, re.I)
    if kg_match:
        _set(
            "battery_mass_kg",
            f"{kg_match.group(1).replace(',', '.')} kg",
            f"{source_label} — Mechanical",
        )

    # Continuous discharge current / power
    amp_match = re.search(
        r"(?:continuous|dauer|max\.?\s*(?:entlade|discharge)[^\d]{0,20})(\d{2,3})\s*A\b",
        text,
        re.I,
    )
    if amp_match:
        amps = int(amp_match.group(1))
        watts_str = f" (~{int(amps * voltage_val):,} W)" if voltage_val else ""
        _set("max_continuous_power_w", f"{amps} A continuous{watts_str}", f"{source_label} — BMS")

    # Cycle life
    cyc_match = re.search(r"([≥>]?\s*\d[\d.,\s]{2,5})\s*(?:cycles|zyklen)", text, re.I)
    if cyc_match:
        _set("expected_cycle_life", f"{cyc_match.group(1).strip()} cycles", f"{source_label} — Lifecycle")

    # Certifications mentioned
    if re.search(r"UN\s*38\.3", text, re.I):
        _set("un38_3_test_summary_ref", "UN38.3 referenced (report ID pending upload)", f"{source_label} — Certifications")
    if re.search(r"IEC\s*62619|EN\s*62619", text, re.I):
        _set("iec_62619_safety_cert_ref", "IEC 62619 referenced (report ID pending upload)", f"{source_label} — Certifications")
    if re.search(r"\bCE\b", text):
        _set("ce_and_collection_symbols", "CE marked (confirm 2023/1542 crossed-out bin symbol)", f"{source_label} — Markings")

    # Operating temperature
    temp_match = re.search(r"(-?\d{1,2}\s*°?\s*C\s*(?:to|bis|[-–])\s*\+?\d{2}\s*°?\s*C)", text, re.I)
    if temp_match:
        _set("operating_temperature_range_c", temp_match.group(1).strip(), f"{source_label} — Environment")

    # BMS / Bluetooth / CAN
    if re.search(r"Bluetooth|CAN-?Bus|RS485|Smart\s*BMS", text, re.I):
        _set(
            "bms_soh_tracking_interface",
            "Integrated Smart BMS (Bluetooth / CAN / RS485 — confirm SoH readout)",
            f"{source_label} — BMS",
        )

    # Warranty
    war_match = re.search(r"(\d{1,2})\s*(?:years?|jahre)\s*(?:warranty|garantie)", text, re.I)
    if war_match:
        _set("commercial_warranty_years", f"{war_match.group(1)} years", f"{source_label} — Warranty")

    return fields, energy_kwh


def extract_battery_datasheet(
    *,
    company_name: str,
    model_name: str,
    pdf_bytes: bytes | None = None,
    raw_text: str | None = None,
    source_filename: str | None = None,
    settings: Settings | None = None,
) -> tuple[dict[str, dict[str, Any]], float | None, str]:
    """Extract DIN DKE SPEC 99100 attributes from a PDF or text datasheet.

    Returns `(fields_map, energy_kwh, extraction_engine)`.
    """
    cfg = settings or get_settings()
    source_label = source_filename or "Datasheet"

    if cfg.has_gemini and (pdf_bytes or (raw_text and raw_text.strip())):
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=cfg.gemini_api_key.get_secret_value())
            prompt = _build_extraction_prompt(company_name=company_name, model_name=model_name)

            contents: list[Any] = [prompt]
            if pdf_bytes:
                contents.append(
                    types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf")
                )
            if raw_text and raw_text.strip():
                contents.append(f"\n--- DATASHEET TEXT ---\n{raw_text.strip()[:30000]}")

            response = client.models.generate_content(
                model=cfg.gemini_flash_model,
                contents=contents,
                config=types.GenerateContentConfig(
                    temperature=0.0,
                    response_mime_type="application/json",
                ),
            )
            parsed = json.loads(_strip_json_fences(response.text or "{}"))
            raw_fields = parsed.get("fields") or {}
            clean_fields: dict[str, dict[str, Any]] = {}
            for key, item in raw_fields.items():
                if key not in FIELD_BY_KEY or not isinstance(item, dict):
                    continue
                val = str(item.get("value") or "").strip()
                if not val or val.lower() in ("null", "none", "n/a", "missing", "unknown"):
                    continue
                clean_fields[key] = {
                    "value": val,
                    "status": "verified",
                    "citation": str(item.get("citation") or f"{source_label} (AI verified)"),
                    "source": "gemini_pdf" if pdf_bytes else "gemini_text",
                }
            if company_name.strip() and "manufacturer_name" not in clean_fields:
                clean_fields["manufacturer_name"] = {
                    "value": company_name.strip(),
                    "status": "verified",
                    "citation": "Operator Input",
                    "source": "operator",
                }

            energy_kwh_raw = parsed.get("energy_kwh")
            energy_kwh: float | None = None
            if energy_kwh_raw is not None:
                try:
                    energy_kwh = round(float(energy_kwh_raw), 2)
                except (TypeError, ValueError):
                    energy_kwh = None
            return clean_fields, energy_kwh, f"gemini:{cfg.gemini_flash_model}"
        except Exception as exc:
            logger.warning("Gemini datasheet extraction failed; falling back to heuristics: %s", exc)

    # Heuristic fallback when Gemini is unavailable or running offline/tests
    fallback_text = raw_text or ""
    if not fallback_text and pdf_bytes:
        # Best-effort ASCII/UTF-8 text extraction from uncompressed PDF streams
        fallback_text = pdf_bytes.decode("latin-1", errors="ignore")
    fields, energy_kwh = extract_with_heuristics(
        raw_text=fallback_text,
        company_name=company_name,
        model_name=model_name,
        source_label=source_label,
    )
    return fields, energy_kwh, "heuristic"


def build_demo_ective_lc300l() -> dict[str, Any]:
    """Pre-built realistic Gap Audit based on ECTIVE (batterium GmbH) LC 300L (3.84 kWh)."""
    fields = {
        "manufacturer_name": {
            "value": "batterium GmbH (Brand: ECTIVE) — Freiberg am Neckar, DE",
            "status": "verified",
            "citation": "ECTIVE LC 300L Datasheet p. 2",
            "source": "datasheet",
        },
        "battery_category": {
            "value": "Industrial Battery (>2 kWh) — Reg. (EU) 2023/1542",
            "status": "verified",
            "citation": "Derived from 3,840 Wh > 2,000 Wh threshold",
            "source": "datasheet",
        },
        "battery_mass_kg": {
            "value": "31.5 kg",
            "status": "verified",
            "citation": "ECTIVE LC 300L Datasheet p. 1 — Mechanical",
            "source": "datasheet",
        },
        "battery_chemistry": {
            "value": "LiFePO4 (Lithium Iron Phosphate)",
            "status": "verified",
            "citation": "ECTIVE LC 300L Datasheet p. 1 — Overview",
            "source": "datasheet",
        },
        "ce_and_collection_symbols": {
            "value": "CE mark printed (verify crossed-out bin + 2023/1542 QR label)",
            "status": "verified",
            "citation": "ECTIVE LC 300L Datasheet p. 2 — Compliance",
            "source": "datasheet",
        },
        "nominal_voltage_v": {
            "value": "12.8 V (Operating 10.0–14.6 V)",
            "status": "verified",
            "citation": "ECTIVE LC 300L Datasheet p. 1 — Electrical",
            "source": "datasheet",
        },
        "rated_capacity_ah": {
            "value": "300 Ah",
            "status": "verified",
            "citation": "ECTIVE LC 300L Datasheet p. 1 — Electrical",
            "source": "datasheet",
        },
        "certified_usable_energy_kwh": {
            "value": "3.84 kWh (3,840 Wh)",
            "status": "verified",
            "citation": "ECTIVE LC 300L Datasheet p. 1 — Electrical",
            "source": "datasheet",
        },
        "max_continuous_power_w": {
            "value": "2,560 W (200 A continuous / 150 A max charge)",
            "status": "verified",
            "citation": "ECTIVE LC 300L Datasheet p. 1 — BMS",
            "source": "datasheet",
        },
        "expected_cycle_life": {
            "value": "≥ 4,000 cycles @ 80% DoD (25°C)",
            "status": "verified",
            "citation": "ECTIVE LC 300L Datasheet p. 1 — Lifecycle",
            "source": "datasheet",
        },
        "operating_temperature_range_c": {
            "value": "Charge 0°C..+55°C (LT heated -30°C) / Discharge -20°C..+60°C",
            "status": "verified",
            "citation": "ECTIVE LC 300L Datasheet p. 1 — Environment",
            "source": "datasheet",
        },
        "bms_soh_tracking_interface": {
            "value": "Smart BMS via Bluetooth App (confirm Legitimate-Interest SoH export)",
            "status": "verified",
            "citation": "ECTIVE LC 300L BT Datasheet p. 1",
            "source": "datasheet",
        },
        "commercial_warranty_years": {
            "value": "5 years",
            "status": "verified",
            "citation": "ECTIVE LC 300L Datasheet p. 2 — Warranty",
            "source": "datasheet",
        },
    }
    return {
        "company_name": "batterium GmbH (ECTIVE)",
        "country_code": "DE",
        "model_name": "ECTIVE LC 300L BT (12.8V 300Ah)",
        "battery_category": "industrial_gt_2kwh",
        "energy_kwh": 3.84,
        "source_filename": "ECTIVE_LC_300L_Datasheet_Demo.pdf",
        "fields": fields,
    }
