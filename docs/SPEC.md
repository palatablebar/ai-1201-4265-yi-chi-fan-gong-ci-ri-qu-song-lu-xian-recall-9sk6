# 义齿返工次日取送路线召回接口与数据契约

取送路线索引与走廊召回 → 承接时窗 → 冻单覆盖 → 取送承诺单。同一查询固定读一个 SQLite 版本。配置表不变时，发布复用之前的模块版本；倒排只复制原有效切片并替换受影响的键。

## 业务请求

- `POST /api/promise-handoff` 接受 `query`、`scope`、`limit`、`facts` 及可选 `thread`。`query` 最长 480 个字符，结果量上限 20。样本业务字段为 `pickup_from`, `pickup_at`, `handoff_grade`, `max_courier_minutes`, `minimum_signed_stops`, `min_prep_minutes`。
- 查询命中急件标记词（默认 `急件`，可由 `batch_commitment` 配置的 `markers` 覆盖）时，同一业务路径额外签发**次日批次承诺清单**：应答顶层与 `context.batch_commitment` 各带一份 `batch` 清单（内容相同），普通查询则给出 `mode=standard` 的汇总清单。清单包含 `mode`、`status`（`issued`/`withheld`）、`issuable`、`deadline`（所选路线中最早的承诺截止）、`deadline_ref`、`seconds_to_deadline`、`sign_off`（按诊所去重的签收点计数）、`items`、`roles`、`urgent` 与 `reservation`。预留位规则：急件词命中的唯一专线占预留位（`urgent_dedicated`，即使秩融合召回排位被普通备线反超也保持首位）；专线在交接时限（`handoff_cutoff`/`missing_window`/`batch_deadline_expired`）、资格（`custody_class`）或冻结（`handoff_frozen`）上被淘汰时，由召回排位最靠前的下一条合格普通线以 `urgent_slot_fallback` 补位（`outcome=ordinary_fallback`，登记 `elimination_reason` 与 `replacement_ref`）；没有合格普通线时 `result` 为空、`context.decision` 为 `promise-handoff_no_action`、清单 `outcome=vacant`。批次截止严格晚于查询时刻（`deadline > at`，边界相等不可签发）。签收诊所身份取自路线的 `signed_clinics`/`clinic_codes` 等列表字段或结构化签收记录，同一诊所在多条路线中只计一次，并在 `sign_off.shared_clinics` 给出重复清单。
- `POST /api/releases` 接受 `command`、`expected`、`reason`、按模块传递的 `operations`、`withdrawals` 或独立 `restore`。每项变更全量替换同键记录，`{"ref":"物料标识","delete":true}` 删除原记录。相同命令重试返回原回执；以同一标识提交不同内容返回 409。
- `GET /api/status` 返回已提交的版本号、当前模块摘要和最近 15 次发布。每条查询也记录版本、请求者和结果数量。有效期及窗口为 `[starts, ends)`，时间字段按 UTC 秒处理，样本用独立重放时钟。
- 结果信用度与候选筛选属于业务规则。主要文本通道以标题、别名和原文的命中权重结合当前可见集合的逆文档频率打分；另一条按业务字段独立召回。秩融合对每路第 r 位累加 `权重 / (常数 + r)`，同分按记录号。窗口、权限、禁用和版本条件仍能淘汰命中项。

## 发布表字段

| 模块表 | 职责 | 字段 |
|---|---|---|
| `handoff_terms` | 组合词条按业务域和有效期解析，再沿别名展开。 | `form`, `expansions`, `scope`, `priority` |
| `courier_routes` | 维护倒排索引，并把业务域的独立召回与词语召回做秩融合。 | `label`, `group`, `field`, `keywords`, `location_code`, `quality`, `hub`, `pickup_starts`, `handoff_by`, `custody`, `route_duration`, `tray_positions`, `temperature_band`, `signed_stops`, `corridor_walk`, `vehicle_margin`, `route_drift`, `release_clock`, `pack_time`, `remaining_handoff`, `shuttle_wait`, `tamper_seals`, `lab_gates`, `turning_space`, `chain_grade`, `freezer_pending`, `handoff_agents`, `return_delay`, `lockdown_reach` |
| `laboratory_corridors` | 按取件点到加工所走廊的最短交接时间召回 | `origin`, `target`, `cost`, `cap` |
| `pickup_deadlines` | 校验截单后剩余时间能否覆盖保管交接 | `start_field`, `end_field`, `span`, `cutoff` |
| `route_custody` | 校验义齿返工包的交接标签与交接方资格 | `offers`, `requires`, `unknown` |
| `route_embargo` | 调度冻结优先于距离和预计时效 | `target`, `mode`, `why` |
| `pickup_offer` | 按交付门槛生成业务动作，附参考数据和诊断。 | `group_cap`, `min_score` |
| `batch_commitment` | 次日批次承诺清单的急件标记词、预留名额与配额；可选发布阶段，不进入七模块版本摘要。 | `markers`, `reserved_slots`, `group_cap`, `min_score` |
| `courier_routes` 签收诊所扩展 | 路线可携带签收诊所身份列表供批次去重计数。 | `signed_clinics`, `sign_clinics`, `clinic_codes`, `stop_clinics`, `clinics`（任何名字含 `clinic` 的列表字段同样按标签接收） |

## 异常与恢复

单行时间区间倒置、重复业务键、已删除记录重复删或同一作用域内规则重叠时，发布回执登记原因码，保留同批其他有效变更。
通过 `restore` 指向已提交版本，系统提交一个新的发布号。撤回登记及当前的权限或禁用表继续生效，可由发布者单独调整。
查询降级统一由相同业务路径输出。无匹配时 `result` 为空，`context.decision` 返回带 `no_action` 的结论。
