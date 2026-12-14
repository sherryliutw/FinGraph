"""Graph drawing: nodes known only from edges still get the right colour and name."""
from dashboard.utils import NODE_COLORS, build_explorer_graph


def test_edge_only_nodes_are_coloured_and_named():
    company = {"canonical_name_en": "TSMC"}
    html = build_explorer_graph([], [
        {"type": "IN_SEGMENT", "from_node": company,
         "to_node": {"key": "D000:DC00", "layer": "up", "sub_category": "IC design"}},
        {"type": "MANUFACTURES", "from_node": company, "to_node": {"name": "N2", "company": "TSMC"}},
    ])
    for text in ("IC design", "N2", NODE_COLORS["Company"],
                 NODE_COLORS["ChainSegment"], NODE_COLORS["Product"]):
        assert text in html
