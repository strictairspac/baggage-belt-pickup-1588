# HTTP 字段

启动前设置 CATALOG_VIEWER_TOKEN、CATALOG_EDITOR_TOKEN 和 CATALOG_PUBLISHER_TOKEN，三个值须各不相同且至少 24 字符。
通过 Authorization: Bearer … 传递凭据。服务监听回环地址时，可直接从同机调用。各角色可用 CATALOG_<ROLE>_ACTOR 绑定稳定业务账号。

| 方法 | 路径 | 输入或作用 |
|---|---|---|
| GET | /healthz | 运行时版本、SQLite 日志模式和当前发布 |
| GET | /v1/profile | 项目场景、查询样例和操作名称 |
| POST | /v1/search | query 对象和可选 observe 布尔值，记录曝光后返回 impression_id |
| POST | /v1/feedback | impression_id、item_id、event |
| GET | /v1/deltas | after、ceiling、limit，游标页只含变更元数据 |
| GET | /v1/releases | 版本、策略摘要和草稿状态 |
| POST | /v1/preview | revision、可选 examples 数组 |
| POST | /v1/ingest | 一个或多个具备 id 和单调 sequence 的 events |
| POST | /v1/stage | policy 对象 |
| POST | /v1/publish | revision、expected_generation、可选校验字段 |
| POST | /v1/rollback | expected_generation、target_generation |
| POST | /v1/operate | command、payload、expected_generation |
| GET | /v1/audit | after |
| GET | /v1/measurements | generation |
| GET | /v1/handover | 交班读数：两版指引发放数、已确认拒领笔数、精确占比差与调派结论（别名 `/v1/handover/report`、`/v1/shift-handover`） |
| GET | /v1/handover/receipts | 已入账拒领回执清单，可选 `version=old|new`、`limit`（别名 `/v1/shift-handover/receipts`） |
| POST | /v1/handover/receipts | 补登一张拒领回执：`receipt_id`、`version`（old/new 或 旧版/新版）、可选 `guidance_seq`、`note`；按回执编号幂等（别名 `/v1/handover/register`、`/v1/shift-handover/register`） |
| POST | /v1/handover/seed | 载入交班情景（10001/10000 次指引、各 1 张回执），可选 `with_pending=true` 预置待确认旧回执 |

变更请求需指定 Idempotency-Key。同账号使用相同键重放内容会读回原结果。换内容须换键。
输入错误、未授权、版本冲突分别返回 400、401/403、409。错误响应带 error 和 message。

## 交班统计与拒领回执

`GET /v1/handover` 的笔数（`versions.<old|new>.issued/refusals` 与 `counts`）、
回执清单和 `comparison` 中的占比变化来自同一个 SQLite 读事务快照，对应同一刻的账。
比率使用精确分数比较（`rate_exact`、`relative_change_exact`、
`rate_difference_exact`），同时给出全精度浮点与足够多位的百分比文本；
`direction` 仅在两版比率精确相等时为 `equal`，此时 `decision.mobile_post_to` 为 `null`
并报持平。初始情景（旧 1/10001、新 1/10000）为 `new_higher`，相对变化恰为 `1/10000`
（0.01%）；补登旧版回执后（旧 2/10001）翻为 `new_lower`，`mobile_post_to=old`。

补登以 `receipt_id` 为业务幂等键：同一回执的断线重试（无论是否复用
Idempotency-Key、是否并发）只计一次；同编号不同内容返回 409。`status=pending` 的
在途回执不计入拒领，经同一补登接口确认后才计入。四个柜台并发读数走聚合索引，
最慢查询预算 400ms。读接口对 viewer 开放，补登/播种需要 editor 或 publisher。

## 变更发布

导入采用按记录单调递增的序列号。同序列重放只允许内容完全相同。撤回使用 withdrawn=true。
把一页的 ceiling 和返回的 after 带到下一页，可以稳定遍历一次相同的草稿输入区间。

线上返回 generation、revision 和 snapshot，可复核实际使用的发布、策略和文档快照。
预览在同一事务上读取草稿输入和策略。发布可以比较 expected_high_water、expected_checksum 或 expected_preview_checksum。
同时指定 examples 和 require_match=true 时，发布要求每条业务样例命中预期首条结果。
发生写竞争时，先读当前发布，再由操作人决定是否重新提交。

回滚使用目标历史版本的成员范围，在里面使用现行记录和现行策略。已撤回的数据继续保持撤回。

可观察查询把命中结果挂到当时的 generation。回执只接受实际曝光的条目及同一身份，重复事件计一次。

如果导入草稿或回滚后的在线成员范围与输入不一致，业务操作返回版本冲突。发布员明确发布后，业务操作才会继续。
