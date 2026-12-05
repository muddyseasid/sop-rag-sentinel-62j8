"""Unit tests for the grounded associated valve/pump completion (requirement: reference completion)."""

from __future__ import annotations

import unittest

from sop_rag_sentinel.dense_lex_merge.service import DenseLexMergeService
from sop_rag_sentinel.equipment_association.contracts import AssociationConfig
from sop_rag_sentinel.equipment_association.engine import (
    compose_expanded_query,
    detect_reference_signal,
    extract_scope_equipment,
    is_container_tag,
    is_valve_pump_tag,
    pin_anchor_first,
    resolve_anchor_tags,
)
from sop_rag_sentinel.equipment_association.service import EquipmentAssociationService
from sop_rag_sentinel.manual_splitter.contracts import SopChunk


def _chunk(
    chunk_id: str,
    text: str,
    *,
    doc_id: str = "SOP-AUX-R700",
    rev_id: str = "SOP-AUX-R700@v2",
    section_kind: str = "operation_step",
    workshop_unit: str = "unit_a",
    equipment_tags: tuple[str, ...] | None = None,
) -> SopChunk:
    tags = equipment_tags
    if tags is None:
        from sop_rag_sentinel.manual_splitter.chunk_engine import extract_process_entities

        tags = extract_process_entities(text)[0]
    return SopChunk(
        chunk_id=chunk_id,
        doc_id=doc_id,
        rev_id=rev_id,
        title="聚合釜 R-700 规程",
        workshop_unit=workshop_unit,
        ex_zone="zone_1",
        min_clearance=2,
        section_kind=section_kind,
        step_label=section_kind,
        char_start=0,
        char_end=len(text),
        text=text,
        equipment_tags=tags,
    )


SCOPE_TEXT = "【适用设备】聚合釜 R-700、紧急切断阀 XV-701、循环冷却泵 P-701A。"
INTERLOCK_TEXT = (
    "【联锁条件】当聚合釜 R-700 釜温 ≥70.0℃ 或压力 ≥0.4MPa 时，"
    "SIS-700 自动联锁关闭紧急切断阀 XV-701，开启氮气吹扫阀 NV-701。"
)
STEP_TEXT = "步骤2：缓慢开启进料调节阀 FV-701，确认循环冷却泵 P-701A 运行正常。"
OTHER_SCOPE_TEXT = "【适用设备】尾气塔 T-800、喷淋泵 P-800B。"
OLD_UNAUTH_SCOPE_TEXT = "【适用设备】旧聚合釜 R-999、旧切断阀 XV-999、旧泵 P-999A。"


class TestAssociationEngine(unittest.TestCase):
    def test_valve_pump_classification(self) -> None:
        for tag in ("XV-201", "FV-201", "TV-201B", "NV-201", "P-204A", "P-305A"):
            self.assertTrue(is_valve_pump_tag(tag), tag)
        for tag in ("R-201", "V-108", "T-402", "M-305", "TIC-201", "SIS-201", "AT-402"):
            self.assertFalse(is_valve_pump_tag(tag), tag)
        self.assertTrue(is_container_tag("R-700"))
        self.assertTrue(is_container_tag("V-108"))
        self.assertTrue(is_container_tag("T-402"))
        self.assertFalse(is_container_tag("TV-201B"))
        self.assertFalse(is_container_tag("TIC-201"))

    def test_scope_extraction_only_reads_applicable_equipment_lists(self) -> None:
        chunks = [
            _chunk("a#c000", SCOPE_TEXT, section_kind="equipment_scope"),
            _chunk("a#c003", INTERLOCK_TEXT, section_kind="interlock"),
            _chunk("b#c000", OTHER_SCOPE_TEXT, doc_id="SOP-T800", rev_id="SOP-T800@v1",
                   section_kind="equipment_scope", workshop_unit="unit_c"),
        ]
        scopes = extract_scope_equipment(chunks)
        self.assertEqual([s.scope_chunk_id for s in scopes], ["a#c000", "b#c000"])
        r700 = scopes[0]
        self.assertEqual(r700.primary_tag, "R-700")
        self.assertEqual(set(r700.valve_pump_tags), {"XV-701", "P-701A"})

    def test_reference_signal_detection(self) -> None:
        from sop_rag_sentinel.coref_resolver.contracts import CorefResolution

        self.assertTrue(detect_reference_signal("这台釜的阀泵怎么联锁？", None))
        self.assertTrue(detect_reference_signal("R-201 相关阀门和泵", None))
        self.assertFalse(detect_reference_signal("浓硫酸稀释槽 V-108 加料顺序是什么？", None))
        coref = CorefResolution(original_query="它怎么动作", rewritten_query="R-700 怎么动作",
                                substitutions=(("它", "R-700"),))
        self.assertTrue(detect_reference_signal("R-700 怎么动作", coref))

    def test_anchor_resolution_prefers_explicit_and_coref_targets(self) -> None:
        scopes = extract_scope_equipment([_chunk("a#c000", SCOPE_TEXT, section_kind="equipment_scope")])
        anchors = resolve_anchor_tags(
            "这台釜的关联阀泵", "R-700 的关联阀泵", None, scopes
        )
        self.assertEqual(anchors, ("R-700",))

    def test_compose_expanded_query_dedupes_existing_tags(self) -> None:
        out = compose_expanded_query("R-700 联锁", ["XV-701", "R-700", "P-701A"])
        self.assertEqual(out, "R-700 联锁 XV-701 P-701A")
        self.assertEqual(compose_expanded_query("R-700", []), "R-700")

    def test_pin_anchor_first_is_stable(self) -> None:
        order = ("v1", "anchor", "v2", "v3")
        self.assertEqual(pin_anchor_first(order, "anchor"), ("anchor", "v1", "v2", "v3"))
        self.assertEqual(pin_anchor_first(order, None), order)
        self.assertEqual(pin_anchor_first(order, "missing"), order)

    def test_completion_changes_order_but_keeps_asked_anchor_first(self) -> None:
        ranker = DenseLexMergeService()
        service = EquipmentAssociationService(AssociationConfig())
        chunks = [
            _chunk("a#c000", SCOPE_TEXT, section_kind="equipment_scope"),
            _chunk("a#c001", STEP_TEXT, section_kind="operation_step"),
            _chunk("a#c003", INTERLOCK_TEXT, section_kind="interlock"),
            _chunk("b#c000", OTHER_SCOPE_TEXT, doc_id="SOP-T800", rev_id="SOP-T800@v1",
                   section_kind="equipment_scope", workshop_unit="unit_c"),
        ]
        expansion, override = service.build(
            original_query="这台釜的关联阀泵现在怎么联锁动作？",
            rewritten_query="R-700 的关联阀泵现在怎么联锁动作？",
            coref=None,
            chunks=chunks,
            ranker=ranker,
        )
        self.assertTrue(expansion.triggered)
        self.assertEqual(expansion.reason, "GROUNDED_ASSOCIATION_EXPANSION")
        self.assertEqual(expansion.anchor_tags, ("R-700",))
        self.assertEqual(set(expansion.associated_tags), {"XV-701", "P-701A"})
        self.assertIn("XV-701", expansion.added_tags)
        self.assertIn("P-701A", expansion.added_tags)
        # The tag-augmented recall genuinely reorders candidates...
        self.assertTrue(expansion.ranking_changed, msg=(
            f"baseline={expansion.baseline_order} expanded={expansion.expanded_order}"
        ))
        # ...but the asked anchor's best evidence stays the first hit.
        self.assertTrue(expansion.anchor_kept_first)
        self.assertEqual(expansion.final_order[0], expansion.anchor_chunk_id)
        self.assertIsNotNone(override)
        self.assertEqual(override.hits[0].chunk.chunk_id, expansion.anchor_chunk_id)
        anchor_chunk = next(c for c in chunks if c.chunk_id == expansion.anchor_chunk_id)
        self.assertEqual((anchor_chunk.doc_id, anchor_chunk.rev_id), ("SOP-AUX-R700", "SOP-AUX-R700@v2"))

    def test_completion_is_grounded_only_in_passed_authorized_active_chunks(self) -> None:
        ranker = DenseLexMergeService()
        service = EquipmentAssociationService()
        # The old unauthorized scope (XV-999/P-999A/R-999) is simply not in the
        # allowed chunk set — the engine can never harvest its tags.
        allowed = [
            _chunk("a#c000", SCOPE_TEXT, section_kind="equipment_scope"),
            _chunk("a#c003", INTERLOCK_TEXT, section_kind="interlock"),
        ]
        expansion, _ = service.build(
            original_query="这台釜的关联阀泵",
            rewritten_query="R-700 的关联阀泵",
            coref=None,
            chunks=allowed,
            ranker=ranker,
        )
        joined = " ".join(expansion.associated_tags + expansion.added_tags)
        self.assertNotIn("XV-999", joined)
        self.assertNotIn("P-999A", joined)
        self.assertNotIn("R-999", joined)
        self.assertEqual(set(expansion.associated_tags), {"XV-701", "P-701A"})

    def test_disabled_config_returns_no_override(self) -> None:
        service = EquipmentAssociationService(AssociationConfig(enabled=False))
        expansion, override = service.build(
            original_query="这台釜的阀泵",
            rewritten_query="R-700 阀泵",
            coref=None,
            chunks=[_chunk("a#c000", SCOPE_TEXT, section_kind="equipment_scope")],
            ranker=DenseLexMergeService(),
        )
        self.assertFalse(expansion.triggered)
        self.assertIsNone(override)


if __name__ == "__main__":
    unittest.main()
