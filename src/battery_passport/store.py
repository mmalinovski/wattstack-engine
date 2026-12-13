"""Supabase persistence adapter for `bp_*` tables with graceful local fallback.

All Battery Passport records live exclusively in `bp_audits`, `bp_supplier_submissions`,
and `bp_passports` so they remain completely isolated from WattStack's tables.
If `002_battery_passport.sql` hasn't been applied yet (or in local/test mode),
operations seamlessly fall back to an in-memory store without crashing.
"""

from __future__ import annotations

import logging
import re
import secrets
import uuid
from datetime import UTC, datetime
from typing import Any

from src.battery_passport.qr import build_gs1_digital_link
from src.battery_passport.schema import (
    FIELD_BY_KEY,
    build_three_tier_payloads,
    compute_readiness_summary,
    generate_pre_audit_outreach_email,
)
from src.config import Settings, get_settings
from src.db import get_supabase_client

logger = logging.getLogger(__name__)


def _slugify(value: str, fallback: str = "pack") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return (slug[:36] or fallback) + "-" + secrets.token_hex(3)


class BatteryPassportStore:
    """Data access layer for `bp_audits`, `bp_supplier_submissions`, and `bp_passports`."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        db_client: Any | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._db_client = db_client
        self._audits: dict[str, dict[str, Any]] = {}
        self._submissions: dict[str, list[dict[str, Any]]] = {}
        self._passports: dict[str, dict[str, Any]] = {}

    def _client(self) -> Any | None:
        if self._db_client is not None:
            return self._db_client
        if self.settings.has_supabase:
            try:
                return get_supabase_client(self.settings)
            except Exception as exc:
                logger.warning("Supabase client unavailable for bp_* store: %s", exc)
        return None

    def create_audit(
        self,
        *,
        company_name: str,
        country_code: str,
        model_name: str,
        battery_category: str,
        energy_kwh: float | None,
        source_filename: str | None,
        fields_map: dict[str, dict[str, Any]],
        base_url: str,
        created_by_email: str | None = None,
        gtin: str = "04260000000000",
        serial_number: str = "2027-0001",
    ) -> dict[str, Any]:
        now_iso = datetime.now(UTC).isoformat()
        audit_id = str(uuid.uuid4())
        share_token = secrets.token_urlsafe(12)
        supplier_token = secrets.token_urlsafe(12)
        passport_slug = _slugify(f"{company_name}-{model_name}")

        summary = compute_readiness_summary(fields_map)
        report_url = f"{base_url.rstrip('/')}/bp/report/{share_token}" if base_url else ""
        outreach_email = generate_pre_audit_outreach_email(
            company_name=company_name,
            model_name=model_name,
            energy_kwh=energy_kwh,
            summary=summary,
            report_url=report_url,
        )

        audit_row: dict[str, Any] = {
            "id": audit_id,
            "company_name": company_name.strip(),
            "country_code": (country_code or "DE").strip().upper()[:4],
            "model_name": model_name.strip(),
            "battery_category": battery_category or "industrial_gt_2kwh",
            "energy_kwh": energy_kwh,
            "source_filename": source_filename,
            "readiness_pct": summary["readiness_pct"],
            "verified_count": summary["verified_count"],
            "factory_missing_count": summary["factory_missing_count"],
            "operator_missing_count": summary["operator_missing_count"],
            "total_mandatory_count": summary["total_mandatory_count"],
            "fields_json": fields_map,
            "outreach_email_en": outreach_email,
            "share_token": share_token,
            "supplier_token": supplier_token,
            "passport_slug": passport_slug,
            "status": "audited",
            "created_by_email": created_by_email,
            "created_at": now_iso,
            "updated_at": now_iso,
        }

        gs1_link = build_gs1_digital_link(
            base_url or self.settings.ops_desk_url,
            passport_slug=passport_slug,
            gtin=gtin,
            serial=serial_number,
        )
        pub_p, legit_p, auth_p = build_three_tier_payloads(
            company_name=audit_row["company_name"],
            model_name=audit_row["model_name"],
            gtin=gtin,
            serial_number=serial_number,
            gs1_digital_link=gs1_link,
            fields_map=fields_map,
        )
        passport_row: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "audit_id": audit_id,
            "passport_slug": passport_slug,
            "gtin": gtin,
            "serial_number": serial_number,
            "gs1_digital_link": gs1_link,
            "eu_registry_status": "draft",
            "eu_registry_upi": f"urn:eu:dpp:batt:{passport_slug}",
            "public_payload": pub_p,
            "legitimate_interest_payload": legit_p,
            "authorities_payload": auth_p,
            "created_at": now_iso,
            "updated_at": now_iso,
        }

        self._audits[audit_id] = audit_row
        self._passports[passport_slug] = passport_row

        sb = self._client()
        if sb is not None:
            try:
                resp = sb.table("bp_audits").insert(audit_row).execute()
                if resp.data:
                    audit_row = resp.data[0]
                    self._audits[audit_row["id"]] = audit_row
                sb.table("bp_passports").insert(passport_row).execute()
            except Exception as exc:
                logger.warning("Failed to persist bp_audit to Supabase (using local memory): %s", exc)

        return audit_row

    def list_audits(self, limit: int = 30) -> list[dict[str, Any]]:
        sb = self._client()
        if sb is not None:
            try:
                resp = (
                    sb.table("bp_audits")
                    .select("*")
                    .order("created_at", desc=True)
                    .limit(limit)
                    .execute()
                )
                rows = list(resp.data or [])
                if rows:
                    return rows
            except Exception as exc:
                logger.warning("Failed to list bp_audits from Supabase: %s", exc)

        local = list(self._audits.values())
        local.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
        return local[:limit]

    def get_audit_by_id(self, audit_id: str) -> dict[str, Any] | None:
        sb = self._client()
        if sb is not None:
            try:
                resp = sb.table("bp_audits").select("*").eq("id", audit_id).limit(1).execute()
                if resp.data:
                    return resp.data[0]
            except Exception as exc:
                logger.warning("Failed to fetch bp_audit %s: %s", audit_id, exc)
        return self._audits.get(audit_id)

    def get_audit_by_share_token(self, share_token: str) -> dict[str, Any] | None:
        sb = self._client()
        if sb is not None:
            try:
                resp = (
                    sb.table("bp_audits")
                    .select("*")
                    .eq("share_token", share_token)
                    .limit(1)
                    .execute()
                )
                if resp.data:
                    return resp.data[0]
            except Exception as exc:
                logger.warning("Failed to fetch bp_audit by share_token: %s", exc)
        for row in self._audits.values():
            if row.get("share_token") == share_token:
                return row
        return None

    def get_audit_by_supplier_token(self, supplier_token: str) -> dict[str, Any] | None:
        sb = self._client()
        if sb is not None:
            try:
                resp = (
                    sb.table("bp_audits")
                    .select("*")
                    .eq("supplier_token", supplier_token)
                    .limit(1)
                    .execute()
                )
                if resp.data:
                    return resp.data[0]
            except Exception as exc:
                logger.warning("Failed to fetch bp_audit by supplier_token: %s", exc)
        for row in self._audits.values():
            if row.get("supplier_token") == supplier_token:
                return row
        return None

    def get_audit_by_passport_slug(self, passport_slug: str) -> dict[str, Any] | None:
        sb = self._client()
        if sb is not None:
            try:
                resp = (
                    sb.table("bp_audits")
                    .select("*")
                    .eq("passport_slug", passport_slug)
                    .limit(1)
                    .execute()
                )
                if resp.data:
                    return resp.data[0]
            except Exception as exc:
                logger.warning("Failed to fetch bp_audit by passport_slug: %s", exc)
        for row in self._audits.values():
            if row.get("passport_slug") == passport_slug:
                return row
        return None

    def get_passport_by_slug(self, passport_slug: str) -> dict[str, Any] | None:
        sb = self._client()
        if sb is not None:
            try:
                resp = (
                    sb.table("bp_passports")
                    .select("*")
                    .eq("passport_slug", passport_slug)
                    .limit(1)
                    .execute()
                )
                if resp.data:
                    return resp.data[0]
            except Exception as exc:
                logger.warning("Failed to fetch bp_passport %s: %s", passport_slug, exc)
        return self._passports.get(passport_slug)

    def list_supplier_submissions(self, audit_id: str) -> list[dict[str, Any]]:
        sb = self._client()
        if sb is not None:
            try:
                resp = (
                    sb.table("bp_supplier_submissions")
                    .select("*")
                    .eq("audit_id", audit_id)
                    .order("submitted_at", desc=True)
                    .execute()
                )
                if resp.data is not None:
                    return list(resp.data)
            except Exception as exc:
                logger.warning("Failed to list bp_supplier_submissions: %s", exc)
        return list(self._submissions.get(audit_id, []))

    def merge_fields_and_recompute(
        self,
        *,
        audit_id: str,
        updates: dict[str, str],
        source_tag: str,
        citation_label: str,
        base_url: str,
        new_status: str | None = None,
    ) -> dict[str, Any] | None:
        audit = self.get_audit_by_id(audit_id)
        if not audit:
            return None

        fields_map: dict[str, dict[str, Any]] = dict(audit.get("fields_json") or {})
        now_date = datetime.now(UTC).strftime("%Y-%m-%d")
        for key, raw_val in updates.items():
            if key not in FIELD_BY_KEY:
                continue
            val = str(raw_val or "").strip()
            if val:
                fields_map[key] = {
                    "value": val,
                    "status": "verified",
                    "citation": f"{citation_label} ({now_date})",
                    "source": source_tag,
                }

        summary = compute_readiness_summary(fields_map)
        report_url = f"{base_url.rstrip('/')}/bp/report/{audit['share_token']}" if base_url else ""
        outreach_email = generate_pre_audit_outreach_email(
            company_name=str(audit["company_name"]),
            model_name=str(audit["model_name"]),
            energy_kwh=audit.get("energy_kwh"),
            summary=summary,
            report_url=report_url,
        )
        now_iso = datetime.now(UTC).isoformat()
        resolved_status = new_status or (
            "ready" if summary["readiness_pct"] >= 90 else str(audit.get("status") or "audited")
        )
        patch = {
            "fields_json": fields_map,
            "readiness_pct": summary["readiness_pct"],
            "verified_count": summary["verified_count"],
            "factory_missing_count": summary["factory_missing_count"],
            "operator_missing_count": summary["operator_missing_count"],
            "total_mandatory_count": summary["total_mandatory_count"],
            "outreach_email_en": outreach_email,
            "status": resolved_status,
            "updated_at": now_iso,
        }

        updated_audit = {**audit, **patch}
        self._audits[audit_id] = updated_audit

        # Refresh 3-tier passport payloads
        passport_slug = str(audit["passport_slug"])
        existing_passport = self.get_passport_by_slug(passport_slug) or {}
        gtin = str(existing_passport.get("gtin") or "04260000000000")
        serial_number = str(existing_passport.get("serial_number") or "2027-0001")
        gs1_link = str(
            existing_passport.get("gs1_digital_link")
            or build_gs1_digital_link(
                base_url or self.settings.ops_desk_url,
                passport_slug=passport_slug,
                gtin=gtin,
                serial=serial_number,
            )
        )
        pub_p, legit_p, auth_p = build_three_tier_payloads(
            company_name=str(updated_audit["company_name"]),
            model_name=str(updated_audit["model_name"]),
            gtin=gtin,
            serial_number=serial_number,
            gs1_digital_link=gs1_link,
            fields_map=fields_map,
        )
        passport_patch = {
            "public_payload": pub_p,
            "legitimate_interest_payload": legit_p,
            "authorities_payload": auth_p,
            "updated_at": now_iso,
        }
        self._passports[passport_slug] = {**existing_passport, **passport_patch}

        sb = self._client()
        if sb is not None:
            try:
                sb.table("bp_audits").update(patch).eq("id", audit_id).execute()
                sb.table("bp_passports").update(passport_patch).eq(
                    "passport_slug", passport_slug
                ).execute()
            except Exception as exc:
                logger.warning("Failed to update bp_audit/bp_passport in Supabase: %s", exc)

        return updated_audit

    def record_supplier_submission(
        self,
        *,
        audit_id: str,
        supplier_company: str,
        contact_name: str,
        contact_email: str | None,
        language: str,
        submitted_fields: dict[str, str],
        notes: str | None,
        base_url: str,
    ) -> dict[str, Any] | None:
        now_iso = datetime.now(UTC).isoformat()
        clean_submitted = {
            k: str(v).strip()
            for k, v in submitted_fields.items()
            if k in FIELD_BY_KEY and str(v or "").strip()
        }
        sub_row = {
            "id": str(uuid.uuid4()),
            "audit_id": audit_id,
            "supplier_company": supplier_company.strip() or "Overseas Battery Factory",
            "contact_name": contact_name.strip() or "Factory Engineer",
            "contact_email": (contact_email or "").strip() or None,
            "language": language,
            "submitted_fields_json": clean_submitted,
            "notes": (notes or "").strip() or None,
            "submitted_at": now_iso,
        }
        self._submissions.setdefault(audit_id, []).insert(0, sub_row)

        sb = self._client()
        if sb is not None:
            try:
                sb.table("bp_supplier_submissions").insert(sub_row).execute()
            except Exception as exc:
                logger.warning("Failed to insert bp_supplier_submissions: %s", exc)

        return self.merge_fields_and_recompute(
            audit_id=audit_id,
            updates=clean_submitted,
            source_tag="supplier_portal",
            citation_label=f"Supplier Portal — {sub_row['supplier_company']} ({sub_row['contact_name']})",
            base_url=base_url,
            new_status="supplier_submitted",
        )
