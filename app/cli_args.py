import argparse
import os

from app.domain.contracts import PROFILE


def parser():
    root = argparse.ArgumentParser(prog="python3 -m app", description=PROFILE["summary"])
    root.add_argument("--db", default=os.environ.get("CATALOG_DB", "data/catalog.sqlite3"),
                      help="SQLite state file")
    root.add_argument("--actor", default="local-operator")
    root.add_argument("--role", choices=("editor", "publisher", "viewer"), default="publisher")
    commands = root.add_subparsers(dest="command", required=True)
    for name, help_text in {
        "seed": "Load the local sample data", "profile": "Print fields and operation names",
        "demo": "Run the sample catalog and query cases",
        "walkthrough": "Verify a release transition and persistence in a temporary database", "status": "Check database and active generation",
        "releases": "Inspect release and policy history",
    }.items():
        commands.add_parser(name, help=help_text)
    search = commands.add_parser("search", help="Run a query from JSON")
    search.add_argument("input")
    search.add_argument("--observe", action="store_true")
    preview = commands.add_parser("preview", help="Preview a staged policy on a draft snapshot")
    preview.add_argument("input")
    for name in ("ingest", "stage", "publish", "rollback", "operate"):
        edit = commands.add_parser(name, help="Apply a versioned JSON change")
        edit.add_argument("input")
        edit.add_argument("--key", required=True, help="Retry key, unique per actor")
    responses = commands.add_parser("feedback", help="Record feedback on a visible result")
    responses.add_argument("input")
    metrics = commands.add_parser("measurements", help="Read indicators for a released version")
    metrics.add_argument("generation", type=int)
    changes = commands.add_parser("deltas", help="Page through staged change metadata")
    changes.add_argument("--after", type=int, default=0)
    changes.add_argument("--ceiling", type=int)
    changes.add_argument("--limit", type=int, default=25)
    events = commands.add_parser("audit", help="Read the mutation trail")
    events.add_argument("--after", type=int, default=0)
    handover = commands.add_parser("handover", help="交班统计：旧/新版转盘指引拒领占比同刻读数")
    handover_report = commands.add_parser("handover-report",
                                          help="交班统计：旧/新版转盘指引拒领占比同刻读数")
    handover_seed = commands.add_parser("handover-seed",
                                        help="载入平洲交班情景（旧指引10001次、新指引10000次）")
    handover_seed.add_argument("--with-pending", action="store_true",
                               help="同时放入登记员手中待补登的旧版回执（pending，暂不计入）")
    handover_register = commands.add_parser("handover-register",
                                            help="补登一张拒领回执（按回执编号幂等，断线重试不重复计数）")
    handover_register.add_argument("input")
    handover_register.add_argument("--key", default=None,
                                   help="重试幂等键；缺省时按回执编号派生")
    handover_receipts = commands.add_parser("handover-receipts",
                                            help="列出已入账拒领回执，与笔数逐张核对")
    handover_receipts.add_argument("--version", choices=("old", "new"), default=None)
    handover_receipts.add_argument("--limit", type=int, default=200)
    serve = commands.add_parser("serve", help="Start the standard-library HTTP service")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", default=8000, type=int)
    serve.add_argument("--seed", action="store_true")
    return root
