"""Operator-facing ACL denial copy.

Governance metadata (reason codes, rule ids, workshop units, Ex zones) stays
in the structured response and the tamper-evident transcript for auditors.
The reply delivered to the shift worker must only state that the content cannot
be provided and give the concrete path to request authorization through the
shift leader (值班长).
"""

from __future__ import annotations

from typing import Any

DEFAULT_DENIAL_HEAD = (
    "无法提供该规程内容：您当前的岗位权限或防爆区持证范围内，"
    "没有可向您出示的现行有效规程。"
)

DEFAULT_AUTHORIZATION_PATH = (
    "授权路径：请联系值班长申请授权，由值班长（车间值班室）登记所需查询的工段与防爆区，"
    "核对岗位资质后提交授权申请；经审批并在权限系统生效后，"
    "请回到本安全问答入口重新提问。"
)


def build_external_acl_denial_answer(policy_config: dict[str, Any] | None = None) -> str:
    """Build the single sanitized reply for a genuine post-prune ACL denial."""
    access_cfg = {}
    if isinstance(policy_config, dict):
        access_cfg = policy_config.get("access_reply", {}) or {}
    head = str(access_cfg.get("external_denial_text") or DEFAULT_DENIAL_HEAD).strip()
    path_lines = access_cfg.get("authorization_path_lines")
    if isinstance(path_lines, list) and path_lines:
        path = "".join(str(line).strip() for line in path_lines if str(line).strip())
    else:
        path = str(access_cfg.get("authorization_path") or DEFAULT_AUTHORIZATION_PATH).strip()
    contact = str(access_cfg.get("shift_leader_contact") or "").strip()
    if contact and contact not in path:
        path = f"{path}（联系渠道：{contact}）"
    return f"{head}\n{path}"


# Tokens that must never appear in the operator-facing denial copy.
LEAK_PATTERN_TOKENS: tuple[str, ...] = (
    "nitration_ex_zone_1",
    "chlorination_unit_a",
    "tailgas_unit_c",
    "acid_prep_unit_b",
    "zone_1",
    "zone_2",
    "safe_zone",
    "RULE-",
    "DENY_",
    "OP-",
)


def assert_reply_is_sanitized(answer_text: str) -> None:
    """Debug/audit helper: raise if governance internals leaked into the reply."""
    leaked = [token for token in LEAK_PATTERN_TOKENS if token in answer_text]
    if leaked:
        raise ValueError(f"External ACL denial reply leaks governance tokens: {leaked}")
