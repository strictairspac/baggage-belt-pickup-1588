# 平洲换乘站·行李转盘补扫

抵达大厅的转盘扫码器会离线缓存。工作人员向领取柜台提供最后可信转盘，需复核补传事件时间并拦截同刻矛盾。

交接结果为带实际扫描时刻、入库延迟和冲突处理状态的领取转盘指引。

## 本地运行

使用 Python 3.11.2。应用只依赖标准库，SQLite 以 WAL 模式保存状态。
在新数据文件上运行演示。命令接受 JSON 文件，也可使用 `-` 从标准输入读取。

```sh
python3 -m app walkthrough
python3 -m unittest
```

逐步执行同一流程时，使用一个新的 SQLite 文件。

```sh
export CATALOG_DB=data/example.sqlite3
python3 -m app seed
python3 -m app demo
python3 -m app --actor demo-viewer --role viewer search examples/query.json
python3 -m app --actor demo-viewer --role viewer search examples/dirty-query.json
python3 -m app operate examples/operation.json --key sample-operation
python3 -m app --actor demo-viewer --role viewer search examples/after-query.json
python3 -m app deltas --limit 4
```

正常样例首条结果为 `BELT-4`。异常样例结果为空或需澄清。
可在已配置 pytest 的测试环境中运行 `pytest -q`。

## 平洲站交班统计（旧版/新版转盘指引拒领占比）

交班时在两个回访组之间调派机动岗：旧指引上个班次发放 10001 次、新指引 10000 次，
已入账拒领回执各 1 张；谁的拒领占比精确更高，机动岗就去谁那边。登记员另有一张
已核实、正在补登的旧版拒领回执（`examples/handover-old-receipt.json`），确认后旧版
拒领笔数变为 2，调派去向由新版翻为旧版。

```sh
export CATALOG_DB=data/handover.sqlite3
python3 -m app handover-seed            # 载入 10001/10000 次指引与各 1 张回执
python3 -m app handover                 # 同一快照内报笔数、精确占比差与调派结论
python3 -m app handover-register examples/handover-old-receipt.json --key old-0002
python3 -m app handover                 # 补登确认后：旧 2/10001 > 新 1/10000，派旧版
python3 -m app handover-register examples/handover-old-receipt.json --key old-0002  # 重试不重复计数
python3 -m app handover-receipts --version old
```

读数契约（`app/handover.py`，测试见 `tests/test_handover.py`）：

- **精确比较**：比率用 `fractions.Fraction` 交叉相乘，输出精确分子/分母与全精度浮点；
  `1/10001` 与 `1/10000` 的差不会被 `round(..., 6)` 抹成零。初始读数为新版相对旧版
  高 `1/10000 = 0.01%`（绝对差 `1/100010000`）；补登后新版相对旧版为 `-9999/20000`
  （低 49.995%）。只有精确相等才报“持平”（`direction=equal`、`mobile_post_to=null`）。
- **同一刻的账**：笔数、回执数与占比变化在同一个 SQLite 读事务快照内计算，报告带
  `snapshot.ledger_revision` 与 `same_instant=true`。
- **回执幂等**：`receipt_id` 是业务唯一键；同键重放读回原结果，异键/并发重试命中同一
  回执只返回 `duplicate`，绝不重复计入。同编号不同内容返回 409。
- **并发与耗时**：两万多条指引的聚合计数走 `(version, seq)` 主键与
  `(version, status)` 索引；四个柜台并发读数的端到端最慢耗时实测约数毫秒，
  预算上限 400ms（测试 `CounterConcurrencyPerformanceTests` 强制断言）。
- **权限与 HTTP**：`viewer`（柜台）可 `GET /v1/handover` 读数；`editor`/`publisher`
  （登记员/值班长）可 `POST /v1/handover/receipts` 补登，支持 `Idempotency-Key`。
  路由别名：`/v1/handover/report`、`/v1/shift-handover`、
  `POST /v1/handover/register`、`POST /v1/handover/seed`、`GET /v1/handover/receipts`。
  `handover-seed --with-pending` 可预置那张待确认的旧版回执（pending 不计入）。

## 业务流程

- 核对批次的开放领取时间。
- 按扫码时刻与入库时刻读取可见事件。
- 超过新鲜期转人工核查。
- 按设备日志补传脱机场景的扫描。
- 柜台按新发布版本更正领取指引。

## HTTP 服务

通过环境变量传入三枚不同、长度至少 24 位的 ASCII 令牌。
`viewer` 可查询和反馈，`editor` 可导入和预演，`publisher` 可发布、回滚和审计。
`CATALOG_DB` 指定本地 SQLite 文件。`CATALOG_PORT` 可覆盖 Compose 的宿主机端口。

```sh
export CATALOG_VIEWER_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export CATALOG_EDITOR_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export CATALOG_PUBLISHER_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
docker compose up --build -d
```

默认 Compose 端口为 19918，健康检查为 `/healthz`。本地可运行 `python3 -m app serve --seed`。
可用接口见 [HTTP 字段](docs/http.md)，同页列出上线与回滚规则。

## 目录结构

```text
app/                  Python 应用入口、命令和 HTTP 服务
  access.py           三角色授权与请求身份
  cli*.py             JSON 子命令、输入解析和错误退出
  http_api.py         ThreadingHTTPServer 与请求并发上限
  protocol.py         版本化 HTTP 路由及 JSON 请求边界
  db.py / schema.py   SQLite WAL 初始化、事务和表约束
  inventory.py        有序输入、软撤回与草稿快照
  postings.py         版本化倒排词项及增量更新
  releases.py         发布代次、校验与回滚
  release_checks.py   样例预演及校验签名
  search.py           请求读取固定代次并分发给领域引擎
  mutations.py        在同一事务内执行领域操作和重新发布
  feedback.py        曝光与反馈登记
  journal.py         幂等回执和审计事件
  handover.py        交班拒领占比：精确比率、同快照读数、回执幂等补登与情景播种
  domain/            本业务查询、写入规则与演示数据
    contracts.py    项目约定、演示数据和可用操作
    engine.py       在线检索、推荐或答案选择
    workflow.py     业务变更校验及生成记录变更
    scans.py         查询和写入共用的业务规则
    handover.py      交班统计领域再导出入口
tests/               unittest 业务规则、并发、发布与端到端测试
  test_handover.py   交班精度、同快照、幂等重试、四柜台 400ms 与 CLI/HTTP 端到端
examples/            正常查询、异常查询、上线操作与交班补登回执 JSON
docs/                HTTP 合约和发布运行说明
Dockerfile           固定到 Python 3.11.2 的基础镜像
compose.yaml         API 服务和 SQLite 命名卷
requirements.txt     空依赖清单
pyproject.toml       工程元数据和可选 pytest 发现配置
```
