"""Tests for the isolated CellPass EU Battery Passport prototype (`bp_*` tables & `/battery-passport`)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from src.battery_passport.extractor import extract_with_heuristics
from src.battery_passport.qr import build_gs1_digital_link, render_qr_svg
from src.battery_passport.schema import DIN_DKE_SPEC_99100_FIELDS, compute_readiness_summary
from src.config import Settings
from src.dashboard.app import create_dashboard_app


def _dev_settings() -> Settings:
    return Settings(
        wattstack_env="development",
        dashboard_auth_enabled=False,
        dashboard_admin_emails="",
        supabase_url="",
        supabase_service_role_key="",
        gemini_api_key="",
        playbook_scheduler_enabled=False,
    )


def _prod_auth_settings() -> Settings:
    return Settings(
        wattstack_env="production",
        dashboard_auth_enabled=True,
        dashboard_admin_emails="founder@example.com",
        supabase_url="",
        supabase_service_role_key="",
        gemini_api_key="",
        playbook_scheduler_enabled=False,
    )


def test_migration_uses_strict_bp_table_prefix() -> None:
    sql_path = Path("supabase/migrations/002_battery_passport.sql")
    assert sql_path.exists()
    sql = sql_path.read_text(encoding="utf-8")
    assert "public.bp_audits" in sql
    assert "public.bp_supplier_submissions" in sql
    assert "public.bp_passports" in sql
    # Ensure zero collision with WattStack tables
    for ws_table in ("raw_signals", "scored_events", "published_issues", "scraper_runs"):
        assert ws_table not in sql


def test_qr_svg_and_gs1_digital_link() -> None:
    link = build_gs1_digital_link(
        "https://cellpass.eu",
        passport_slug="ective-lc300l-abc123",
        gtin="4260000123456",
        serial="SN-2027-0001",
    )
    assert link == "https://cellpass.eu/bp/p/ective-lc300l-abc123/01/04260000123456/21/SN-2027-0001"
    svg = render_qr_svg(link, scale=3, border=4)
    assert svg.startswith("<svg ")
    assert "</svg>" in svg
    assert "<path " in svg


def test_heuristic_datasheet_extraction_and_readiness() -> None:
    sample_text = (
        "MG LFP Battery 25.6V 230Ah 5.88 kWh LiFePO4. Weight: 44.5 kg. "
        "Max continuous discharge 200 A. Expected lifetime: 5000 cycles. "
        "Certifications: CE, UN38.3, IEC 62619. Smart BMS CAN-Bus. 5 years warranty."
    )
    fields, energy_kwh = extract_with_heuristics(
        raw_text=sample_text,
        company_name="MG Energy Systems B.V.",
        model_name="MG LFP 24V 230Ah",
    )
    assert energy_kwh == 5.88
    assert "LiFePO4" in fields["battery_chemistry"]["value"]
    assert "25.6" in fields["nominal_voltage_v"]["value"]
    assert "230" in fields["rated_capacity_ah"]["value"]

    summary = compute_readiness_summary(fields)
    assert summary["total_mandatory_count"] == len(DIN_DKE_SPEC_99100_FIELDS)
    assert summary["verified_count"] >= 10
    assert summary["factory_missing_count"] > 0


def test_end_to_end_demo_audit_supplier_portal_and_three_tier_passport() -> None:
    app = create_dashboard_app(settings=_dev_settings())
    client = TestClient(app)

    # 1. Workbench renders with distinct CellPass EU branding
    resp = client.get("/battery-passport")
    assert resp.status_code == 200
    assert "CellPass EU" in resp.text
    assert "DIN DKE SPEC 99100" in resp.text

    # 2. Load 1-click ECTIVE LC 300L Demo audit
    demo_resp = client.post("/battery-passport/audits/demo", follow_redirects=False)
    assert demo_resp.status_code == 303
    audit_path = demo_resp.headers["location"]
    assert audit_path.startswith("/battery-passport/audits/")
    audit_id = audit_path.rsplit("/", 1)[-1]

    detail_resp = client.get(audit_path)
    assert detail_resp.status_code == 200
    assert "ECTIVE LC 300L" in detail_resp.text
    assert "<svg " in detail_resp.text

    audit = app.state.bp_store.get_audit_by_id(audit_id)
    assert audit is not None
    initial_pct = audit["readiness_pct"]

    # 3. Public 1-page printable gap report has zero WattStack branding
    report_resp = client.get(f"/bp/report/{audit['share_token']}")
    assert report_resp.status_code == 200
    assert "ECTIVE LC 300L" in report_resp.text
    assert "WattStack" not in report_resp.text
    assert "Megawatt Brief" not in report_resp.text

    # 4. Bilingual EN/中文 supplier portal loads and updates audit readiness live
    zh_resp = client.get(f"/bp/supplier/{audit['supplier_token']}?lang=zh")
    assert zh_resp.status_code == 200
    assert "欧盟电池护照补充数据表" in zh_resp.text
    assert "WattStack" not in zh_resp.text

    submit_resp = client.post(
        f"/bp/supplier/{audit['supplier_token']}",
        data={
            "lang": "zh",
            "supplier_company": "Shenzhen PowerPack Co., Ltd.",
            "contact_name": "Wei Zhang",
            "contact_email": "wei@powerpack.cn",
            "field_manufacturing_place": "Shenzhen, Guangdong, China",
            "field_manufacturing_date": "2027-01",
            "field_cell_manufacturer_identity": "EVE Energy Co., Ltd. — LF304",
            "field_recycled_content_lithium_pct": "0%",
            "field_recycled_content_cobalt_nickel_pct": "Co: 0% (LFP), Ni: 0% (LFP)",
            "field_round_trip_energy_efficiency_pct": "95.2%",
            "field_internal_resistance_mohm": "12 mOhm @ 50% SoC",
            "field_dismantling_manual_ref": "Screwed ABS housing, M6 bolts — Rev 2.0",
        },
        follow_redirects=False,
    )
    assert submit_resp.status_code == 303

    updated = app.state.bp_store.get_audit_by_id(audit_id)
    assert updated is not None
    assert updated["readiness_pct"] > initial_pct
    assert updated["status"] == "supplier_submitted"
    assert len(app.state.bp_store.list_supplier_submissions(audit_id)) == 1

    # 5. Live 3-tier Battery Passport HTML + JSON-LD API reflect submitted supplier values
    pub_html = client.get(f"/bp/p/{audit['passport_slug']}")
    assert pub_html.status_code == 200
    assert "Shenzhen, Guangdong, China" in pub_html.text
    assert "WattStack" not in pub_html.text

    api_pub = client.get(f"/bp/api/p/{audit['passport_slug']}?tier=public")
    assert api_pub.status_code == 200
    pub_json = api_pub.json()
    assert pub_json["accessTier"] == "public"
    assert pub_json["attributes"]["manufacturing_place"]["value"] == "Shenzhen, Guangdong, China"
    assert "cell_manufacturer_identity" not in pub_json["attributes"]

    api_auth = client.get(f"/bp/api/p/{audit['passport_slug']}?tier=authorities")
    assert api_auth.status_code == 200
    auth_json = api_auth.json()
    assert auth_json["accessTier"] == "authorities"
    assert auth_json["attributes"]["cell_manufacturer_identity"]["value"] == "EVE Energy Co., Ltd. — LF304"

    # 6. Batch serialized GS1 QR label sheet renders requested count
    sheet_resp = client.post(
        f"/battery-passport/audits/{audit_id}/serials",
        data={
            "gtin": "04260000123456",
            "serial_prefix": "LC300-2027-",
            "start_num": "1",
            "batch_count": "6",
        },
    )
    assert sheet_resp.status_code == 200
    assert "LC300-2027-0001" in sheet_resp.text
    assert "LC300-2027-0006" in sheet_resp.text


def test_upload_pdf_and_auth_boundary_isolation() -> None:
    # Create audit in dev store first, then verify production auth boundary
    app = create_dashboard_app(settings=_prod_auth_settings())
    client = TestClient(app)

    # Admin workbench MUST be locked behind Supabase Auth
    admin_resp = client.get("/battery-passport", follow_redirects=False)
    assert admin_resp.status_code == 303
    assert admin_resp.headers["location"] == "/login"

    # Seed an audit directly in store to verify public `/bp/*` routes bypass login
    seeded = app.state.bp_store.create_audit(
        company_name="wattery s.r.o.",
        country_code="CZ",
        model_name="Wattery 51.2V 16 kWh EVE",
        battery_category="industrial_gt_2kwh",
        energy_kwh=16.0,
        source_filename="wattery_16kwh.pdf",
        fields_map={"battery_chemistry": {"value": "LiFePO4", "status": "verified", "citation": "p. 1"}},
        base_url="https://cellpass.eu",
    )

    assert client.get(f"/bp/report/{seeded['share_token']}").status_code == 200
    assert client.get(f"/bp/supplier/{seeded['supplier_token']}?lang=zh").status_code == 200
    assert client.get(f"/bp/p/{seeded['passport_slug']}").status_code == 200
    assert client.get(f"/bp/api/p/{seeded['passport_slug']}").status_code == 200

    # Also test PDF file upload path in dev mode
    dev_app = create_dashboard_app(settings=_dev_settings())
    dev_client = TestClient(dev_app)
    fake_pdf = b"%PDF-1.4\n51.2V 100Ah 5.12 kWh LiFePO4 46 kg 6000 cycles UN38.3 IEC 62619 CE 5 years warranty\n%%EOF"
    upload_resp = dev_client.post(
        "/battery-passport/audits",
        data={
            "company_name": "mivvyENERGY",
            "model_name": "AkuBox 51.2V 100Ah",
            "country_code": "CZ",
            "battery_category": "industrial_gt_2kwh",
            "pasted_text": "",
        },
        files={"pdf_file": ("akubox_5kwh.pdf", fake_pdf, "application/pdf")},
        follow_redirects=False,
    )
    assert upload_resp.status_code == 303
    created_id = upload_resp.headers["location"].rsplit("/", 1)[-1]
    created = dev_app.state.bp_store.get_audit_by_id(created_id)
    assert created is not None
    assert created["energy_kwh"] == 5.12
