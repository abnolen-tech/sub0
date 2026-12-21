"""Unit tests for IDEA-086 Local Knowledge Graph of Personal Stack."""

from __future__ import annotations

from sub0.mcp_server import PersonalStackKnowledgeGraph


def test_personal_stack_knowledge_graph() -> None:
    kg = PersonalStackKnowledgeGraph(":memory:")
    try:
        kg.upsert_entity("pc:7900xtx", "gpu", "RX 7900 XTX", {"vram_gb": 24})
        kg.upsert_entity("repo:cc", "repo", "command-center", {"deps": 0})
        kg.link_entities("repo:cc", "monitors", "pc:7900xtx")

        neighbors = kg.query_neighbors("repo:cc")
        assert len(neighbors) == 1
        assert neighbors[0]["entity_id"] == "pc:7900xtx"
        assert neighbors[0]["metadata"]["vram_gb"] == 24
        assert len(kg.search("7900")) == 1
    finally:
        kg.close()
