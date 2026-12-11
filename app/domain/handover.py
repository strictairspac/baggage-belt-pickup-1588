"""交班统计领域入口。

核心实现位于 :mod:`app.handover`；本模块按领域分层约定再导出常用名称，
使 ``from app.domain.handover import ...`` 与 ``from app.handover import ...``
两种导入方式都可用。
"""

from app.handover import (
    NEW,
    OLD,
    PENDING_OLD_RECEIPT_ID,
    QUERY_BUDGET_SECONDS,
    VERSION_LABELS,
    HandoverLedger,
    HandoverService,
    ShiftHandoverService,
    build_report,
    compare_versions,
    ensure_meta,
    format_percent,
    install_scenario,
    list_receipts,
    make_service,
    normalize_version,
    parse_receipt,
    rate_view,
    record_receipt,
    register_receipt,
    seed_narrative,
    seed_scenario,
)

__all__ = [
    "NEW",
    "OLD",
    "PENDING_OLD_RECEIPT_ID",
    "QUERY_BUDGET_SECONDS",
    "VERSION_LABELS",
    "HandoverLedger",
    "HandoverService",
    "ShiftHandoverService",
    "build_report",
    "compare_versions",
    "ensure_meta",
    "format_percent",
    "install_scenario",
    "list_receipts",
    "make_service",
    "normalize_version",
    "parse_receipt",
    "rate_view",
    "record_receipt",
    "register_receipt",
    "seed_narrative",
    "seed_scenario",
]
