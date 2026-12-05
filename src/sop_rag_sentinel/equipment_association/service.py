"""Service facade for grounded associated valve/pump completion and anchor-preserving re-ranking."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from sop_rag_sentinel.coref_resolver.contracts import CorefResolution
from sop_rag_sentinel.dense_lex_merge.contracts import HybridRetrievalResult
from sop_rag_sentinel.dense_lex_merge.service import DenseLexMergeService
from sop_rag_sentinel.equipment_association.contracts import (
    AssociationConfig,
    AssociationExpansion,
)
from sop_rag_sentinel.equipment_association.engine import (
    assemble_expansion,
    choose_anchor_chunk_id,
    collect_valve_pump_associations,
    compose_expanded_query,
    detect_reference_signal,
    extract_scope_equipment,
    resolve_anchor_tags,
)
from sop_rag_sentinel.manual_splitter.contracts import SopChunk


class EquipmentAssociationService:
    """Complete reference-referenced valve/pump equipment only from allowed active SOP scopes."""

    def __init__(self, config: AssociationConfig | None = None) -> None:
        self.config = config if config is not None else AssociationConfig()
        self.config.validate()

    @classmethod
    def from_policy(cls, policy_config: dict[str, Any]) -> "EquipmentAssociationService":
        return cls(AssociationConfig.from_policy(policy_config))

    def extract_scopes(self, chunks: list[SopChunk] | tuple[SopChunk, ...]):
        return extract_scope_equipment(chunks)

    def _full_pool_config(self, ranker: DenseLexMergeService, pool_size: int):
        return replace(ranker.config, top_k=max(1, pool_size))

    @staticmethod
    def _truncate_top_k(
        result: HybridRetrievalResult, top_k: int, query: str | None = None
    ) -> HybridRetrievalResult:
        return HybridRetrievalResult(
            query=query if query is not None else result.query,
            fusion_method=result.fusion_method,
            candidate_pool_size=result.candidate_pool_size,
            hits=result.hits[: max(1, top_k)],
        )

    def build(
        self,
        *,
        original_query: str,
        rewritten_query: str,
        coref: CorefResolution | None,
        chunks: list[SopChunk] | tuple[SopChunk, ...],
        ranker: DenseLexMergeService,
    ) -> tuple[AssociationExpansion, HybridRetrievalResult | None]:
        """Build the expansion record and an optional retrieval result.

        ``retrieval_override is None`` means the caller should run the ordinary
        hybrid retrieval on the rewritten query (no reference completion applies).
        When a baseline ranking was already computed, the truncated baseline is
        returned as the override to avoid scoring the corpus twice.
        """
        cfg = self.config
        if not cfg.enabled:
            return AssociationExpansion(triggered=False, reason="DISABLED"), None

        chunk_list = list(chunks)
        scopes = extract_scope_equipment(chunk_list)
        anchors = resolve_anchor_tags(original_query, rewritten_query, coref, scopes)
        associated, sources = collect_valve_pump_associations(
            anchors, scopes, max_tags=cfg.max_associated_tags
        )
        signal = detect_reference_signal(original_query, coref) if cfg.trigger_on_reference else False

        # No reference signal: the ordinary pipeline retrieval is untouched and
        # no ranking comparison is needed.
        if not signal:
            return (
                AssociationExpansion(
                    triggered=False,
                    anchor_tags=anchors,
                    associated_tags=associated,
                    sources=sources,
                    reason="NO_REFERENCE_SIGNAL",
                ),
                None,
            )

        if not chunk_list:
            return (
                AssociationExpansion(
                    triggered=True,
                    anchor_tags=anchors,
                    associated_tags=associated,
                    sources=sources,
                    reason="NO_AUTHORIZED_ACTIVE_CHUNKS",
                ),
                None,
            )

        full_config = self._full_pool_config(ranker, len(chunk_list))
        top_k = int(ranker.config.top_k)
        baseline = ranker.retrieve(rewritten_query, chunk_list, config_override=full_config)
        baseline_order = tuple(hit.chunk.chunk_id for hit in baseline.hits)
        anchor_chunk_id = choose_anchor_chunk_id(anchors, baseline.hits, scopes)
        baseline_override = self._truncate_top_k(baseline, top_k, query=rewritten_query)

        if not scopes:
            return (
                AssociationExpansion(
                    triggered=True,
                    anchor_tags=anchors,
                    associated_tags=associated,
                    sources=sources,
                    baseline_order=baseline_order,
                    anchor_chunk_id=anchor_chunk_id,
                    reason="NO_AUTHORIZED_ACTIVE_EQUIPMENT_SCOPE",
                ),
                baseline_override,
            )
        if not associated:
            return (
                AssociationExpansion(
                    triggered=True,
                    anchor_tags=anchors,
                    sources=sources,
                    baseline_order=baseline_order,
                    anchor_chunk_id=anchor_chunk_id,
                    reason="NO_GROUNDED_VALVE_PUMP_ASSOCIATION",
                ),
                baseline_override,
            )

        added = tuple(tag for tag in associated if tag not in rewritten_query)
        if not added:
            record = AssociationExpansion(
                triggered=True,
                anchor_tags=anchors,
                associated_tags=associated,
                added_tags=(),
                expanded_query=rewritten_query,
                sources=sources,
                baseline_order=baseline_order,
                expanded_order=baseline_order,
                final_order=baseline_order,
                anchor_chunk_id=anchor_chunk_id,
                ranking_changed=False,
                anchor_kept_first=bool(baseline_order and baseline_order[0] == anchor_chunk_id),
                reason="ASSOCIATES_ALREADY_PRESENT",
            )
            return record, baseline_override

        expanded_text = compose_expanded_query(rewritten_query, added)
        expanded = ranker.retrieve(expanded_text, chunk_list, config_override=full_config)
        expanded_order = tuple(hit.chunk.chunk_id for hit in expanded.hits)

        record = assemble_expansion(
            config=cfg,
            original_query=original_query,
            rewritten_query=rewritten_query,
            coref=coref,
            scopes=scopes,
            baseline_order=baseline_order,
            expanded_order=expanded_order,
            anchor_chunk_id=anchor_chunk_id,
            added_tags=added,
            associated_tags=associated,
            sources=sources,
            triggered=True,
            reason="GROUNDED_ASSOCIATION_EXPANSION",
        )

        scored_by_id = {hit.chunk.chunk_id: hit for hit in expanded.hits}
        final_ids = record.final_order[:top_k]
        final_hits = tuple(scored_by_id[cid] for cid in final_ids if cid in scored_by_id)
        retrieval_override = HybridRetrievalResult(
            query=expanded_text,
            fusion_method=expanded.fusion_method,
            candidate_pool_size=expanded.candidate_pool_size,
            hits=final_hits,
        )
        return record, retrieval_override
