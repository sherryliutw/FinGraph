"""
Tests for the TPEx value-chain crawler + graph loader.

  * Parser tests run against a small synthetic HTML fixture that reproduces the
    real page's quirks: the supply-chain diagram, RWD-duplicated companyList
    blocks, group headers with (N家) counts, TW companies keyed by stk_code,
    and foreign companies that link off-site instead.
  * Loader tests use a FakeConn that answers the loader's MATCH queries from an
    in-memory set of "present" companies — no Neo4j required.
"""
from __future__ import annotations

import pytest

from crawlers.tpex_value_chain import (
    ChainCompany,
    IndustryChain,
    parse_value_chain,
)
from graph.value_chain import load_industry_chain

# ── Synthetic fixture ─────────────────────────────────────────────────────────
# 上游: D100 (IC設計). 中游: D300 (IC/晶圓製造). The companyList_D100 block is
# repeated to exercise de-duplication; D100 holds two TW companies and one
# foreign company (off-site link); D300 holds one TW company.

_COMPANY_LIST_D100 = """
<div id="companyList_D100" title="IC設計" class="x-hidden"><div class="company-list">
<table>
  <tr>
    <td class='company' rowspan='2'><b>本國上市公司(2家)</b></td>
    <td class="company"><a href="company_basic.php?stk_code=3443" title="創意">創意</a></td>
    <td class="company"><a href="company_basic.php?stk_code=3035" title="智原">智原</a></td>
  </tr>
  <tr>
    <td class='company'><b>知名外國企業(1家)</b></td>
    <td class="company"><a href="http://www.arm.com/" title="安謀" target="_blank">安謀</a></td>
  </tr>
</table>
</div></div>
"""

_FIXTURE_HTML = f"""
<html><head><title> 產業價值鏈資訊平台 &gt; 半導體產業鏈簡介 </title></head>
<body>
<div id="main_ic_panel" class="chain-panel">
  <div class="chain">
    <div class="chain-title-panel">上游</div>
    <div class="chain-company">
      <div id="ic_link_D100" class="company-chain-panel">IC設計</div>
    </div>
  </div>
  <div class="chain">
    <div class="chain-title-panel">中游</div>
    <div class="chain-company">
      <div id="ic_link_D300" class="company-chain-panel">IC/晶圓製造</div>
    </div>
  </div>
</div>

{_COMPANY_LIST_D100}
{_COMPANY_LIST_D100}   <!-- duplicated by RWD markup; must be de-duped -->

<div id="companyList_D300" title="IC/晶圓製造" class="x-hidden"><div class="company-list">
<table>
  <tr>
    <td class='company' rowspan='1'><b>本國上市公司(1家)</b></td>
    <td class="company"><a href="company_basic.php?stk_code=2330" title="台積電">台積電</a></td>
  </tr>
</table>
</div></div>
</body></html>
"""


@pytest.fixture
def chain() -> IndustryChain:
    return parse_value_chain(_FIXTURE_HTML, "D000", "http://example/introduce.php?ic=D000")


# ── Parser tests ──────────────────────────────────────────────────────────────

class TestParser:
    def test_industry_name_from_title(self, chain):
        assert chain.industry == "半導體產業"
        assert chain.industry_code == "D000"

    def test_dedup_segments(self, chain):
        # D100 appears twice in the HTML but must collapse to one segment.
        codes = [s.sub_code for s in chain.segments]
        assert codes.count("D100") == 1
        assert sorted(codes) == ["D100", "D300"]

    def test_layer_mapping(self, chain):
        by_code = {s.sub_code: s for s in chain.segments}
        assert by_code["D100"].layer == "上游"
        assert by_code["D300"].layer == "中游"

    def test_segments_sorted_upstream_first(self, chain):
        assert [s.layer for s in chain.segments] == ["上游", "中游"]

    def test_tw_company_parsed_with_code(self, chain):
        d100 = next(s for s in chain.segments if s.sub_code == "D100")
        chuangyi = next(c for c in d100.companies if c.name == "創意")
        assert chuangyi.stk_code == "3443"
        assert chuangyi.listing == "本國上市公司"
        assert chuangyi.external_url is None

    def test_foreign_company_keeps_external_url(self, chain):
        d100 = next(s for s in chain.segments if s.sub_code == "D100")
        arm = next(c for c in d100.companies if c.name == "安謀")
        assert arm.stk_code is None
        assert arm.external_url == "http://www.arm.com/"
        assert arm.listing == "知名外國企業"

    def test_flattened_company_view(self, chain):
        names = {c.name for c in chain.companies}
        assert names == {"創意", "智原", "安謀", "台積電"}


# ── Loader (FakeConn) ─────────────────────────────────────────────────────────

class FakeConn:
    """Minimal stand-in for Neo4jConnection used by load_industry_chain."""

    def __init__(self, tw_present: set[str], zh_present: set[str]) -> None:
        self.tw_present = tw_present
        self.zh_present = zh_present
        self.segments: list[str] = []
        self.tw_edges: list[tuple[str, str]] = []   # (key, stk_code)

    def write(self, cypher: str, params: dict | None = None):
        params = params or {}
        if "MERGE (s:ChainSegment" in cypher and "IN_SEGMENT" not in cypher:
            self.segments.append(params["key"])
            return []
        if "IN_SEGMENT" in cypher and "ticker_tw" in cypher:
            matched = [r["stk_code"] for r in params["rows"] if r["stk_code"] in self.tw_present]
            for code in matched:
                self.tw_edges.append((params["key"], code))
            return [{"matched": matched}]
        if "IN_SEGMENT" in cypher and "canonical_name_zh" in cypher:
            matched = [r["name"] for r in params["rows"] if r["name"] in self.zh_present]
            return [{"matched": matched}]
        return []


class TestLoader:
    def test_links_present_companies_and_reports_unmatched(self, chain):
        # 創意/台積電 seeded; 智原 missing; 安謀 present as a foreign node.
        conn = FakeConn(tw_present={"3443", "2330"}, zh_present={"安謀"})
        stats = load_industry_chain(conn, chain)

        assert stats.segments == 2
        assert conn.segments == ["D000:D100", "D000:D300"]
        assert stats.tw_linked == 2                      # 3443 + 2330
        assert stats.foreign_linked == 1                 # 安謀
        assert "智原(3035)" in stats.unmatched

    def test_unmatched_foreign_reported(self, chain):
        conn = FakeConn(tw_present={"3443", "3035", "2330"}, zh_present=set())
        stats = load_industry_chain(conn, chain)
        assert stats.tw_linked == 3
        assert stats.foreign_linked == 0
        assert "安謀(外)" in stats.unmatched

    def test_segment_key_namespaced_by_industry(self, chain):
        conn = FakeConn(tw_present=set(), zh_present=set())
        load_industry_chain(conn, chain)
        # keys must be prefixed by industry_code so layers don't collide across industries
        assert all(k.startswith("D000:") for k in conn.segments)


# ── Foreign companies + demand layer (step 2) ─────────────────────────────────

from graph.foreign_companies import (  # noqa: E402
    _DEMAND_COMPANIES,
    _DEMAND_SEGMENT,
    _KNOWN_SUPPLIES,
    _SUPPLY_FOREIGN,
    build_demand_layer,
    seed_known_supplies,
)

# Companies graph/seed.py already seeds with these exact Chinese names; the
# foreign supply list must NOT re-declare them (they would link on their own).
_SEEDED_GLOBAL_ZH = {"博通", "三星電子", "德州儀器", "美光科技"}


class FakeForeignConn:
    """Answers build_demand_layer / seed_known_supplies queries from in-memory sets."""

    def __init__(self, present_en: set[str], present_tw: set[str]) -> None:
        self.present_en = present_en
        self.present_tw = present_tw
        self.segments: list[str] = []

    def write(self, cypher: str, params: dict | None = None):
        params = params or {}
        if "MERGE (s:ChainSegment" in cypher and "IN_SEGMENT" not in cypher:
            self.segments.append(params["key"])
            return []
        if "names" in params:                          # demand-layer linking
            matched = [nm for nm in params["names"] if nm in self.present_en]
            return [{"matched": matched}]
        if "rows" in params and params["rows"] and "tw" in params["rows"][0]:   # known supplies
            n = sum(
                1 for r in params["rows"]
                if r["tw"] in self.present_tw and r["cust"] in self.present_en
            )
            return [{"n": n}]
        return []


class TestForeignData:
    def test_supply_foreign_zh_names_unique(self):
        zh = [row[0] for row in _SUPPLY_FOREIGN]
        assert len(zh) == len(set(zh))

    def test_supply_foreign_excludes_already_seeded_globals(self):
        zh = {row[0] for row in _SUPPLY_FOREIGN}
        assert zh.isdisjoint(_SEEDED_GLOBAL_ZH)

    def test_named_demand_giants_present(self):
        # Google is seeded as "Alphabet"; the rest by name.
        for name in ("NVIDIA", "Meta", "Alphabet", "Microsoft", "Tesla"):
            assert name in _DEMAND_COMPANIES

    def test_known_supply_customers_are_demand_companies(self):
        for _tw, cust, _note in _KNOWN_SUPPLIES:
            assert cust in _DEMAND_COMPANIES


class TestDemandLayer:
    def test_links_all_present_demand_companies(self):
        conn = FakeForeignConn(present_en=set(_DEMAND_COMPANIES), present_tw=set())
        linked, missing = build_demand_layer(conn)
        assert linked == len(_DEMAND_COMPANIES)
        assert missing == []
        assert conn.segments == [_DEMAND_SEGMENT["key"]]   # "DEMAND:END"

    def test_reports_unseeded_demand_company(self):
        present = set(_DEMAND_COMPANIES) - {"Tesla"}
        conn = FakeForeignConn(present_en=present, present_tw=set())
        linked, missing = build_demand_layer(conn)
        assert missing == ["Tesla"]
        assert linked == len(_DEMAND_COMPANIES) - 1


class TestKnownSupplies:
    def test_all_edges_merge_when_endpoints_present(self):
        tw = {tw for tw, _c, _n in _KNOWN_SUPPLIES}
        en = {c for _tw, c, _n in _KNOWN_SUPPLIES}
        conn = FakeForeignConn(present_en=en, present_tw=tw)
        assert seed_known_supplies(conn) == len(_KNOWN_SUPPLIES)

    def test_missing_supplier_node_drops_edge(self):
        en = {c for _tw, c, _n in _KNOWN_SUPPLIES}
        conn = FakeForeignConn(present_en=en, present_tw=set())   # no suppliers seeded
        assert seed_known_supplies(conn) == 0
