# 规则和回归索引

## 功能模块

| 模块 | 使用者动作 | 入口 | 核心文件 | 回归测试 |
|---|---|---|---|---|
| M1 handoff_terms | 组合词条按业务域和有效期解析，再沿别名展开。 | `handoff_terms.service` | `src/dentroute/handoff_terms/rewrite.py` `src/dentroute/handoff_terms/contracts.py` | `tests/test_handoff_terms.py` |
| M2 courier_routes | 维护倒排索引，并把业务域的独立召回与词语召回做秩融合。 | `courier_routes.service` | `src/dentroute/courier_routes/retrieval.py` `src/dentroute/courier_routes/contracts.py` | `tests/test_courier_routes.py` |
| M3 laboratory_corridors | 按取件点到加工所走廊的最短交接时间召回 | `laboratory_corridors.service` | `src/dentroute/laboratory_corridors/transitions.py` `src/dentroute/laboratory_corridors/contracts.py` | `tests/test_laboratory_corridors.py` |
| M4 pickup_deadlines | 校验截单后剩余时间能否覆盖保管交接 | `pickup_deadlines.service` | `src/dentroute/pickup_deadlines/decisions.py` `src/dentroute/pickup_deadlines/contracts.py` | `tests/test_pickup_deadlines.py` |
| M5 route_custody | 校验义齿返工包的交接标签与交接方资格 | `route_custody.service` | `src/dentroute/route_custody/decisions.py` `src/dentroute/route_custody/contracts.py` | `tests/test_route_custody.py` |
| M6 route_embargo | 调度冻结优先于距离和预计时效 | `route_embargo.service` | `src/dentroute/route_embargo/decisions.py` `src/dentroute/route_embargo/contracts.py` | `tests/test_route_embargo.py` |
| M7 pickup_offer | 按交付门槛生成业务动作，附参考数据和诊断。 | `pickup_offer.service` | `src/dentroute/pickup_offer/publication.py` `src/dentroute/pickup_offer/contracts.py` | `tests/test_pickup_offer.py` |
| M8 batch_commitment | 急件词命中专线后签发次日批次承诺清单：预留位、淘汰补位、诊所去重计数、最早截止签发。 | `batch_commitment.service`（由 `pickup_offer.publication` 在急件查询时调用，`desk.lookup` 汇总 `batch` 应答） | `src/dentroute/batch_commitment/planner.py` `src/dentroute/batch_commitment/contracts.py` `src/dentroute/batch_commitment/service.py` | `tests/test_batch_commitment.py` |

## 边界回归

| 编号 | 业务边界 | 处理位置 | 测试 |
|---|---|---|---|
| TRAP-54 | 更新词条后下一次检索使用新展开。 | `src/dentroute/handoff_terms/rewrite.py` | `tests/test_handoff_terms.py::TestBusinessRules::test_replacement_drops_previous_expansion` |
| TRAP-50 | 两个召回通道用名次合并，重复候选未重复占位。 | `src/dentroute/courier_routes/retrieval.py` | `tests/test_courier_routes.py::TestBusinessRules::test_reciprocal_ranking` |
| TRAP-42 | 未来版本及撤回记录被排除。 | `src/dentroute/courier_routes/retrieval.py` | `tests/test_courier_routes.py::TestBusinessRules::test_visibility_clock` |
| TRAP-43 | 没有可交付候选时给出空动作和原因。 | `src/dentroute/pickup_offer/publication.py` | `tests/test_pickup_offer.py::TestBusinessRules::test_empty_decision` |
| TRAP-53 | 同条业务记录重放时其他写请求不会改写结果；重排在预期版本中确定。 | `src/dentroute/desk.py` | `tests/test_release_lifecycle.py::TestReleaseLifecycle::test_request_does_not_inherit_previous_candidates` |
| TRAP-26 | 两个调用方不能用同一旧版本各自推进发布。 | `src/dentroute/desk.py` | `tests/test_release_lifecycle.py::TestReleaseLifecycle::test_stale_revision_does_not_publish` |
| TRAP-14 | 同一批内重复业务键被一并隔离。 | `src/dentroute/handoff_terms/service.py` | `tests/test_handoff_terms.py::TestBusinessRules::test_reject_duplicate_references` |
| TRAP-20 | 存在环时只保留已经确定的最短合法路径。 | `src/dentroute/laboratory_corridors/transitions.py` | `tests/test_laboratory_corridors.py::TestBusinessRules::test_transfer_cycle` |
| TRAP-23 | 档期结束端点不能排入新任务。 | `src/dentroute/pickup_deadlines/decisions.py` | `tests/test_pickup_deadlines.py::TestBusinessRules::test_exclusive_end` |
| BATCH-1 | 别名展开配额满 18 即截断；普通备线召回排位反超也不能拿走急件专线的预留位。 | `src/dentroute/handoff_terms/rewrite.py` `src/dentroute/batch_commitment/planner.py` | `tests/test_batch_commitment.py::TestBatchCommitmentEndToEnd::test_dedicated_committed_with_clinic_dedup_and_earliest_deadline` |
| BATCH-2 | 专线被冻结/资格/交接时限淘汰时，由召回排位最靠前的合格普通线补位，并登记淘汰原因。 | `src/dentroute/batch_commitment/planner.py` | `tests/test_batch_commitment.py::TestBatchCommitmentEndToEnd::test_embargo_elimination_fills_next_ordinary`、`test_custody_qualification_elimination_fills_next_ordinary`、`test_handover_deadline_elimination_fills_next_ordinary` |
| BATCH-3 | 所有线都不合格时批次留空并给出 no_action，不伪造承诺。 | `src/dentroute/batch_commitment/service.py` | `tests/test_batch_commitment.py::TestBatchCommitmentEndToEnd::test_all_lines_eliminated_leaves_empty_batch` |
| BATCH-4 | 签收点按诊所去重计数，同一诊所跨路线只算一个；批次截止取最早值且严格晚于查询时刻。 | `src/dentroute/batch_commitment/planner.py` | `tests/test_batch_commitment.py::TestClinicSignOffCounting`、`TestEarliestDeadline`、`TestReservationSelection::test_dedicated_at_clock_boundary_falls_back` |
