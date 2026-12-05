"""Public facade for permission/validity-grounded associated valve/pump completion."""

from sop_rag_sentinel.equipment_association.contracts import (
    AssociationConfig,
    AssociationExpansion,
    AssociationSource,
    ScopeEquipment,
)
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

__all__ = [
    "AssociationConfig",
    "AssociationExpansion",
    "AssociationSource",
    "EquipmentAssociationService",
    "ScopeEquipment",
    "compose_expanded_query",
    "detect_reference_signal",
    "extract_scope_equipment",
    "is_container_tag",
    "is_valve_pump_tag",
    "pin_anchor_first",
    "resolve_anchor_tags",
]
