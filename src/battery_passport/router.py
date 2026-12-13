"""FastAPI router for CellPass EU (Battery Passport Workbench Prototype).

Route Separation:
- `/battery-passport/*` -> Admin workbench (protected by existing Supabase Auth middleware)
- `/bp/*`               -> Public prospect/factory/customs views (no WattStack login wall,
                           zero WattStack branding, protected by unguessable tokens where needed)
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from src.battery_passport.extractor import build_demo_ective_lc300l, extract_battery_datasheet
from src.battery_passport.qr import build_gs1_digital_link, render_qr_svg
from src.battery_passport.schema import (
    DIN_DKE_SPEC_99100_FIELDS,
    build_three_tier_payloads,
    compute_readiness_summary,
)
from src.battery_passport.store import BatteryPassportStore
from src.config import Settings

BP_TEMPLATES_DIR = Path(__file__).parent / "templates"


def _request_base_url(request: Request) -> str:
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme or "https"
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{scheme}://{host}" if host else str(request.base_url).rstrip("/")


def create_battery_passport_router(
    *,
    settings: Settings,
    db_client: Any | None = None,
) -> tuple[APIRouter, BatteryPassportStore]:
    """Build the isolated CellPass EU router and its `bp_*` store."""
    store = BatteryPassportStore(settings=settings, db_client=db_client)
    templates = Jinja2Templates(directory=str(BP_TEMPLATES_DIR))
    router = APIRouter(tags=["battery-passport"])

    # ------------------------------------------------------------------
    # ADMIN WORKBENCH ROUTES (`/battery-passport/*` — Supabase Auth)
    # ------------------------------------------------------------------
    @router.get("/battery-passport", response_class=HTMLResponse)
    async def bp_workbench(request: Request) -> HTMLResponse:
        audits = store.list_audits(limit=30)
        return templates.TemplateResponse(
            request=request,
            name="workbench.html",
            context={
                "audits": audits,
                "user_email": getattr(request.state, "user_email", None),
                "gemini_configured": settings.has_gemini,
                "supabase_configured": settings.has_supabase,
                "total_schema_fields": len(DIN_DKE_SPEC_99100_FIELDS),
            },
        )

    @router.post("/battery-passport/audits/demo")
    async def bp_create_demo_audit(request: Request) -> RedirectResponse:
        demo = build_demo_ective_lc300l()
        audit = store.create_audit(
            company_name=demo["company_name"],
            country_code=demo["country_code"],
            model_name=demo["model_name"],
            battery_category=demo["battery_category"],
            energy_kwh=demo["energy_kwh"],
            source_filename=demo["source_filename"],
            fields_map=demo["fields"],
            base_url=_request_base_url(request),
            created_by_email=getattr(request.state, "user_email", None),
        )
        return RedirectResponse(url=f"/battery-passport/audits/{audit['id']}", status_code=303)

    @router.post("/battery-passport/audits")
    async def bp_create_audit(
        request: Request,
        company_name: str = Form(...),
        model_name: str = Form(...),
        country_code: str = Form("DE"),
        battery_category: str = Form("industrial_gt_2kwh"),
        pasted_text: str = Form(""),
        pdf_file: UploadFile | None = File(default=None),
    ) -> RedirectResponse:
        pdf_bytes: bytes | None = None
        source_filename: str | None = None
        if pdf_file is not None and pdf_file.filename:
            raw = await pdf_file.read()
            if raw:
                if len(raw) > 15 * 1024 * 1024:
                    raise HTTPException(status_code=413, detail="PDF file exceeds 15 MB limit.")
                pdf_bytes = raw
                source_filename = Path(pdf_file.filename).name

        if not pdf_bytes and not pasted_text.strip():
            raise HTTPException(
                status_code=400,
                detail="Upload a battery datasheet PDF or paste datasheet text to run an audit.",
            )

        fields_map, energy_kwh, _engine = extract_battery_datasheet(
            company_name=company_name,
            model_name=model_name,
            pdf_bytes=pdf_bytes,
            raw_text=pasted_text,
            source_filename=source_filename or "Pasted Datasheet Text",
            settings=settings,
        )
        audit = store.create_audit(
            company_name=company_name,
            country_code=country_code,
            model_name=model_name,
            battery_category=battery_category,
            energy_kwh=energy_kwh,
            source_filename=source_filename or "Pasted Datasheet Text",
            fields_map=fields_map,
            base_url=_request_base_url(request),
            created_by_email=getattr(request.state, "user_email", None),
        )
        return RedirectResponse(url=f"/battery-passport/audits/{audit['id']}", status_code=303)

    @router.get("/battery-passport/audits/{audit_id}", response_class=HTMLResponse)
    async def bp_audit_detail(request: Request, audit_id: str, saved: int = 0) -> HTMLResponse:
        audit = store.get_audit_by_id(audit_id)
        if not audit:
            raise HTTPException(status_code=404, detail="Battery Passport audit not found.")

        base_url = _request_base_url(request)
        summary = compute_readiness_summary(audit.get("fields_json") or {})
        submissions = store.list_supplier_submissions(audit_id)
        passport = store.get_passport_by_slug(audit["passport_slug"]) or {}
        gtin = str(passport.get("gtin") or "04260000000000")
        serial = str(passport.get("serial_number") or "2027-0001")
        gs1_link = build_gs1_digital_link(
            base_url,
            passport_slug=audit["passport_slug"],
            gtin=gtin,
            serial=serial,
        )
        qr_svg = render_qr_svg(gs1_link, scale=4, border=4)

        return templates.TemplateResponse(
            request=request,
            name="audit_detail.html",
            context={
                "audit": audit,
                "summary": summary,
                "submissions": submissions,
                "qr_svg": qr_svg,
                "gs1_link": gs1_link,
                "report_url": f"{base_url}/bp/report/{audit['share_token']}",
                "supplier_url_zh": f"{base_url}/bp/supplier/{audit['supplier_token']}?lang=zh",
                "supplier_url_en": f"{base_url}/bp/supplier/{audit['supplier_token']}?lang=en",
                "passport_url": f"{base_url}/bp/p/{audit['passport_slug']}",
                "api_url": f"{base_url}/bp/api/p/{audit['passport_slug']}",
                "saved": bool(saved),
                "user_email": getattr(request.state, "user_email", None),
            },
        )

    @router.post("/battery-passport/audits/{audit_id}/fields")
    async def bp_update_audit_fields(request: Request, audit_id: str) -> RedirectResponse:
        form = await request.form()
        updates = {
            k.removeprefix("field_"): str(v)
            for k, v in form.items()
            if k.startswith("field_") and str(v).strip()
        }
        updated = store.merge_fields_and_recompute(
            audit_id=audit_id,
            updates=updates,
            source_tag="admin_override",
            citation_label="Operator Verified Entry",
            base_url=_request_base_url(request),
        )
        if not updated:
            raise HTTPException(status_code=404, detail="Battery Passport audit not found.")
        return RedirectResponse(url=f"/battery-passport/audits/{audit_id}?saved=1", status_code=303)

    @router.post("/battery-passport/audits/{audit_id}/serials", response_class=HTMLResponse)
    async def bp_generate_serial_sheet(
        request: Request,
        audit_id: str,
        gtin: str = Form("04260000000000"),
        serial_prefix: str = Form("PACK-2027-"),
        start_num: int = Form(1),
        batch_count: int = Form(8),
    ) -> HTMLResponse:
        audit = store.get_audit_by_id(audit_id)
        if not audit:
            raise HTTPException(status_code=404, detail="Battery Passport audit not found.")

        count = max(1, min(batch_count, 48))
        base_url = _request_base_url(request)
        labels: list[dict[str, str]] = []
        for idx in range(start_num, start_num + count):
            serial = f"{serial_prefix}{idx:04d}"
            link = build_gs1_digital_link(
                base_url,
                passport_slug=audit["passport_slug"],
                gtin=gtin,
                serial=serial,
            )
            labels.append(
                {
                    "serial": serial,
                    "gtin": gtin,
                    "link": link,
                    "qr_svg": render_qr_svg(link, scale=3, border=4),
                }
            )

        return templates.TemplateResponse(
            request=request,
            name="qr_sheet.html",
            context={
                "audit": audit,
                "labels": labels,
                "gtin": gtin,
            },
        )

    # ------------------------------------------------------------------
    # PUBLIC PROSPECT / FACTORY / CUSTOMS ROUTES (`/bp/*` — No Login)
    # ------------------------------------------------------------------
    @router.get("/bp/report/{share_token}", response_class=HTMLResponse)
    async def bp_public_gap_report(request: Request, share_token: str) -> HTMLResponse:
        audit = store.get_audit_by_share_token(share_token)
        if not audit:
            raise HTTPException(status_code=404, detail="Audit report not found.")
        summary = compute_readiness_summary(audit.get("fields_json") or {})
        base_url = _request_base_url(request)
        passport_url = f"{base_url}/bp/p/{audit['passport_slug']}"
        return templates.TemplateResponse(
            request=request,
            name="report_print.html",
            context={
                "audit": audit,
                "summary": summary,
                "passport_url": passport_url,
                "qr_svg": render_qr_svg(passport_url, scale=3, border=4),
            },
        )

    @router.get("/bp/supplier/{supplier_token}", response_class=HTMLResponse)
    async def bp_supplier_portal_get(
        request: Request,
        supplier_token: str,
        lang: str = "zh",
        submitted: int = 0,
    ) -> HTMLResponse:
        audit = store.get_audit_by_supplier_token(supplier_token)
        if not audit:
            raise HTTPException(status_code=404, detail="Supplier link invalid or expired.")
        fields_map = audit.get("fields_json") or {}
        missing_factory = [
            f
            for f in DIN_DKE_SPEC_99100_FIELDS
            if f.owner == "factory" and not str((fields_map.get(f.key) or {}).get("value") or "").strip()
        ]
        all_factory = [
            {
                "spec": f,
                "value": str((fields_map.get(f.key) or {}).get("value") or ""),
            }
            for f in DIN_DKE_SPEC_99100_FIELDS
            if f.owner == "factory"
        ]
        summary = compute_readiness_summary(fields_map)
        return templates.TemplateResponse(
            request=request,
            name="supplier_portal.html",
            context={
                "audit": audit,
                "summary": summary,
                "missing_factory": missing_factory,
                "all_factory": all_factory,
                "lang": "en" if lang.lower() == "en" else "zh",
                "submitted": bool(submitted),
                "supplier_token": supplier_token,
            },
        )

    @router.post("/bp/supplier/{supplier_token}")
    async def bp_supplier_portal_post(request: Request, supplier_token: str) -> RedirectResponse:
        audit = store.get_audit_by_supplier_token(supplier_token)
        if not audit:
            raise HTTPException(status_code=404, detail="Supplier link invalid or expired.")
        form = await request.form()
        lang = str(form.get("lang") or "zh")
        submitted_fields = {
            k.removeprefix("field_"): str(v)
            for k, v in form.items()
            if k.startswith("field_") and str(v).strip()
        }
        store.record_supplier_submission(
            audit_id=audit["id"],
            supplier_company=str(form.get("supplier_company") or ""),
            contact_name=str(form.get("contact_name") or ""),
            contact_email=str(form.get("contact_email") or ""),
            language=lang,
            submitted_fields=submitted_fields,
            notes=str(form.get("notes") or ""),
            base_url=_request_base_url(request),
        )
        return RedirectResponse(
            url=f"/bp/supplier/{supplier_token}?lang={lang}&submitted=1",
            status_code=303,
        )

    def _render_passport_view(
        request: Request,
        *,
        passport_slug: str,
        gtin: str | None = None,
        serial: str | None = None,
    ) -> HTMLResponse:
        audit = store.get_audit_by_passport_slug(passport_slug)
        if not audit:
            raise HTTPException(status_code=404, detail="Battery Passport not found.")
        passport = store.get_passport_by_slug(passport_slug) or {}
        resolved_gtin = gtin or str(passport.get("gtin") or "04260000000000")
        resolved_serial = serial or str(passport.get("serial_number") or "2027-0001")
        base_url = _request_base_url(request)
        gs1_link = build_gs1_digital_link(
            base_url,
            passport_slug=passport_slug,
            gtin=resolved_gtin,
            serial=resolved_serial,
        )
        pub_p, legit_p, auth_p = build_three_tier_payloads(
            company_name=str(audit["company_name"]),
            model_name=str(audit["model_name"]),
            gtin=resolved_gtin,
            serial_number=resolved_serial,
            gs1_digital_link=gs1_link,
            fields_map=audit.get("fields_json") or {},
        )
        summary = compute_readiness_summary(audit.get("fields_json") or {})
        return templates.TemplateResponse(
            request=request,
            name="passport_public.html",
            context={
                "audit": audit,
                "summary": summary,
                "gtin": resolved_gtin,
                "serial": resolved_serial,
                "gs1_link": gs1_link,
                "qr_svg": render_qr_svg(gs1_link, scale=4, border=4),
                "public_attrs": pub_p["attributes"],
                "legit_attrs": legit_p["attributes"],
                "auth_attrs": auth_p["attributes"],
                "api_url": f"{base_url}/bp/api/p/{passport_slug}",
            },
        )

    @router.get("/bp/p/{passport_slug}", response_class=HTMLResponse)
    async def bp_public_passport(request: Request, passport_slug: str) -> HTMLResponse:
        return _render_passport_view(request, passport_slug=passport_slug)

    @router.get("/bp/p/{passport_slug}/01/{gtin}/21/{serial}", response_class=HTMLResponse)
    async def bp_public_passport_gs1(
        request: Request, passport_slug: str, gtin: str, serial: str
    ) -> HTMLResponse:
        return _render_passport_view(
            request, passport_slug=passport_slug, gtin=gtin, serial=serial
        )

    @router.get("/bp/api/p/{passport_slug}", response_class=JSONResponse)
    async def bp_passport_jsonld_api(
        request: Request,
        passport_slug: str,
        tier: str = "public",
    ) -> JSONResponse:
        audit = store.get_audit_by_passport_slug(passport_slug)
        if not audit:
            raise HTTPException(status_code=404, detail="Battery Passport not found.")
        passport = store.get_passport_by_slug(passport_slug) or {}
        gtin = str(passport.get("gtin") or "04260000000000")
        serial = str(passport.get("serial_number") or "2027-0001")
        gs1_link = build_gs1_digital_link(
            _request_base_url(request),
            passport_slug=passport_slug,
            gtin=gtin,
            serial=serial,
        )
        pub_p, legit_p, auth_p = build_three_tier_payloads(
            company_name=str(audit["company_name"]),
            model_name=str(audit["model_name"]),
            gtin=gtin,
            serial_number=serial,
            gs1_digital_link=gs1_link,
            fields_map=audit.get("fields_json") or {},
        )
        selected = (request.headers.get("x-dpp-access-tier") or tier or "public").strip().lower()
        if selected == "authorities":
            payload = {
                **auth_p,
                "includedTiers": ["public", "legitimate_interest", "authorities"],
                "publicAttributes": pub_p["attributes"],
                "legitimateInterestAttributes": legit_p["attributes"],
            }
        elif selected == "legitimate_interest":
            payload = {
                **legit_p,
                "includedTiers": ["public", "legitimate_interest"],
                "publicAttributes": pub_p["attributes"],
            }
        else:
            payload = pub_p
        return JSONResponse(content=payload, media_type="application/ld+json")

    return router, store
