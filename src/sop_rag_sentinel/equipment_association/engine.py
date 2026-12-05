"""Grounded associated valve/pump completion engine.

The completion is deliberately narrow:

* anchors (the equipment the shift worker actually asked about) come from the
  original query tags and from coreference substitution targets;
* associated valves/pumps are only harvested from the ``【适用设备】`` scope
  lists of chunks that have already survived revision pruning AND role
  gatekeeping for the operator;
* the expanded query is re-ranked through the same hybrid ranker, so the
  completion genuinely changes recall ordering;
* the best baseline chunk for the asked anchor is pinned back to position one
  so the completion can never push the asked equipment out of the first hit.

No data from superseded revisions or unauthorized work sections ever enters
the association graph.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from sop_rag_sentinel.coref_resolver.contracts import CorefResolution
from sop_rag_sentinel.dense_lex_merge.contracts import ScoredChunk
from sop_rag_sentinel.equipment_association.contracts import (
    AssociationConfig,
    AssociationExpansion,
    AssociationSource,
    ScopeEquipment,
)
from sop_rag_sentinel.manual_splitter.contracts import SopChunk

EQUIPMENT_TAG_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:R|V|T|P|M|FV|XV|TV|NV|TIC|PIC|SIS|ESD|AT)-[0-9]{2,4}[A-Z]?(?![A-Za-z0-9_])"
)
VALVE_TAG_RE = re.compile(r"^(?:FV|XV|TV|NV)-[0-9]{2,4}[A-Z]?$")
PUMP_TAG_RE = re.compile(r"^P-[0-9]{2,4}[A-Z]?$")
CONTAINER_TAG_RE = re.compile(r"^(?:R|V|T)-[0-9]{2,4}[A-Z]?$")

# Reference / anaphora signals that justify equipment-scope completion.
REFERENCE_MARKERS: tuple[str, ...] = (
    "这台", "那台", "这个", "那个", "本台", "此台",
    "该釜", "该槽", "该塔", "该泵", "该阀",
    "它的", "它们", "它", "其", "上述", "前述",
)
# Explicit requests for related valve/pump equipment.
ASSOCIATION_REQUEST_MARKERS: tuple[str, ...] = (
    "关联阀", "关联设备", "关联", "配套阀", "配套",
    "阀泵", "阀门和泵", "阀和泵", "阀门及泵", "阀、泵", "阀/泵",
    "相关阀", "相关泵", "相关设备",
)

SCOPE_HEADER = "【适用设备】"


def is_valve_pump_tag(tag: str) -> bool:
    """Return True for valve (FV/XV/TV/NV) and pump (P-) equipment tags."""
    return bool(VALVE_TAG_RE.match(tag) or PUMP_TAG_RE.match(tag))


def is_container_tag(tag: str) -> bool:
    """Return True for principal process vessels (reactor R-, vessel V-, tower T-)."""
    return bool(CONTAINER_TAG_RE.match(tag))


def detect_reference_signal(original_query: str, coref: CorefResolution | None) -> bool:
    """Whether the query uses a pronoun/reference or explicitly asks for associated gear."""
    compact = re.sub(r"\s+", "", original_query or "")
    if any(marker in compact for marker in REFERENCE_MARKERS):
        return True
    if any(marker in compact for marker in ASSOCIATION_REQUEST_MARKERS):
        return True
    if coref is not None:
        if coref.substitutions or coref.subject_inferred:
            return True
    return False


def extract_scope_equipment(chunks: Iterable[SopChunk]) -> tuple[ScopeEquipment, ...]:
    """Parse applicable-equipment scope lists from already-authorized active chunks."""
    scopes: list[ScopeEquipment] = []
    for chunk in chunks:
        is_scope = chunk.section_kind == "equipment_scope" or SCOPE_HEADER in chunk.text
        if not is_scope:
            continue
        tags = tuple(dict.fromkeys(EQUIPMENT_TAG_RE.findall(chunk.text)))
        if not tags:
            continue
        valve_pumps = tuple(tag for tag in tags if is_valve_pump_tag(tag))
        scopes.append(
            ScopeEquipment(
                scope_chunk_id=chunk.chunk_id,
                doc_id=chunk.doc_id,
                rev_id=chunk.rev_id,
                workshop_unit=chunk.workshop_unit,
                primary_tag=tags[0],
                tags=tags,
                valve_pump_tags=valve_pumps,
                text=chunk.text,
            )
        )
    return tuple(scopes)


def _add_unique(bucket: list[str], tag: str) -> None:
    if tag and tag not in bucket:
        bucket.append(tag)


def resolve_anchor_tags(
    original_query: str,
    rewritten_query: str,
    coref: CorefResolution | None,
    scopes: tuple[ScopeEquipment, ...],
) -> tuple[str, ...]:
    """Resolve the equipment the worker actually asked about.

    Priority: explicit tags in the raw query > coreference targets of container
    pronouns > scope primary tags present in the rewritten query. Anchors are
    kept only when they are grounded in one of the allowed scope lists.
    """
    candidates: list[str] = []

    for tag in EQUIPMENT_TAG_RE.findall(original_query or ""):
        _add_unique(candidates, tag)

    if coref is not None:
        container_pronouns = {
            "这台釜", "该釜", "那台釜", "这个反应釜", "这台反应釜",
            "该槽", "该塔", "这座塔", "那座塔", "它的", "它",
        }
        for source, target in coref.substitutions:
            if is_container_tag(target) or source in container_pronouns:
                _add_unique(candidates, target)

    scope_primaries = {scope.primary_tag for scope in scopes if scope.primary_tag}
    for tag in EQUIPMENT_TAG_RE.findall(rewritten_query or ""):
        if tag in scope_primaries:
            _add_unique(candidates, tag)

    grounded = [tag for tag in candidates if any(tag in scope.tags for scope in scopes)]
    if grounded:
        return tuple(grounded)
    # No scope grounding: fall back to the strongest explicit candidate so the
    # caller can decide whether expansion is possible.
    return tuple(candidates)


def collect_valve_pump_associations(
    anchor_tags: tuple[str, ...],
    scopes: tuple[ScopeEquipment, ...],
    max_tags: int = 8,
) -> tuple[tuple[str, ...], tuple[AssociationSource, ...]]:
    """Collect ordered associated valve/pump tags from allowed scope lists only."""
    associated: list[str] = []
    sources: list[AssociationSource] = []
    for anchor in anchor_tags:
        anchor_sources = [scope for scope in scopes if anchor in scope.tags]
        for scope in anchor_sources:
            picked: list[str] = []
            for tag in scope.valve_pump_tags:
                if tag == anchor:
                    continue
                if max_tags >= 0 and len(associated) + len(picked) >= max_tags:
                    break
                if tag not in associated and tag not in picked:
                    picked.append(tag)
            if picked:
                sources.append(
                    AssociationSource(
                        anchor_tag=anchor,
                        scope_chunk_id=scope.scope_chunk_id,
                        doc_id=scope.doc_id,
                        rev_id=scope.rev_id,
                        associated_tags=tuple(picked),
                    )
                )
                for tag in picked:
                    _add_unique(associated, tag)
            if max_tags >= 0 and len(associated) >= max_tags:
                break
        if max_tags >= 0 and len(associated) >= max_tags:
            break
    return tuple(associated), tuple(sources)


def compose_expanded_query(rewritten_query: str, added_tags: Iterable[str]) -> str:
    """Append grounded association tags to the coref-rewritten query."""
    base = (rewritten_query or "").strip()
    additions = [tag for tag in added_tags if tag and tag not in base]
    if not additions:
        return base
    return f"{base} {' '.join(additions)}".strip()


def anchor_family_keys(
    anchor_tags: tuple[str, ...],
    scopes: tuple[ScopeEquipment, ...],
) -> frozenset[tuple[str, str]]:
    """``(doc_id, rev_id)`` families whose applicable-equipment scope declares an anchor."""
    keys: set[tuple[str, str]] = set()
    for scope in scopes:
        if any(anchor in scope.tags for anchor in anchor_tags):
            keys.add((scope.doc_id, scope.rev_id))
    return frozenset(keys)


def choose_anchor_chunk_id(
    anchor_tags: tuple[str, ...],
    baseline_hits: tuple[ScoredChunk, ...] | list[ScoredChunk],
    scopes: tuple[ScopeEquipment, ...] = (),
) -> str | None:
    """Pick the baseline-ranked evidence chunk for the asked equipment.

    Chunks of the anchor's declared SOP family (e.g. the interlock clause of
    the R-201 procedure whose scope line lists R-201) count as anchor evidence
    even when the clause itself does not repeat the reactor tag.
    """
    hits = list(baseline_hits)
    if not hits:
        return None
    family_keys = anchor_family_keys(anchor_tags, scopes)
    for hit in hits:
        chunk = hit.chunk
        if (chunk.doc_id, chunk.rev_id) in family_keys:
            return chunk.chunk_id
    for hit in hits:
        chunk = hit.chunk
        haystack_tags = set(chunk.equipment_tags)
        if any(anchor in haystack_tags or anchor in chunk.text for anchor in anchor_tags):
            return chunk.chunk_id
    return hits[0].chunk.chunk_id


def pin_anchor_first(order_ids: tuple[str, ...] | list[str], anchor_chunk_id: str | None) -> tuple[str, ...]:
    """Stably move the asked-equipment chunk to position one without reordering the rest."""
    order = list(order_ids)
    if not anchor_chunk_id or anchor_chunk_id not in order:
        return tuple(order)
    order.remove(anchor_chunk_id)
    return (anchor_chunk_id,) + tuple(order)


def assemble_expansion(
    *,
    config: AssociationConfig,
    original_query: str,
    rewritten_query: str,
    coref: CorefResolution | None,
    scopes: tuple[ScopeEquipment, ...],
    baseline_order: tuple[str, ...],
    expanded_order: tuple[str, ...],
    anchor_chunk_id: str | None,
    added_tags: tuple[str, ...],
    associated_tags: tuple[str, ...],
    sources: tuple[AssociationSource, ...],
    triggered: bool,
    reason: str,
) -> AssociationExpansion:
    """Assemble the auditable expansion record with the anchor-first guarantee."""
    final_order = pin_anchor_first(expanded_order, anchor_chunk_id) if config.anchor_pin_first else tuple(expanded_order)
    anchor_kept_first = bool(final_order and final_order[0] == anchor_chunk_id) if anchor_chunk_id else False
    return AssociationExpansion(
        triggered=triggered,
        anchor_tags=tuple(resolve_anchor_tags(original_query, rewritten_query, coref, scopes)),
        associated_tags=associated_tags,
        added_tags=added_tags,
        expanded_query=compose_expanded_query(rewritten_query, added_tags),
        sources=sources,
        baseline_order=tuple(baseline_order),
        expanded_order=tuple(expanded_order),
        final_order=final_order,
        anchor_chunk_id=anchor_chunk_id,
        ranking_changed=tuple(baseline_order) != tuple(expanded_order),
        anchor_kept_first=anchor_kept_first,
        reason=reason,
    )


def expansion_to_log_dict(expansion: AssociationExpansion | None) -> dict[str, Any] | None:
    return expansion.to_dict() if expansion is not None else None
