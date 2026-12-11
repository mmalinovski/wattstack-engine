"""Unit tests for src/scouts/ ingestion layer (US/EU feeds, embeddings, Firecrawl, fault isolation)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import respx

from src.config import Settings
from src.db import EMBEDDING_DIM, cosine_similarity
from src.scouts.base import BaseScout, GeminiEmbedder, ScoutSignal, firecrawl_scrape_page
from src.scouts.eu_feeds import EuTedScout, NesoTecQueueScout
from src.scouts.runner import run_scouts
from src.scouts.us_feeds import SEC_WATCHLIST, EiaTodayInEnergyScout, FercScout, SecEdgarScout


class _FakeEmbedder(GeminiEmbedder):
    def __init__(self, mapping: dict[str, list[float]]) -> None:
        super().__init__(Settings(_env_file=None))
        self._mapping = mapping

    async def embed(self, text: str) -> list[float]:
        for key, vec in self._mapping.items():
            if key in text:
                return vec
        vec = [0.0] * EMBEDDING_DIM
        vec[0] = 1.0
        return vec


class _FakeResp:
    def __init__(self, data: list[dict[str, Any]]) -> None:
        self.data = data


class _FakeTable:
    def __init__(self, store: list[dict[str, Any]]) -> None:
        self._store = store
        self._payload: dict[str, Any] = {}
        self._on_conflict: str | None = None
        self._ignore_duplicates = False

    def upsert(
        self,
        payload: dict[str, Any],
        on_conflict: str | None = None,
        ignore_duplicates: bool = False,
    ) -> _FakeTable:
        self._payload = payload
        self._on_conflict = on_conflict
        self._ignore_duplicates = ignore_duplicates
        return self

    def insert(self, payload: dict[str, Any]) -> _FakeTable:
        self._payload = payload
        return self

    def execute(self) -> _FakeResp:
        if self._on_conflict:
            key = self._payload.get(self._on_conflict)
            for row in self._store:
                if row.get(self._on_conflict) == key:
                    return _FakeResp([] if self._ignore_duplicates else [row])
        row = {"id": f"id-{len(self._store) + 1}", **self._payload}
        self._store.append(row)
        return _FakeResp([row])


class _FakeRpc:
    def __init__(self, rows: list[dict[str, Any]], params: dict[str, Any]) -> None:
        self._rows = rows
        self._params = params

    def execute(self) -> _FakeResp:
        q = self._params["query_embedding"]
        threshold = self._params["similarity_threshold"]
        out = []
        for row in self._rows:
            emb = row.get("embedding")
            if emb and cosine_similarity(q, emb) > threshold:
                out.append({**row, "similarity": cosine_similarity(q, emb)})
        return _FakeResp(out)


class _FakeDB:
    def __init__(self) -> None:
        self.tables: dict[str, list[dict[str, Any]]] = {"raw_signals": [], "scraper_runs": []}

    def table(self, name: str) -> _FakeTable:
        return _FakeTable(self.tables.setdefault(name, []))

    def rpc(self, name: str, params: dict[str, Any]) -> _FakeRpc:
        return _FakeRpc(self.tables["raw_signals"], params)


@pytest.mark.asyncio
@respx.mock
async def test_ferc_scout_filters_relevant_orders() -> None:
    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>FERC News</title>
      <item>
        <title>FERC Approves PJM Large Load Co-Location Tariff Framework</title>
        <link>https://www.ferc.gov/news/co-location-order-2025</link>
        <description>Order addresses 480 MW data center co-location interconnection rules.</description>
        <pubDate>Tue, 18 Feb 2025 14:00:00 GMT</pubDate>
      </item>
      <item>
        <title>FERC Announces Office Holiday Schedule</title>
        <link>https://www.ferc.gov/news/holiday</link>
        <description>Federal offices closed Monday.</description>
        <pubDate>Mon, 17 Feb 2025 10:00:00 GMT</pubDate>
      </item>
    </channel></rss>"""

    respx.get("https://www.ferc.gov/news-events/news/rss").mock(
        return_value=httpx.Response(200, text=rss_xml)
    )

    scout = FercScout(Settings(_env_file=None))
    async with scout.build_http_client() as client:
        signals = await scout.fetch(client)

    assert len(signals) == 1
    assert signals[0].region == "US"
    assert "Co-Location" in signals[0].title
    assert signals[0].raw_url == "https://www.ferc.gov/news/co-location-order-2025"


@pytest.mark.asyncio
@respx.mock
async def test_sec_edgar_scout_watches_all_seven_issuers() -> None:
    assert len(SEC_WATCHLIST) == 7
    for name in (
        "Dominion Energy",
        "NextEra Energy",
        "Constellation Energy",
        "Vistra Corp",
        "GE Vernova",
        "Vertiv Holdings",
        "Eaton Corp",
    ):
        assert name in SEC_WATCHLIST

    for cik in SEC_WATCHLIST.values():
        respx.get(f"https://data.sec.gov/submissions/CIK{cik}.json").mock(
            return_value=httpx.Response(
                200,
                json={
                    "filings": {
                        "recent": {
                            "form": ["8-K"],
                            "accessionNumber": ["0001234567-25-000001"],
                            "filingDate": ["2025-02-10"],
                            "primaryDocument": ["filing.htm"],
                            "primaryDocDescription": ["8-K Data Center PPA"],
                            "items": [["8.01"]],
                        }
                    }
                },
            )
        )
        cik_int = str(int(cik))
        respx.get(
            f"https://www.sec.gov/Archives/edgar/data/{cik_int}/000123456725000001/filing.htm"
        ).mock(
            return_value=httpx.Response(
                200, text="<html><body>800 MW hyperscale data center power agreement.</body></html>"
            )
        )

    scout = SecEdgarScout(Settings(_env_file=None))
    async with scout.build_http_client() as client:
        signals = await scout.fetch(client)

    assert len(signals) == 7
    assert all(s.region == "US" and s.source_name == "sec_edgar_filings" for s in signals)


@pytest.mark.asyncio
@respx.mock
async def test_eu_ted_scout_parses_v3_api_notices() -> None:
    respx.post("https://api.ted.europa.eu/v3/notices/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "notices": [
                    {
                        "publication-number": "123456-2025",
                        "notice-title": {"eng": "380 kV High-Voltage Substation & 200 MWh BESS"},
                        "buyer-name": {"eng": ["TenneT TSO GmbH"]},
                        "publication-date": "2025-02-15+01:00",
                        "classification-cpv": ["45232220", "31440000"],
                    }
                ]
            },
        )
    )

    scout = EuTedScout(Settings(_env_file=None))
    async with scout.build_http_client() as client:
        signals = await scout.fetch(client)

    assert len(signals) == 1
    assert signals[0].region == "EU"
    assert signals[0].raw_url == "https://ted.europa.eu/en/notice/-/detail/123456-2025"
    assert "TenneT TSO GmbH" in signals[0].raw_text


@pytest.mark.asyncio
@respx.mock
async def test_firecrawl_helper_uses_v1_api_when_key_present(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-test-key")
    cfg = Settings(_env_file=None)

    respx.post("https://api.firecrawl.dev/v1/scrape").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "markdown": "[PJM Queue Reform Adds 12 GW Storage](https://insidelines.pjm.com/q)",
                    "links": ["https://insidelines.pjm.com/q"],
                },
            },
        )
    )

    async with httpx.AsyncClient() as client:
        data = await firecrawl_scrape_page("https://insidelines.pjm.com/", client, cfg)

    assert data["via"] == "firecrawl"
    assert "PJM Queue Reform" in data["markdown"]


@pytest.mark.asyncio
async def test_runner_embeds_dedups_and_isolates_crashing_scout() -> None:
    class FailingScout(BaseScout):
        source_name = "broken_tso"
        region = "EU"

        async def fetch(self, client: httpx.AsyncClient) -> list[ScoutSignal]:
            raise TimeoutError("Upstream TSO timed out")

    class GoodScout(BaseScout):
        source_name = "good_feed"
        region = "US"

        async def fetch(self, client: httpx.AsyncClient) -> list[ScoutSignal]:
            return [
                ScoutSignal(
                    source_name=self.source_name,
                    region="US",
                    raw_url="https://example.org/a",
                    title="PJM 500 MW BESS Approval",
                    raw_text="PJM approved 500 MW battery storage.",
                ),
                ScoutSignal(
                    source_name=self.source_name,
                    region="US",
                    raw_url="https://example.org/a-repost",
                    title="PJM 500 MW BESS Approval (Wire Copy)",
                    raw_text="Duplicate wire report on PJM 500 MW battery storage.",
                ),
            ]

    vec_same = [0.0] * EMBEDDING_DIM
    vec_same[0] = 1.0
    embedder = _FakeEmbedder({"PJM 500 MW": vec_same})
    db = _FakeDB()

    results = await run_scouts(
        scouts=[FailingScout(Settings(_env_file=None)), GoodScout(Settings(_env_file=None))],
        dry_run=False,
        db_client=db,
        embedder=embedder,
    )

    by_name = {r.source_name: r for r in results}
    assert by_name["broken_tso"].status == "failed"
    assert "TimeoutError" in (by_name["broken_tso"].error_message or "")

    assert by_name["good_feed"].status == "success"
    assert by_name["good_feed"].items_fetched == 2
    assert by_name["good_feed"].items_inserted == 1
    assert by_name["good_feed"].items_skipped_dup == 1

    assert len(db.tables["raw_signals"]) == 1
    assert len(db.tables["raw_signals"][0]["embedding"]) == EMBEDDING_DIM
    assert len(db.tables["scraper_runs"]) == 2


@pytest.mark.asyncio
@respx.mock
async def test_eia_and_neso_tec_queue_scouts_extract_hard_power_metrics() -> None:
    eia_rss = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>EIA</title>
      <item>
        <title>U.S. utility-scale battery storage capacity reaches 28 GW in 2026</title>
        <link>https://www.eia.gov/todayinenergy/detail.php?id=99999</link>
        <description>ERCOT and CAISO added 12 GW of utility-scale BESS.</description>
      </item>
      <item>
        <title>Midwest gasoline refinery runs rise ahead of holiday</title>
        <link>https://www.eia.gov/todayinenergy/detail.php?id=88888</link>
        <description>Crude oil refinery utilization increased.</description>
      </item>
    </channel></rss>"""
    respx.get("https://www.eia.gov/rss/todayinenergy.xml").mock(
        return_value=httpx.Response(200, text=eia_rss)
    )
    respx.get("https://www.eia.gov/todayinenergy/detail.php?id=99999").mock(
        return_value=httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text="<article><p>Utility-scale battery storage reached 28 GW across ERCOT and PJM in 2026.</p></article>",
        )
    )

    eia_scout = EiaTodayInEnergyScout(Settings(_env_file=None))
    async with eia_scout.build_http_client() as client:
        eia_signals = await eia_scout.fetch(client)
    assert len(eia_signals) == 1
    assert "28 GW" in eia_signals[0].raw_text
    assert eia_signals[0].region == "US"

    respx.get("https://api.neso.energy/api/3/action/package_search").mock(
        return_value=httpx.Response(
            200,
            json={
                "result": {
                    "results": [
                        {
                            "resources": [
                                {
                                    "id": "res-tec-1",
                                    "datastore_active": True,
                                    "last_modified": "2026-12-08T09:00:00",
                                }
                            ]
                        }
                    ]
                }
            },
        )
    )
    respx.get("https://api.neso.energy/api/3/action/datastore_search").mock(
        return_value=httpx.Response(
            200,
            json={
                "result": {
                    "records": [
                        {
                            "_id": 1,
                            "Project Name": "Calderside BESS",
                            "Customer Name": "Advance Grid Solutions",
                            "Connection Site": "Strathaven 400kV",
                            "Cumulative Total Capacity (MW)": 500.0,
                            "Project Status": "Scoping",
                            "Plant Type": "Energy Storage System",
                            "HOST TO": "SPT",
                            "Project Number": "P-500",
                        },
                        {
                            "_id": 2,
                            "Project Name": "Small BESS",
                            "Customer Name": "Mini Dev",
                            "Connection Site": "Local",
                            "Cumulative Total Capacity (MW)": 49.0,
                            "Project Status": "Scoping",
                            "Plant Type": "Energy Storage System",
                        },
                    ]
                }
            },
        )
    )

    neso_scout = NesoTecQueueScout(Settings(_env_file=None))
    async with neso_scout.build_http_client() as client:
        neso_signals = await neso_scout.fetch(client)
    assert len(neso_signals) == 1
    assert "500 MW" in neso_signals[0].title
    assert neso_signals[0].region == "EU"


@pytest.mark.asyncio
@respx.mock
async def test_daily_trade_rss_scouts_filter_and_detect_region() -> None:
    from src.scouts.eu_feeds import EnergyStorageNewsScout
    from src.scouts.us_feeds import DataCenterDynamicsScout, detect_transatlantic_region

    assert detect_transatlantic_region("UK NESO awards 800 MW BESS deal", "US") == "EU"
    assert detect_transatlantic_region("ERCOT approves 600 MW Texas data center", "EU") == "US"
    # Ensure 'campus' does not false-match 'us'
    assert detect_transatlantic_region("CDC plans 480MW data center campus in Melbourne, Australia", None) is None

    bess_rss = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>ESN</title>
      <item>
        <title>Germany secures 400 MW / 800 MWh utility-scale BESS project near Frankfurt</title>
        <link>https://www.energy-storage.news/germany-400mw-bess/</link>
        <description>TenneT grid connection confirmed for 2027.</description>
      </item>
      <item>
        <title>Sponsored Webinar: How to market rooftop solar</title>
        <link>https://www.energy-storage.news/sponsored-webinar/</link>
        <description>Join our podcast.</description>
      </item>
    </channel></rss>"""
    respx.get("https://www.energy-storage.news/feed/").mock(
        return_value=httpx.Response(200, text=bess_rss)
    )
    respx.get("https://www.energy-storage.news/germany-400mw-bess/").mock(
        return_value=httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text="<article><p>400 MW / 800 MWh BESS reaches financial close in Germany.</p></article>",
        )
    )

    esn = EnergyStorageNewsScout(Settings(_env_file=None))
    async with esn.build_http_client() as client:
        sigs = await esn.fetch(client)
    assert len(sigs) == 1
    assert sigs[0].region == "EU"
    assert "800 MWh" in sigs[0].raw_text

    dcd_rss = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>DCD</title>
      <item>
        <title>Hyperscaler signs 500 MW power deal for London UK AI data center</title>
        <link>https://www.datacenterdynamics.com/en/news/london-500mw/</link>
        <description>National Grid substation upgrade planned.</description>
      </item>
    </channel></rss>"""
    respx.get("https://www.datacenterdynamics.com/en/rss/").mock(
        return_value=httpx.Response(200, text=dcd_rss)
    )
    respx.get("https://www.datacenterdynamics.com/en/news/london-500mw/").mock(
        return_value=httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text="<article><p>500 MW AI data center substation in West London.</p></article>",
        )
    )

    dcd = DataCenterDynamicsScout(Settings(_env_file=None))
    async with dcd.build_http_client() as client:
        dcd_sigs = await dcd.fetch(client)
    assert len(dcd_sigs) == 1
    assert dcd_sigs[0].region == "EU"
