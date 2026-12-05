# 系统架构与数据契约规范 (`SPEC`)

## 1. 模块依赖拓扑（严格 DAG）

```text
manual_splitter (M1) ──┐
                       ├──► superseded_prune (M5) 【先：全量剔除废止/窗失效版本】
coref_resolver  (M2) ──┴──────────────────────────► role_gatekeeper (M3) 【后：仅对现行 chunk 判岗位权限】
                                                                 │
                                                                 ▼
                          equipment_association (M8) 【仅用本人已授权且现行有效的适用设备表补全关联阀泵】
                                                                 │
                                                                 ▼
                       dense_lex_merge (M4) ──► answer_verifier (M6) ──┐
                                                                      ├──► safety_transcript (M7)
core/sop_ledger.py (SQLite WAL) ◄──────────────────────────── M3 / M5 / M7 ┘
```

**交付顺序铁律（班组安全问答入口）**：每轮问询必须先执行 M5 版本剔除（墓碑 + 生效窗，与操作员无关），再执行 M3 岗位/防爆区仲裁。已废止版本即使正文写到操作员无权工段，其 chunk 也不得进入 ACL 裁决、不得触发 targeted deny、不得在对外答复中带出工段、防爆区或规则编号；它只出现在内部笔录的 `revision_audit.pruned_samples` 中。

跨模块引用仅允许通过各子包公开门面（`__init__.py`、`contracts.py`、`service.py`），禁止跨模块直接导入内部算法引擎文件。

## 2. SQLite WAL 持久化表结构

| 表名 | 主键 | 关键字段 | 跨模块状态传播作用 |
| --- | --- | --- | --- |
| `sop_revisions` | `rev_id` | `doc_id`, `workshop_unit`, `ex_zone`, `min_clearance`, `effective_from`, `effective_to`, `status`, `lock_version`, `body` | 规程版本与生效时间窗权威数据源 |
| `superseded_tombstones` | `rev_id` | `doc_id`, `replaced_by_rev_id`, `reason`, `superseded_at` | 记录已废止修订版，驱动检索期强制剔除 |
| `operators` | `operator_id` | `role`, `clearance_level`, `authorized_units_json`, `certifications_json`, `temporary_suspended`, `lock_version` | 操作员岗位密级、持证及临时停岗状态 |
| `acl_rules` | `rule_id` | `rule_kind`, `effect`, `priority`, `role`, `workshop_unit`, `ex_zone`, `required_cert`, `reason_code`, `lock_version` | 显式优先级权限仲裁规则表 |
| `retrieval_cache` | `cache_key` | `normalized_query`, `operator_id`, `policy_epoch_digest`, `payload_json`, `invalidated` | 绑定纪元摘要的检索结果缓存，版本或权限变更时自动失效 |
| `safety_transcripts` | `transcript_id` | `session_id`, `operator_id`, `verdict`, `reason_code`, `policy_epoch_digest`, `cache_hit`, `calibrated_confidence`, `prev_hash`, `record_hash` | 篡改可检测的安全审计笔录链 |

## 3. 版本与权限跨模块传播协议

1. **纪元摘要计算**：`policy_epoch_digest = SHA256(config_digest || sop_revisions || superseded_tombstones || operators || acl_rules)[:24]`。
2. **乐观锁写事务**：`supersede_revision_tx` 与 `update_operator_tx` 均在 SQLite `BEGIN IMMEDIATE` 中验证 `lock_version == expected_lock_version`，更新成功时 `lock_version + 1` 并立即执行 `UPDATE retrieval_cache SET invalidated = 1 WHERE invalidated = 0`。
3. **缓存读取强校验**：读取缓存同时校验 `cache_key`（含 `acl_context_digest` 与最新 `policy_epoch_digest`）及 `invalidated == 0`，杜绝返回废止规程或旧权限下的陈旧答复。

## 4. HTTP API 契约

| 方法与路径 | 请求体 / 查询参数 | 成功响应 | 错误码 |
| --- | --- | --- | --- |
| `GET /healthz` | 无 | `200` `{status, journal_mode, policy_epoch_digest, cache_stats}` | — |
| `GET /routes` | 无 | `200` `{routes: [...]}` | — |
| `POST /api/ask` | `{session_id, operator_id, query, query_time?, history?}` | `200` `ShiftQueryResponse`（含 `verdict`, `reason_code`, `cited_rev_ids`, `clause_traces`, `record_hash`） | `400` 缺字段，`404` 未知操作员 |
| `POST /api/supersede` | `{old_rev_id, expected_lock_version, reason, new_revision?}` | `200` `SupersedeReceipt` | `400` 缺字段，`409` 乐观锁冲突或时间窗重叠 |
| `POST /api/roles` | `{operator_id, expected_lock_version, role?, clearance_level?, temporary_suspended?}` | `200` 更新回执与新纪元摘要 | `400` 缺字段，`409` 乐观锁冲突 |
| `GET /api/revisions` | `?doc_id=...` | `200` `{revisions, tombstones, window_conflicts}` | — |
| `GET /api/transcripts` | `?limit=30&session_id=...` | `200` `{count, chain_verification, transcripts}` | — |

## 5. 裁决与原因码枚举

- `GROUNDED_ANSWER` / `VERIFIED_ACTIVE_SOP`：通过权限校验、现行有效规程核验、温度校准及逐句溯源的可执行答复。
- `DENIED_BY_ACL` / `DENY_OPERATOR_TEMP_SUSPENDED` | `DENY_EX_ZONE_NO_CERT` | `DENY_CLEARANCE_INSUFFICIENT` | `DENY_NO_WHITELIST_MATCH`：岗位、防爆区持证或临时停岗权限拦截。
- `REFUSED_UNGROUNDED_HAZARD` / `HAZARDOUS_OPERATION_UNGROUNDED`：检测到高危违规操作意图（短接联锁、强行开阀等），显式拒答。
- `REFUSED_INSUFFICIENT_EVIDENCE` / `OOD_EQUIPMENT_OR_LOW_SUPPORT` | `NO_ACTIVE_AUTHORIZED_EVIDENCE`：OOD 设备位号或校准置信度低于安全阈值，显式拒答。

## 6. 班组交付答复契约（`ShiftQueryResponse.answer_text`）

1. **一份答复**：`POST /api/ask` 与 `cli ask` 每轮只产出一条 `answer_text`（逐句溯源的可执行规程条款，或一条安全拒答/授权引导）；`cli ask --reply-only` 仅打印该文本。
2. **先版本后权限**：编排顺序固定为 M2 改写 → M5 全量剔除 → M3 仲裁现行 chunk → M8 关联补全 → M4 召回 → M6 核验 → M7 笔录。
3. **越权对外脱敏**：凡 `DENIED_BY_ACL`（含停岗、防爆区无证、密级不足、白名单不匹配），`answer_text` 统一为「无法提供该规程内容……」+ 联系本班值班长（车间值班室）提交工段/防爆区授权申请的路径（文案由 `configs/sop_policy.json -> access_reply` 配置）。工段标识、`zone_*`、规则编号（`RULE-*`）、原因码（`DENY_*`）、操作员 ID 只保留在结构化 `reason_code` 与内部哈希链笔录 `payload.acl_audit` 中，不得进入 `answer_text`。
4. **关联阀泵补全（M8）**：仅当查询含指代/关联请求信号时触发；锚点取原始查询位号与共指替换目标；关联阀泵只从「已通过 M5 且通过 M3」的 chunk 的 `【适用设备】` 表抽取（`FV/XV/TV/NV/P-*`）。补全后的查询重跑 M4 混合召回，`association_expansion.ranking_changed` 记录前后全量序；锚点设备所属规程族在基线序中的最佳证据块被稳定钉回 `retrieval_order[0]`（`anchor_kept_first=true`），补全不得把问到的设备挤出首条。响应新增 `association_expansion` 与 `retrieval_order` 两个可观测字段，并原样写入笔录 payload 的 `association` 段。
5. **验收包**：`sample_data/shift_delivery_cases.json` + `cli shift-delivery` 以 5 个用例固化上述契约（含「废止旧版写到无权工段」陷阱与排序不变量），全部检查通过时退出码 0。
