"""DIN DKE SPEC 99100 / Regulation (EU) 2023/1542 Annex XIII Battery Passport Schema.

Defines the 7 official clusters, bilingual (EN / 中文) supplier labels, 3-tier RBAC
access levels (`public`, `legitimate_interest`, `authorities`), and readiness scoring.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

AccessTier = Literal["public", "legitimate_interest", "authorities"]
FieldOwner = Literal["datasheet", "factory", "operator"]
FieldStatus = Literal["verified", "missing", "inferred"]
BatteryCategory = Literal["industrial_gt_2kwh", "lmt", "ev"]


@dataclass(frozen=True)
class PassportFieldSpec:
    key: str
    cluster_id: int
    cluster_name: str
    label_en: str
    label_zh: str
    hint_zh: str
    access_tier: AccessTier
    owner: FieldOwner
    mandatory: bool = True
    unit: str = ""
    placeholder: str = ""


# Curated core mandatory checklist mapped directly to DIN DKE SPEC 99100 clusters 1–7
# (focused on >2 kWh Industrial / BESS / Marine / Camper & LMT packs for Feb 18, 2027).
DIN_DKE_SPEC_99100_FIELDS: tuple[PassportFieldSpec, ...] = (
    # Cluster 1: Markings & Product Identification
    PassportFieldSpec(
        key="battery_identifier_upi",
        cluster_id=1,
        cluster_name="1. Identification & Markings",
        label_en="Unique Battery Identifier (UPI / GS1 Digital Link)",
        label_zh="电池唯一标识符 (UPI / GS1 数字链接)",
        hint_zh="由欧盟进口商通过欧盟中央注册表分配",
        access_tier="public",
        owner="operator",
        placeholder="urn:eu:dpp:batt:2027:0001",
    ),
    PassportFieldSpec(
        key="manufacturer_name",
        cluster_id=1,
        cluster_name="1. Identification & Markings",
        label_en="Economic Operator / Importer Legal Name",
        label_zh="欧盟责任主体 / 进口商法定名称",
        hint_zh="欧盟市场投放方（进口商）的正式公司全称",
        access_tier="public",
        owner="operator",
        placeholder="batterium GmbH",
    ),
    PassportFieldSpec(
        key="manufacturer_eori_id",
        cluster_id=1,
        cluster_name="1. Identification & Markings",
        label_en="Economic Operator ID (EORI / QSeal Registry ID)",
        label_zh="欧盟经营者识别号 (EORI / QSeal 注册号)",
        hint_zh="需通过欧盟合格电子印章 QSeal 完成注册验证",
        access_tier="public",
        owner="operator",
        placeholder="DE1234567890",
    ),
    PassportFieldSpec(
        key="manufacturing_place",
        cluster_id=1,
        cluster_name="1. Identification & Markings",
        label_en="Manufacturing Facility Location (City, Country)",
        label_zh="电池模组/电芯生产工厂地点（城市、国家）",
        hint_zh="请填写实际组装工厂的城市和国家，例如：Shenzhen, China",
        access_tier="public",
        owner="factory",
        placeholder="Shenzhen, Guangdong, China",
    ),
    PassportFieldSpec(
        key="manufacturing_date",
        cluster_id=1,
        cluster_name="1. Identification & Markings",
        label_en="Manufacturing Date / Batch Code",
        label_zh="生产日期 / 生产批次号",
        hint_zh="格式 YYYY-MM，例如 2027-01",
        access_tier="public",
        owner="factory",
        placeholder="2027-01",
    ),
    PassportFieldSpec(
        key="battery_category",
        cluster_id=1,
        cluster_name="1. Identification & Markings",
        label_en="EU Battery Category (Industrial >2 kWh / LMT / EV)",
        label_zh="欧盟电池类别（工业电池 >2 kWh / 轻型交通工具 / 电动汽车）",
        hint_zh="超过 2 kWh 的储能/房车/船用电池属于工业电池 (>2 kWh)",
        access_tier="public",
        owner="datasheet",
        placeholder="Industrial Battery (>2 kWh)",
    ),
    PassportFieldSpec(
        key="battery_mass_kg",
        cluster_id=1,
        cluster_name="1. Identification & Markings",
        label_en="Battery Mass (Net Weight)",
        label_zh="电池净重",
        hint_zh="单位：kg（千克）",
        access_tier="public",
        owner="datasheet",
        unit="kg",
        placeholder="31.5",
    ),
    PassportFieldSpec(
        key="battery_status",
        cluster_id=1,
        cluster_name="1. Identification & Markings",
        label_en="Battery Lifecycle Status (Original / Repurposed / Remanufactured)",
        label_zh="电池生命周期状态（全新 / 梯次利用 / 再制造）",
        hint_zh="出厂新电池填写 Original",
        access_tier="public",
        owner="operator",
        placeholder="Original",
    ),
    # Cluster 2: Conformity, Symbols & Documentation
    PassportFieldSpec(
        key="eu_declaration_of_conformity_ref",
        cluster_id=2,
        cluster_name="2. Conformity & Certifications",
        label_en="EU Declaration of Conformity (DoC) Document Link / ID",
        label_zh="欧盟符合性声明 (EU DoC) 编号或文档",
        hint_zh="依据欧盟电池法规 (EU) 2023/1542 签署的 DoC 文件编号",
        access_tier="public",
        owner="operator",
        placeholder="DoC-2027-LC300L",
    ),
    PassportFieldSpec(
        key="un38_3_test_summary_ref",
        cluster_id=2,
        cluster_name="2. Conformity & Certifications",
        label_en="UN38.3 Transport Test Summary Report Reference",
        label_zh="UN38.3 运输安全测试摘要报告编号",
        hint_zh="请填写测试实验室名称及 UN38.3 报告编号（仅监管机构可见）",
        access_tier="authorities",
        owner="factory",
        placeholder="SGS-UN38.3-2026-88412",
    ),
    PassportFieldSpec(
        key="iec_62619_safety_cert_ref",
        cluster_id=2,
        cluster_name="2. Conformity & Certifications",
        label_en="IEC 62619 / Stationary & Industrial Safety Test Report",
        label_zh="IEC 62619 工业锂电池安全认证报告编号",
        hint_zh="请填写 IEC 62619 或 EN 62619 测试报告编号（仅监管机构可见）",
        access_tier="authorities",
        owner="factory",
        placeholder="TUV-IEC62619-2026-4410",
    ),
    PassportFieldSpec(
        key="ce_and_collection_symbols",
        cluster_id=2,
        cluster_name="2. Conformity & Certifications",
        label_en="CE Marking & Separate Collection (Crossed-Out Bin) Compliance",
        label_zh="CE 标志及分类回收（带叉垃圾桶）标识合规",
        hint_zh="确认外壳标签已印制 CE 与欧盟分类回收标志",
        access_tier="public",
        owner="operator",
        placeholder="Verified — CE + WEEE/2023/1542",
    ),
    # Cluster 3: Carbon Footprint (CO2 Balance)
    PassportFieldSpec(
        key="carbon_footprint_total",
        cluster_id=3,
        cluster_name="3. Carbon Footprint (CO2)",
        label_en="Lifecycle Carbon Footprint (kg CO2e per kWh total energy)",
        label_zh="全生命周期碳足迹 (kg CO2e / kWh)",
        hint_zh="如已有电芯/模组 LCA 碳足迹报告，请填写总数值（如无请填 Pending LCA）",
        access_tier="public",
        owner="factory",
        unit="kg CO2e/kWh",
        placeholder="68.4",
    ),
    PassportFieldSpec(
        key="carbon_footprint_performance_class",
        cluster_id=3,
        cluster_name="3. Carbon Footprint (CO2)",
        label_en="EU Carbon Footprint Performance Class (A–E)",
        label_zh="欧盟碳足迹性能等级 (A–E)",
        hint_zh="待欧盟实施法案正式生效后分级，当前可标注 Provisional",
        access_tier="public",
        owner="operator",
        placeholder="Class B (Provisional)",
    ),
    PassportFieldSpec(
        key="carbon_footprint_study_url",
        cluster_id=3,
        cluster_name="3. Carbon Footprint (CO2)",
        label_en="Public Carbon Footprint Study Summary URL",
        label_zh="碳足迹核算报告公开摘要链接",
        hint_zh="由欧盟进口商托管于合规门户",
        access_tier="public",
        owner="operator",
        placeholder="https://pass.cellpass.eu/docs/lca-summary",
    ),
    # Cluster 4: Supply Chain Due Diligence (Art. 48 — Aug 2027 prep)
    PassportFieldSpec(
        key="due_diligence_report_ref",
        cluster_id=4,
        cluster_name="4. Supply Chain Due Diligence",
        label_en="Battery Raw-Material Due Diligence Report (Art. 48)",
        label_zh="电池原材料供应链尽职调查报告（第48条）",
        hint_zh="锂/钴/镍/石墨供应链合规声明（2027年8月起强制执行）",
        access_tier="public",
        owner="operator",
        placeholder="DD-Report-2027-Q2",
    ),
    PassportFieldSpec(
        key="cell_manufacturer_identity",
        cluster_id=4,
        cluster_name="4. Supply Chain Due Diligence",
        label_en="Primary Cell Manufacturer & Cell Model (e.g., EVE LF280K / CATL)",
        label_zh="电芯品牌与具体型号（如 EVE LF280K / CATL）",
        hint_zh="请填写电池包内部使用的电芯厂家全称及电芯规格型号",
        access_tier="authorities",
        owner="factory",
        placeholder="EVE Energy Co., Ltd. — LF304 Prismatic",
    ),
    # Cluster 5: Battery Materials & Composition
    PassportFieldSpec(
        key="battery_chemistry",
        cluster_id=5,
        cluster_name="5. Materials & Composition",
        label_en="Battery Chemistry (Cathode / Anode / Electrolyte)",
        label_zh="电池化学体系（正极 / 负极 / 电解液）",
        hint_zh="例如：LiFePO4 (LFP) / Graphite / Organic Carbonate Electrolyte",
        access_tier="public",
        owner="datasheet",
        placeholder="LiFePO4 (LFP) / Graphite",
    ),
    PassportFieldSpec(
        key="critical_raw_materials",
        cluster_id=5,
        cluster_name="5. Materials & Composition",
        label_en="Critical Raw Materials Present (>0.1% w/w)",
        label_zh="关键原材料清单（重量占比 >0.1%）",
        hint_zh="如 Lithium (Li), Natural Graphite, Copper, Aluminium, Phosphorus",
        access_tier="public",
        owner="factory",
        placeholder="Lithium, Graphite, Copper, Aluminium, Phosphate",
    ),
    PassportFieldSpec(
        key="hazardous_substances_list",
        cluster_id=5,
        cluster_name="5. Materials & Composition",
        label_en="Hazardous Substances (other than Hg, Cd, Pb) & CAS Numbers",
        label_zh="有害物质清单及 CAS 号（除汞/镉/铅外）",
        hint_zh="请参考电芯 MSDS 填写电解液溶剂及锂盐 CAS 号（如 LiPF6: 21324-40-3）",
        access_tier="public",
        owner="factory",
        placeholder="LiPF6 (CAS 21324-40-3), EC (CAS 96-49-1), DMC (CAS 616-38-6)",
    ),
    PassportFieldSpec(
        key="recycled_content_lithium_pct",
        cluster_id=5,
        cluster_name="5. Materials & Composition",
        label_en="Recycled Lithium Share (% of active material)",
        label_zh="再生锂含量比例 (%)",
        hint_zh="电芯中来自回收料的锂占比；若为原生材料请填 0%",
        access_tier="public",
        owner="factory",
        unit="%",
        placeholder="0%",
    ),
    PassportFieldSpec(
        key="recycled_content_cobalt_nickel_pct",
        cluster_id=5,
        cluster_name="5. Materials & Composition",
        label_en="Recycled Cobalt & Nickel Shares (% — 0% / N/A for pure LFP)",
        label_zh="再生钴与再生镍比例（纯磷酸铁锂 LFP 请注明 0% / 不含钴镍）",
        hint_zh="磷酸铁锂电芯不含钴/镍，请确认并填写 Co: 0% (N/A), Ni: 0% (N/A)",
        access_tier="public",
        owner="factory",
        unit="%",
        placeholder="Co: 0% (LFP cobalt-free), Ni: 0% (LFP nickel-free)",
    ),
    # Cluster 6: Circular Economy & Resource Efficiency
    PassportFieldSpec(
        key="dismantling_manual_ref",
        cluster_id=6,
        cluster_name="6. Circular Economy & Dismantling",
        label_en="Disassembly & Dismantling Instructions (Exploded Diagram)",
        label_zh="电池拆解指南与爆炸结构图（供维修商与回收商使用）",
        hint_zh="请提供外壳开启步骤、紧固件类型、模组拆解顺序及文档名称/链接（仅授权维修/回收商可见）",
        access_tier="legitimate_interest",
        owner="factory",
        placeholder="Screwed ABS/Metal case, M6 hex bolts, 4S prismatic layout — Manual Rev 2.1",
    ),
    PassportFieldSpec(
        key="spare_parts_sources",
        cluster_id=6,
        cluster_name="6. Circular Economy & Dismantling",
        label_en="Spare Parts & BMS Replacement Contact / Part Numbers",
        label_zh="可更换备件（BMS/保护板/继电器）型号及采购渠道",
        hint_zh="列出 BMS 型号及欧盟售后备件供应联系信息（仅授权维修商可见）",
        access_tier="legitimate_interest",
        owner="factory",
        placeholder="Smart-BMS-200A-4S (Part #BMS-300L-V3) via EU service desk",
    ),
    PassportFieldSpec(
        key="extinguishing_agent_safety",
        cluster_id=6,
        cluster_name="6. Circular Economy & Dismantling",
        label_en="Extinguishing Agent & Thermal Safety Instructions",
        label_zh="灭火介质及热失控安全应急说明",
        hint_zh="例如：大量水降温、D类/干粉灭火剂、二氧化碳灭火器",
        access_tier="public",
        owner="factory",
        placeholder="Copious water cooling, CO2, dry chemical (Class D/F-500)",
    ),
    PassportFieldSpec(
        key="end_of_life_collection_info",
        cluster_id=6,
        cluster_name="6. Circular Economy & Dismantling",
        label_en="EU End-of-Life Collection & EPR Producer Registration Info",
        label_zh="欧盟废旧电池回收渠道及 EPR 生产者注册号",
        hint_zh="例如德国 stiftung ear BattG 注册号或国家回收体系",
        access_tier="public",
        owner="operator",
        placeholder="DE BattG / stiftung ear Reg.-Nr. pending",
    ),
    # Cluster 7: Performance & Durability
    PassportFieldSpec(
        key="nominal_voltage_v",
        cluster_id=7,
        cluster_name="7. Performance & Durability",
        label_en="Nominal Voltage (and Min/Max Operating Voltage)",
        label_zh="标称电压（及工作电压范围）",
        hint_zh="单位：V，例如 12.8 V (10.0–14.6 V)",
        access_tier="public",
        owner="datasheet",
        unit="V",
        placeholder="12.8 V",
    ),
    PassportFieldSpec(
        key="rated_capacity_ah",
        cluster_id=7,
        cluster_name="7. Performance & Durability",
        label_en="Rated Capacity",
        label_zh="额定容量",
        hint_zh="单位：Ah",
        access_tier="public",
        owner="datasheet",
        unit="Ah",
        placeholder="300 Ah",
    ),
    PassportFieldSpec(
        key="certified_usable_energy_kwh",
        cluster_id=7,
        cluster_name="7. Performance & Durability",
        label_en="Certified Usable Battery Energy (>2 kWh Trigger)",
        label_zh="标称可用能量 (>2 kWh 法规门槛)",
        hint_zh="单位：kWh（例如 3.84 kWh）",
        access_tier="public",
        owner="datasheet",
        unit="kWh",
        placeholder="3.84 kWh",
    ),
    PassportFieldSpec(
        key="max_continuous_power_w",
        cluster_id=7,
        cluster_name="7. Performance & Durability",
        label_en="Original Power Capability / Max Continuous Discharge",
        label_zh="原始功率能力 / 最大持续放电电流与功率",
        hint_zh="单位：W 或 A（例如 200 A / 2,560 W）",
        access_tier="public",
        owner="datasheet",
        unit="W",
        placeholder="2,560 W (200 A continuous)",
    ),
    PassportFieldSpec(
        key="expected_cycle_life",
        cluster_id=7,
        cluster_name="7. Performance & Durability",
        label_en="Expected Lifetime (Cycles @ Reference DoD & Temperature)",
        label_zh="预期循环寿命（标注放电深度 DoD 与测试温度）",
        hint_zh="例如：4,000 cycles @ 80% DoD, 25°C",
        access_tier="public",
        owner="datasheet",
        unit="cycles",
        placeholder="4,000 cycles @ 80% DoD, 25°C",
    ),
    PassportFieldSpec(
        key="round_trip_energy_efficiency_pct",
        cluster_id=7,
        cluster_name="7. Performance & Durability",
        label_en="Initial Round-Trip Energy Efficiency (%)",
        label_zh="初始往返能量效率 (%)",
        hint_zh="标准充放电循环下的能量效率，例如 95%",
        access_tier="public",
        owner="factory",
        unit="%",
        placeholder="95%",
    ),
    PassportFieldSpec(
        key="internal_resistance_mohm",
        cluster_id=7,
        cluster_name="7. Performance & Durability",
        label_en="Initial Internal Resistance (Cell & Pack Level)",
        label_zh="初始内阻（电芯级与电池包级，单位 mΩ）",
        hint_zh="例如：Pack ≤ 15 mΩ @ 1 kHz AC, 50% SoC（仅授权维修/监管方可见）",
        access_tier="legitimate_interest",
        owner="factory",
        unit="mΩ",
        placeholder="≤ 15 mΩ (pack level @ 50% SoC)",
    ),
    PassportFieldSpec(
        key="operating_temperature_range_c",
        cluster_id=7,
        cluster_name="7. Performance & Durability",
        label_en="Operating Temperature Range (Charge / Discharge)",
        label_zh="工作温度范围（充电 / 放电）",
        hint_zh="例如：Charge 0°C to +55°C / Discharge -20°C to +60°C",
        access_tier="public",
        owner="datasheet",
        unit="°C",
        placeholder="Charge 0°C..+55°C / Discharge -20°C..+60°C",
    ),
    PassportFieldSpec(
        key="bms_soh_tracking_interface",
        cluster_id=7,
        cluster_name="7. Performance & Durability",
        label_en="Dynamic State-of-Health (SoH) & Cycle Counter Readout Method",
        label_zh="动态健康状态 (SoH) 与循环次数读取方式 (BMS / CAN / Bluetooth)",
        hint_zh="说明维修人员如何读取 BMS 实时 SoH 与历史循环次数",
        access_tier="legitimate_interest",
        owner="factory",
        placeholder="Bluetooth 5.0 / RS485 / CAN-bus SoH & cycle count telemetry",
    ),
    PassportFieldSpec(
        key="commercial_warranty_years",
        cluster_id=7,
        cluster_name="7. Performance & Durability",
        label_en="Commercial Warranty Period",
        label_zh="商业质保期限",
        hint_zh="例如：5 years / 60 months",
        access_tier="public",
        owner="datasheet",
        unit="years",
        placeholder="5 years",
    ),
)

FIELD_BY_KEY: dict[str, PassportFieldSpec] = {f.key: f for f in DIN_DKE_SPEC_99100_FIELDS}


def compute_readiness_summary(fields_map: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Compute DIN DKE SPEC 99100 readiness metrics grouped by owner & cluster."""
    verified = 0
    factory_missing = 0
    operator_missing = 0
    datasheet_missing = 0
    total = len(DIN_DKE_SPEC_99100_FIELDS)

    clusters: dict[int, dict[str, Any]] = {}
    for spec in DIN_DKE_SPEC_99100_FIELDS:
        entry = fields_map.get(spec.key) or {}
        val = str(entry.get("value") or "").strip()
        status = str(entry.get("status") or ("verified" if val else "missing"))
        is_ok = bool(val) and status in ("verified", "inferred")
        if is_ok:
            verified += 1
        elif spec.owner == "factory":
            factory_missing += 1
        elif spec.owner == "operator":
            operator_missing += 1
        else:
            datasheet_missing += 1

        bucket = clusters.setdefault(
            spec.cluster_id,
            {
                "cluster_id": spec.cluster_id,
                "cluster_name": spec.cluster_name,
                "verified": 0,
                "total": 0,
                "fields": [],
            },
        )
        bucket["total"] += 1
        if is_ok:
            bucket["verified"] += 1
        bucket["fields"].append(
            {
                "spec": spec,
                "value": val,
                "status": "verified" if is_ok else "missing",
                "citation": str(entry.get("citation") or ""),
                "source": str(entry.get("source") or ""),
            }
        )

    pct = round((verified / total) * 100.0, 1) if total else 0.0
    if pct >= 90:
        risk_level = "LOW — READY FOR REGISTRY"
        risk_color = "ok"
    elif pct >= 60:
        risk_level = "MEDIUM — SUPPLIER GAPS OPEN"
        risk_color = "warn"
    else:
        risk_level = "HIGH — CUSTOMS BLOCK RISK"
        risk_color = "err"

    return {
        "readiness_pct": pct,
        "verified_count": verified,
        "factory_missing_count": factory_missing,
        "operator_missing_count": operator_missing + datasheet_missing,
        "total_mandatory_count": total,
        "risk_level": risk_level,
        "risk_color": risk_color,
        "clusters": [clusters[k] for k in sorted(clusters)],
    }


def build_three_tier_payloads(
    *,
    company_name: str,
    model_name: str,
    gtin: str,
    serial_number: str,
    gs1_digital_link: str,
    fields_map: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Split extracted attributes into the 3 legal Article 77(2) RBAC tiers."""
    base_meta = {
        "@context": [
            "https://www.w3.org/2018/credentials/v1",
            "https://raw.githubusercontent.com/batterypass/BatteryPassDataModel/main/context.jsonld",
        ],
        "schemaVersion": "DIN_DKE_SPEC_99100:2025",
        "regulation": "Regulation (EU) 2023/1542 — Annex XIII",
        "economicOperator": company_name,
        "batteryModel": model_name,
        "gtin": gtin,
        "serialNumber": serial_number,
        "gs1DigitalLink": gs1_digital_link,
    }

    public_attrs: dict[str, Any] = {}
    legit_attrs: dict[str, Any] = {}
    auth_attrs: dict[str, Any] = {}

    for spec in DIN_DKE_SPEC_99100_FIELDS:
        entry = fields_map.get(spec.key) or {}
        val = str(entry.get("value") or "").strip()
        record = {
            "label": spec.label_en,
            "value": val or None,
            "unit": spec.unit or None,
            "status": "verified" if val else "missing",
            "citation": entry.get("citation") or None,
        }
        if spec.access_tier == "public":
            public_attrs[spec.key] = record
        elif spec.access_tier == "legitimate_interest":
            legit_attrs[spec.key] = record
        else:
            auth_attrs[spec.key] = record

    return (
        {**base_meta, "accessTier": "public", "attributes": public_attrs},
        {**base_meta, "accessTier": "legitimate_interest", "attributes": legit_attrs},
        {**base_meta, "accessTier": "authorities", "attributes": auth_attrs},
    )


def generate_pre_audit_outreach_email(
    *,
    company_name: str,
    model_name: str,
    energy_kwh: float | None,
    summary: dict[str, Any],
    report_url: str = "",
) -> str:
    """Draft a sharp, zero-fluff pre-audit cold outreach email for the prospect."""
    kwh_str = f"{energy_kwh:.2f} kWh" if energy_kwh else ">2 kWh"
    verified = summary["verified_count"]
    total = summary["total_mandatory_count"]
    factory_gaps = summary["factory_missing_count"]
    operator_gaps = summary["operator_missing_count"]
    report_note = f"\n\nPreview link: {report_url}" if report_url else ""

    return (
        f"Subject: {model_name} ({kwh_str}) — {factory_gaps} supplier gaps before Feb 18 EU Battery Passport\n\n"
        f"Hi [First Name],\n\n"
        f"Quick note — I ran the public datasheet for {company_name}'s {model_name} ({kwh_str}) "
        f"against the official DIN DKE SPEC 99100 Battery Passport schema ahead of the February 18, 2027 "
        f"enforcement date (Regulation (EU) 2023/1542 for >2 kWh industrial batteries).\n\n"
        f"Your current PDF already covers {verified} of {total} core mandatory attributes ({summary['readiness_pct']}%). "
        f"I flagged {factory_gaps} factory-side gaps (cell origin, recycled content %, internal resistance, "
        f"dismantling guide) plus {operator_gaps} EU operator/registry items — including the ~2-week QSeal "
        f"verification needed for the EU Central DPP Registry.\n\n"
        f"Happy to send over the 1-page DIN DKE SPEC 99100 gap breakdown PDF for {model_name} — "
        f"no pitch, no strings attached. Want me to reply with it?{report_note}\n\n"
        f"Best,\n"
        f"[Your Name]"
    )
