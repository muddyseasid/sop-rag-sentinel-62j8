"""Data contracts for permission/validity-grounded associated valve/pump completion."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class AssociationConfig:
    """Controls reference-triggered completion of associated valves and pumps."""

    enabled: bool = True
    trigger_on_reference: bool = True
    valve_pump_only: bool = True
    anchor_pin_first: bool = True
    max_associated_tags: int = 8

    @classmethod
    def from_policy(cls, policy_config: dict[str, Any]) -> "AssociationConfig":
        cfg = policy_config.get("equipment_association", {}) if isinstance(policy_config, dict) else {}
        return cls(
            enabled=bool(cfg.get("enabled", True)),
            trigger_on_reference=bool(cfg.get("trigger_on_reference", True)),
            valve_pump_only=bool(cfg.get("valve_pump_only", True)),
            anchor_pin_first=bool(cfg.get("anchor_pin_first", True)),
            max_associated_tags=int(cfg.get("max_associated_tags", 8)),
        )

    def validate(self) -> None:
        if self.max_associated_tags < 0:
            raise ValueError("max_associated_tags must be >= 0")


@dataclass(frozen=True)
class ScopeEquipment:
    """Applicable-equipment scope list parsed from one authorized, currently-effective chunk."""

    scope_chunk_id: str
    doc_id: str
    rev_id: str
    workshop_unit: str
    primary_tag: str | None
    tags: tuple[str, ...]
    valve_pump_tags: tuple[str, ...]
    text: str


@dataclass(frozen=True)
class AssociationSource:
    """Provenance of one completed association: only authorized active SOP scope lists."""

    anchor_tag: str
    scope_chunk_id: str
    doc_id: str
    rev_id: str
    associated_tags: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "anchor_tag": self.anchor_tag,
            "scope_chunk_id": self.scope_chunk_id,
            "doc_id": self.doc_id,
            "rev_id": self.rev_id,
            "associated_tags": list(self.associated_tags),
        }


@dataclass(frozen=True)
class AssociationExpansion:
    """Result of grounding reference completion and the ranking before/after the completion."""

    triggered: bool
    anchor_tags: tuple[str, ...] = field(default_factory=tuple)
    associated_tags: tuple[str, ...] = field(default_factory=tuple)
    added_tags: tuple[str, ...] = field(default_factory=tuple)
    expanded_query: str = ""
    sources: tuple[AssociationSource, ...] = field(default_factory=tuple)
    baseline_order: tuple[str, ...] = field(default_factory=tuple)
    expanded_order: tuple[str, ...] = field(default_factory=tuple)
    final_order: tuple[str, ...] = field(default_factory=tuple)
    anchor_chunk_id: str | None = None
    ranking_changed: bool = False
    anchor_kept_first: bool = False
    reason: str = "NOT_TRIGGERED"

    def to_dict(self) -> dict[str, Any]:
        return {
            "triggered": self.triggered,
            "anchor_tags": list(self.anchor_tags),
            "associated_valve_pump_tags": list(self.associated_tags),
            "added_tags": list(self.added_tags),
            "expanded_query": self.expanded_query,
            "sources": [s.to_dict() for s in self.sources],
            "baseline_order": list(self.baseline_order),
            "expanded_order": list(self.expanded_order),
            "final_order": list(self.final_order),
            "anchor_chunk_id": self.anchor_chunk_id,
            "ranking_changed": self.ranking_changed,
            "anchor_kept_first": self.anchor_kept_first,
            "reason": self.reason,
        }
