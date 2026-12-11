"""平洲站交班统计：旧版/新版转盘指引拒领占比的同刻对账。

业务约定（来自交班任务）：

* 旧版指引上个班次发放 10001 次、新版 10000 次，已入账拒领回执各 1 张。
* 交班读数必须报出新版相对旧版拒领占比的高低与变化幅度，
  变化幅度的相对误差不得超过 1%；只有精确相等才允许报“持平”。
  因此比率一律用 :class:`fractions.Fraction` 精确比较，浮点只作展示，
  绝不使用 ``round(rate, 6)`` 之类会把 1/10000 与 1/10001 的差异抹成零的做法。
* 每个柜台看到的笔数与占比变化必须来自同一刻的账：
  :func:`build_report` 在调用方开启的单个 SQLite 读事务快照内完成
  全部计数与比较。
* 拒领回执以业务回执编号 ``receipt_id`` 为唯一键；断线重试无论是否
  携带幂等键、是否并发，都不会把同一张回执计入两次。
* 两万多条指引的计数走 ``version`` 聚合索引，四个柜台并发读数的
  最慢查询预算为 400 毫秒。
"""

from decimal import Decimal, getcontext
from fractions import Fraction
from datetime import datetime, timezone
import os
import sqlite3

from app import journal
from app.db import Store
from app.errors import BusinessError, Conflict
from app.jsoncodec import digest, integer, object_value, text

OLD = "old"
NEW = "new"
VERSIONS = (OLD, NEW)

VERSION_LABELS = {
    OLD: "旧版转盘指引",
    NEW: "新版转盘指引",
}

#: 交班留给柜台报数的最慢查询预算（秒）。
QUERY_BUDGET_SECONDS = 0.400

#: 交班情景的标准编号，examples/handover-old-receipt.json 与之一致。
NARRATIVE_OLD_RECEIPT_ID = "PINGZHOU-OLD-RCPT-20261211-0001"
NARRATIVE_NEW_RECEIPT_ID = "PINGZHOU-NEW-RCPT-20261211-0001"
PENDING_OLD_RECEIPT_ID = "PINGZHOU-OLD-RCPT-20261211-0002"

NARRATIVE = {
    OLD: {"issued": 10001, "refusals": 1, "receipt_seq": 4271},
    NEW: {"issued": 10000, "refusals": 1, "receipt_seq": 8899},
}

_VERSION_ALIASES = {
    "old": OLD, "old_version": OLD, "old-version": OLD, "old version": OLD,
    "old_guide": OLD, "old-guide": OLD, "old_guidance": OLD,
    "old-guidance": OLD, "old_guide_version": OLD, "legacy": OLD,
    "old_edition": OLD, "old_edition_version": OLD,
    "旧": OLD, "旧版": OLD, "旧指引": OLD, "旧版指引": OLD,
    "旧版转盘指引": OLD, "旧版转盘": OLD, "1": OLD, 1: OLD,
    "new": NEW, "new_version": NEW, "new-version": NEW, "new version": NEW,
    "new_guide": NEW, "new-guide": NEW, "new_guidance": NEW,
    "new-guidance": NEW, "new_guide_version": NEW, "current": NEW,
    "new_edition": NEW, "new_edition_version": NEW,
    "新": NEW, "新版": NEW, "新指引": NEW, "新版指引": NEW,
    "新版转盘指引": NEW, "新版转盘": NEW, "2": NEW, 2: NEW,
}

_RECEIPT_ID_KEYS = ("receipt_id", "receipt_no", "receipt_number",
                    "receipt", "serial", "id")
_VERSION_KEYS = ("version", "guide_version", "guidance_version",
                 "guide", "guidance", "edition", "group", "track",
                 "version_code")
_SEQ_KEYS = ("guidance_seq", "guidance_sequence", "issue_seq",
             "sequence", "seq")
_NOTE_KEYS = ("note", "reason", "remark", "memo")

getcontext().prec = 40


# ---------------------------------------------------------------------------
# 纯计算：精确比率与高低比较
# ---------------------------------------------------------------------------

def exact_pair(value):
    """把 Fraction 转成可 JSON 序列化的精确分子/分母。"""
    fraction = value if isinstance(value, Fraction) else Fraction(value)
    return {"numerator": fraction.numerator, "denominator": fraction.denominator}


def rate_view(refusals, issued):
    """单个版本的拒领占比视图：精确分数 + 全精度浮点展示。"""
    refusals = integer(refusals, "refusals", 0, 10**12)
    issued = integer(issued, "issued", 0, 10**12)
    if issued == 0:
        return {
            "refusals": refusals,
            "refusal_count": refusals,
            "receipt_count": refusals,
            "issued": 0,
            "issued_count": 0,
            "total": 0,
            "rate": None,
            "refusal_rate": None,
            "rate_percent": None,
            "rate_exact": None,
        }
    fraction = Fraction(refusals, issued)
    rate = float(fraction)
    return {
        "refusals": refusals,
        "refusal_count": refusals,
        "receipt_count": refusals,
        "issued": issued,
        "issued_count": issued,
        "total": issued,
        "rate": rate,
        "refusal_rate": rate,
        "rate_percent": float(fraction * 100),
        "rate_exact": exact_pair(fraction),
    }


def format_percent(fraction, digits=12):
    """用 Decimal 输出足够多位的百分比字符串，避免短舍入把微小差异归零。"""
    if fraction is None:
        return None
    scaled = Fraction(fraction) * 100
    decimal = Decimal(scaled.numerator) / Decimal(scaled.denominator)
    return f"{decimal:.{digits}f}%"


def compare_versions(old_refusals, old_issued, new_refusals, new_issued):
    """比较新版相对旧版的拒领占比。

    返回的 ``direction`` 只由精确交叉相乘决定：``new_higher``、
    ``new_lower`` 或 ``equal``；任何展示层舍入都不可能把不等判成持平。
    """
    old_view = rate_view(old_refusals, old_issued)
    new_view = rate_view(new_refusals, new_issued)
    if old_issued == 0 or new_issued == 0:
        comparison = {
            "basis": "new_minus_old",
            "direction": "unknown",
            "verdict": None,
            "equal": False,
            "is_equal": False,
            "rate_difference": None,
            "absolute_difference": None,
            "difference": None,
            "delta": None,
            "rate_difference_exact": None,
            "difference_exact": None,
            "absolute_difference_exact": None,
            "difference_percent_points": None,
            "difference_percent_points_text": None,
            "relative_change": None,
            "relative_change_percent": None,
            "relative_change_exact": None,
            "change_ratio": None,
            "change_rate": None,
            "change_percent": None,
            "magnitude": None,
            "magnitude_percent": None,
            "magnitude_exact": None,
            "headline": "存在尚未发放指引的版本，无法比较拒领占比",
            "precision": {
                "arithmetic": "fractions.Fraction exact cross multiplication",
                "float_relative_error_bound": 1e-15,
                "required_relative_error": 0.01,
                "equality_rule": "exact rational equality only",
            },
        }
        return {"old": old_view, "new": new_view, "comparison": comparison}

    old_rate = Fraction(old_refusals, old_issued)
    new_rate = Fraction(new_refusals, new_issued)
    delta = new_rate - old_rate          # 新版 − 旧版，比值单位，带符号
    if delta > 0:
        direction, verdict = "new_higher", NEW
    elif delta < 0:
        direction, verdict = "new_lower", OLD
    else:
        direction, verdict = "equal", None

    # 相对变化以旧版为基准：(新 − 旧) / 旧。旧版拒领为 0 时无法定义。
    relative = delta / old_rate if old_rate > 0 else None
    magnitude = abs(relative) if relative is not None else None

    if direction == "equal":
        headline = "新版与旧版拒领占比精确相等，交班报持平，机动岗不按占比差异调派"
    elif direction == "new_higher":
        headline = (
            f"新版拒领占比比旧版高 {format_percent(magnitude)}（相对旧版变化幅度）；"
            f"占比绝对差 {format_percent(abs(delta), digits=12)} 个百分点"
            if relative is not None else
            f"新版拒领占比比旧版高 {float(delta):.12g}"
        )
        headline += "，机动岗应去新版回访组"
    else:
        headline = (
            f"新版拒领占比比旧版低 {format_percent(magnitude)}（相对旧版变化幅度），即旧版更高；"
            f"占比绝对差 {format_percent(abs(delta), digits=12)} 个百分点"
            if relative is not None else
            f"新版拒领占比比旧版低 {float(abs(delta)):.12g}"
        )
        headline += "，机动岗应去旧版回访组"

    comparison = {
        "basis": "new_minus_old",
        "direction": direction,
        "verdict": verdict,
        "equal": direction == "equal",
        "is_equal": direction == "equal",
        # 绝对占比差（比值本身，例如 1/100010000）
        "rate_difference": float(delta),
        "absolute_difference": float(abs(delta)),
        "difference": float(delta),
        "delta": float(delta),
        "rate_difference_exact": exact_pair(delta),
        "difference_exact": exact_pair(delta),
        "absolute_difference_exact": exact_pair(abs(delta)),
        "difference_percent_points": float(delta * 100),
        "difference_percent_points_text": format_percent(delta),
        # 相对旧版的变化幅度
        "relative_change": float(relative) if relative is not None else None,
        "relative_change_percent": float(relative * 100) if relative is not None else None,
        "relative_change_exact": exact_pair(relative) if relative is not None else None,
        "change_ratio": float(relative) if relative is not None else None,
        "change_rate": float(relative) if relative is not None else None,
        "change_percent": float(relative * 100) if relative is not None else None,
        "magnitude": float(magnitude) if magnitude is not None else None,
        "magnitude_percent": float(magnitude * 100) if magnitude is not None else None,
        "magnitude_exact": exact_pair(magnitude) if magnitude is not None else None,
        "headline": headline,
        "precision": {
            "arithmetic": "fractions.Fraction exact cross multiplication",
            "float_relative_error_bound": 1e-15,
            "required_relative_error": 0.01,
            "equality_rule": "exact rational equality only",
        },
    }
    return {"old": old_view, "new": new_view, "comparison": comparison}


def decision_for(compared):
    """按“谁的拒领占比高，机动岗就去谁那边”给出调派结论。

    入参为 :func:`compare_versions` 的完整返回
    ``{"old": view, "new": view, "comparison": {...}}``。
    """
    comparison = compared["comparison"]
    old_view, new_view = compared["old"], compared["new"]
    direction = comparison["direction"]
    if direction == "unknown":
        return {
            "rule": "拒领占比更高的一组获得机动岗；数据不足时不调派",
            "mobile_post_to": None,
            "dispatch": None,
            "winner": None,
            "group": None,
            "label": None,
            "tie": False,
            "message": comparison.get("headline", "拒领占比暂不可比"),
        }
    if direction == "equal":
        return {
            "rule": "拒领占比更高的一组获得机动岗；精确相等时报持平",
            "mobile_post_to": None,
            "dispatch": None,
            "winner": None,
            "group": None,
            "label": None,
            "tie": True,
            "message": "两版拒领占比完全相等，交班报持平",
        }
    target = comparison["verdict"]
    label = VERSION_LABELS[target]
    higher = new_view["rate"] if target == NEW else old_view["rate"]
    return {
        "rule": "拒领占比更高的一组获得机动岗",
        "mobile_post_to": target,
        "dispatch": target,
        "winner": target,
        "group": target,
        "label": label,
        "tie": False,
        "higher_rate": higher,
        "message": f"机动岗前往{label}（拒领占比更高）",
    }


# ---------------------------------------------------------------------------
# 版本归一化与回执输入解析
# ---------------------------------------------------------------------------

def normalize_version(value):
    if isinstance(value, int) and not isinstance(value, bool):
        mapped = _VERSION_ALIASES.get(value)
        if mapped is not None:
            return mapped
    if not isinstance(value, str):
        raise BusinessError("version must be old/new（旧版/新版）")
    raw = value.strip()
    candidates = [raw, raw.lower()]
    compact = raw.lower().replace(" ", "_").replace("　", "_").replace("-", "_")
    candidates.extend([compact, compact.replace("_", ""), raw.replace(" ", "")])
    for candidate in candidates:
        mapped = _VERSION_ALIASES.get(candidate)
        if mapped is not None:
            return mapped
    raise BusinessError(f"Unknown guidance version: {value!r}")


def _first(payload, keys):
    for key in keys:
        if key in payload and payload[key] is not None:
            return payload[key]
    return None


def parse_receipt(payload):
    """从多种常见字段名中解析一张回执，返回规范化元组。"""
    payload = object_value(payload, "receipt body")
    raw_id = _first(payload, _RECEIPT_ID_KEYS)
    receipt_id = text(raw_id, "receipt_id", 80) if raw_id is not None else None
    if receipt_id is None:
        raise BusinessError("receipt_id is required")
    raw_version = _first(payload, _VERSION_KEYS)
    if raw_version is None:
        raise BusinessError("version must be 'old' or 'new'")
    version = normalize_version(raw_version)
    raw_seq = _first(payload, _SEQ_KEYS)
    guidance_seq = integer(raw_seq, "guidance_seq", 1, 10**9) if raw_seq is not None else None
    raw_note = _first(payload, _NOTE_KEYS)
    note = text(raw_note, "note", 200) if raw_note is not None else None
    return receipt_id, version, guidance_seq, note


# ---------------------------------------------------------------------------
# 台账读取：同一事务快照内的计数与报告
# ---------------------------------------------------------------------------

def ensure_meta(db):
    db.execute("INSERT OR IGNORE INTO handover_meta(id) VALUES (1)")


def _counts(db):
    issued_rows = db.execute(
        "SELECT version, COUNT(*) AS n FROM handover_guidance GROUP BY version")
    issued = {row["version"]: row["n"] for row in issued_rows}
    receipt_rows = db.execute(
        "SELECT version, COUNT(*) AS n FROM handover_receipts "
        "WHERE status='confirmed' GROUP BY version")
    receipts = {row["version"]: row["n"] for row in receipt_rows}
    pending_rows = db.execute(
        "SELECT version, COUNT(*) AS n FROM handover_receipts "
        "WHERE status='pending' GROUP BY version")
    pending = {row["version"]: row["n"] for row in pending_rows}
    meta = db.execute("SELECT seeded, revision FROM handover_meta WHERE id=1").fetchone()
    return issued, receipts, pending, (meta["revision"] if meta else 0)


def build_report(db, *, as_of=None):
    """构建一次交班读数。

    必须在一个 SQLite 事务（同一个连接）内调用；所有计数来自该事务的
    同一个快照，因此笔数与占比变化严格对应同一刻的账。
    """
    issued, receipts, pending, revision = _counts(db)
    old_i, old_r = issued.get(OLD, 0), receipts.get(OLD, 0)
    new_i, new_r = issued.get(NEW, 0), receipts.get(NEW, 0)
    compared = compare_versions(old_r, old_i, new_r, new_i)
    old_view, new_view, comparison = (
        compared["old"], compared["new"], compared["comparison"])

    if as_of is None:
        as_of = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    report = {
        "title": "平洲站交班统计·转盘指引拒领占比",
        "as_of": as_of,
        "snapshot": {
            "mode": "single_sqlite_read_transaction",
            "same_instant": True,
            "ledger_revision": revision,
            "counts_source": "handover_guidance + confirmed handover_receipts",
            "pending_not_counted": {
                OLD: pending.get(OLD, 0), NEW: pending.get(NEW, 0)},
        },
        "versions": {OLD: {**old_view, "version": OLD, "label": VERSION_LABELS[OLD]},
                     NEW: {**new_view, "version": NEW, "label": VERSION_LABELS[NEW]}},
        # 扁平别名，方便柜台脚本直接取数
        "old": {**old_view, "version": OLD, "label": VERSION_LABELS[OLD]},
        "new": {**new_view, "version": NEW, "label": VERSION_LABELS[NEW]},
        "counts": {
            OLD: {"issued": old_i, "refusals": old_r,
                  "issued_count": old_i, "refusal_count": old_r},
            NEW: {"issued": new_i, "refusals": new_r,
                  "issued_count": new_i, "refusal_count": new_r},
        },
        "comparison": comparison,
        "decision": decision_for(compared),
        "sla": {"concurrent_counters": 4, "max_query_seconds": QUERY_BUDGET_SECONDS},
    }
    return report


# 直观别名
handover_report = build_report
report = build_report
shift_handover_report = build_report


def list_receipts(db, version=None, limit=200):
    """列出回执，供柜台把“拒领笔数”与已入账回执逐张核对。"""
    if version is not None:
        version = normalize_version(version)
    limit = integer(limit, "limit", 1, 1000)
    if version is None:
        rows = db.execute(
            "SELECT receipt_id, version, guidance_seq, status, actor, note, "
            "created_at, confirmed_at FROM handover_receipts "
            "ORDER BY created_at, rowid LIMIT ?", (limit,))
    else:
        rows = db.execute(
            "SELECT receipt_id, version, guidance_seq, status, actor, note, "
            "created_at, confirmed_at FROM handover_receipts "
            "WHERE version=? ORDER BY created_at, rowid LIMIT ?", (version, limit))
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# 回执补登：业务主键幂等 + 传输幂等键双保险
# ---------------------------------------------------------------------------

def _bump_revision(db):
    db.execute("UPDATE handover_meta SET revision=revision+1 WHERE id=1")


def register_receipt(db, payload, actor_name="local-operator"):
    """确认补登一张拒领回执。

    * 新回执插入后立即计入对应版本的已确认拒领笔数；
    * 同一 ``receipt_id`` 重复提交（断线重试）返回同一张回执且不重复计数；
    * 同一回执编号对应不同版本/序号内容时返回 409 冲突；
    * 此前以 pending 状态暂存的同编号回执，本次调用将其确认入账。
    """
    receipt_id, version, guidance_seq, note = parse_receipt(payload)
    ensure_meta(db)
    existing = db.execute(
        "SELECT receipt_id, version, guidance_seq, status, note FROM handover_receipts "
        "WHERE receipt_id=?", (receipt_id,)).fetchone()

    if existing is not None:
        if existing["version"] != version or (
                guidance_seq is not None and existing["guidance_seq"] is not None
                and existing["guidance_seq"] != guidance_seq):
            raise Conflict("回执编号已登记为不同内容，拒绝覆盖",
                           details={"receipt_id": receipt_id})
        if existing["status"] == "confirmed":
            return {
                "receipt_id": receipt_id,
                "version": version,
                "guidance_seq": existing["guidance_seq"],
                "status": "confirmed",
                "recorded": False,
                "duplicate": True,
                "action": "replayed",
                "message": "回执已入账，重试未重复计入拒领",
            }
        db.execute(
            "UPDATE handover_receipts SET status='confirmed', confirmed_at=CURRENT_TIMESTAMP, "
            "actor=?, note=COALESCE(?, note) WHERE receipt_id=?",
            (actor_name, note, receipt_id))
        _bump_revision(db)
        journal.append(db, actor_name, "handover_receipt_confirmed", None,
                       {"receipt_id": receipt_id, "version": version,
                        "guidance_seq": guidance_seq, "action": "confirm_pending"})
        return {
            "receipt_id": receipt_id,
            "version": version,
            "guidance_seq": guidance_seq if guidance_seq is not None else existing["guidance_seq"],
            "status": "confirmed",
            "recorded": True,
            "duplicate": False,
            "action": "confirm_pending",
            "message": "暂存回执已确认补登并计入拒领",
        }

    try:
        db.execute(
            "INSERT INTO handover_receipts(receipt_id,version,guidance_seq,status,actor,note,"
            "confirmed_at) VALUES (?,?,?, 'confirmed', ?, ?, CURRENT_TIMESTAMP)",
            (receipt_id, version, guidance_seq, actor_name, note))
    except sqlite3.IntegrityError as error:
        # 并发下另一个事务刚提交同一回执编号：按重放处理，绝不重复计数。
        row = db.execute(
            "SELECT version, guidance_seq, status FROM handover_receipts "
            "WHERE receipt_id=?", (receipt_id,)).fetchone()
        if row is None:
            raise Conflict("回执登记失败") from error
        return {
            "receipt_id": receipt_id,
            "version": row["version"],
            "guidance_seq": row["guidance_seq"],
            "status": row["status"],
            "recorded": False,
            "duplicate": True,
            "action": "concurrent_replay",
            "message": "并发重试命中同一回执，未重复计入拒领",
        }
    _bump_revision(db)
    journal.append(db, actor_name, "handover_receipt_registered", None,
                   {"receipt_id": receipt_id, "version": version,
                    "guidance_seq": guidance_seq})
    return {
        "receipt_id": receipt_id,
        "version": version,
        "guidance_seq": guidance_seq,
        "status": "confirmed",
        "recorded": True,
        "duplicate": False,
        "action": "registered",
        "message": "拒领回执已补登入账",
    }


record_refusal = register_receipt
add_refusal_receipt = register_receipt
submit_receipt = register_receipt
confirm_receipt = register_receipt
record_receipt = register_receipt
register_refusal = register_receipt


# ---------------------------------------------------------------------------
# 交班情景播种：10001 次旧指引 / 10000 次新指引，各 1 张已入账回执
# ---------------------------------------------------------------------------

def _bulk_guidance(db, plan):
    rows = []
    for version in VERSIONS:
        for seq in range(1, plan[version]["issued"] + 1):
            rows.append((version, seq))
    db.executemany(
        "INSERT INTO handover_guidance(version, seq) VALUES (?, ?)", rows)


def seed_narrative(db, *, with_pending=False, actor="seed"):
    """载入题目中的上一班情景。

    ``with_pending=True`` 时额外放入登记员手中那张已核实、正在补登的
    旧版回执（状态 pending，尚不计入）；随后用
    :func:`register_receipt` 确认它即可看到旧版笔数由 1 变 2、
    调派去向由新版翻为旧版。
    """
    ensure_meta(db)
    meta = db.execute("SELECT seeded FROM handover_meta WHERE id=1").fetchone()
    if meta["seeded"]:
        # 已播种时，--with-pending 仍可把登记员那张在途回执补登为 pending；
        # 若同编号回执已确认（例如演练中已补登），则保持现状。
        pending_added = False
        if with_pending:
            existing = db.execute(
                "SELECT status FROM handover_receipts WHERE receipt_id=?",
                (PENDING_OLD_RECEIPT_ID,)).fetchone()
            if existing is None:
                db.execute(
                    "INSERT INTO handover_receipts(receipt_id,version,guidance_seq,status,"
                    "actor,note) VALUES (?,?,?, 'pending', ?, ?)",
                    (PENDING_OLD_RECEIPT_ID, OLD, NARRATIVE[OLD]["issued"], actor,
                     "登记员持有的旧版拒领回执，已经核实，正在补登"))
                _bump_revision(db)
                journal.append(db, actor, "handover_pending_staged", None,
                               {"receipt_id": PENDING_OLD_RECEIPT_ID, "version": OLD})
                pending_added = True
        return {"created": False, "with_pending": with_pending,
                "pending_added": pending_added,
                "pending_receipt_id": PENDING_OLD_RECEIPT_ID if with_pending else None,
                "report": build_report(db)}

    _bulk_guidance(db, NARRATIVE)
    old = NARRATIVE[OLD]
    new = NARRATIVE[NEW]
    db.execute(
        "INSERT INTO handover_receipts(receipt_id,version,guidance_seq,status,actor,note,"
        "confirmed_at) VALUES (?,?,?, 'confirmed', ?, ?, CURRENT_TIMESTAMP)",
        (NARRATIVE_OLD_RECEIPT_ID, OLD, old["receipt_seq"], actor,
         "上个班次旧版转盘指引拒领回执，已入账"))
    db.execute(
        "INSERT INTO handover_receipts(receipt_id,version,guidance_seq,status,actor,note,"
        "confirmed_at) VALUES (?,?,?, 'confirmed', ?, ?, CURRENT_TIMESTAMP)",
        (NARRATIVE_NEW_RECEIPT_ID, NEW, new["receipt_seq"], actor,
         "上个班次新版转盘指引拒领回执，已入账"))
    revision = 2
    pending_id = None
    if with_pending:
        pending_id = PENDING_OLD_RECEIPT_ID
        db.execute(
            "INSERT INTO handover_receipts(receipt_id,version,guidance_seq,status,actor,note) "
            "VALUES (?,?,?, 'pending', ?, ?)",
            (pending_id, OLD, NARRATIVE[OLD]["issued"], actor,
             "登记员持有的旧版拒领回执，已经核实，正在补登"))
        revision += 1
    db.execute("UPDATE handover_meta SET seeded=1, revision=? WHERE id=1", (revision,))
    journal.append(db, actor, "handover_seed", None, {
        "narrative": "pingzhou-shift-179",
        "old_issued": NARRATIVE[OLD]["issued"],
        "new_issued": NARRATIVE[NEW]["issued"],
        "old_refusals": 1,
        "new_refusals": 1,
        "pending_old_receipt": pending_id,
    })
    return {"created": True, "with_pending": with_pending,
            "pending_receipt_id": pending_id, "report": build_report(db)}


seed_handover = seed_narrative
seed_shift_scenario = seed_narrative
seed_pingzhou = seed_narrative
seed_scenario = seed_narrative
load_narrative = seed_narrative


def install_scenario(db, *, old_issued, new_issued, old_refusals=0,
                     new_refusals=0, pending_old=0, pending_new=0,
                     actor="seed", id_prefix="SCENE"):
    """通用小数据情景装载，主要供测试与演练使用。"""
    ensure_meta(db)
    plan = {OLD: {"issued": old_issued}, NEW: {"issued": new_issued}}
    _bulk_guidance(db, plan)

    def add(version, count, status, label):
        for index in range(1, count + 1):
            seq = (index % max(1, plan[version]["issued"])) or 1
            receipt_id = f"{id_prefix}-{label}-{version.upper()}-{index:04d}"
            if status == "confirmed":
                db.execute(
                    "INSERT INTO handover_receipts(receipt_id,version,guidance_seq,status,"
                    "actor,note,confirmed_at) VALUES (?,?,?, 'confirmed', ?, ?, CURRENT_TIMESTAMP)",
                    (receipt_id, version, seq, actor, f"{label} receipt {index}"))
            else:
                db.execute(
                    "INSERT INTO handover_receipts(receipt_id,version,guidance_seq,status,"
                    "actor,note) VALUES (?,?,?, 'pending', ?, ?)",
                    (receipt_id, version, seq, actor, f"{label} receipt {index}"))

    add(OLD, old_refusals, "confirmed", "RCPT")
    add(NEW, new_refusals, "confirmed", "RCPT")
    add(OLD, pending_old, "pending", "PEND")
    add(NEW, pending_new, "pending", "PEND")
    total = old_refusals + new_refusals + pending_old + pending_new
    db.execute("UPDATE handover_meta SET seeded=1, revision=? WHERE id=1", (total,))
    journal.append(db, actor, "handover_seed", None, {"scenario": id_prefix})
    return build_report(db)


# ---------------------------------------------------------------------------
# 服务入口：与 CatalogService 共用同一个 Store / SQLite 文件
# ---------------------------------------------------------------------------

class HandoverService:
    """供 CLI、HTTP 与测试直接使用的交班统计服务。"""

    def __init__(self, database=None, store=None):
        if store is not None:
            self.store = store
        else:
            self.store = Store(database or os.environ.get("CATALOG_DB", "data/catalog.sqlite3"))
            self.store.initialize()

    def report(self, actor):
        actor.require("handover_read")
        with self.store.transaction() as db:
            return build_report(db)

    def handover_report(self, actor):
        return self.report(actor)

    def receipts(self, actor, version=None, limit=200):
        actor.require("handover_read")
        with self.store.transaction() as db:
            return {"receipts": list_receipts(db, version, limit)}

    def list_receipts(self, actor, version=None, limit=200):
        return self.receipts(actor, version, limit)

    def seed(self, actor, with_pending=False):
        actor.require("handover_write")
        with self.store.transaction(write=True) as db:
            return seed_narrative(db, with_pending=with_pending, actor=actor.name)

    def handover_seed(self, actor, with_pending=False):
        return self.seed(actor, with_pending)

    def register(self, actor, payload, key=None):
        actor.require("handover_write")
        payload = object_value(payload, "receipt body")
        # 先解析出回执编号，以便缺省幂等键也稳定绑定这张回执。
        receipt_id, _, _, _ = parse_receipt(payload)
        retry_key = key or f"handover-receipt:{digest([receipt_id])[:32]}"
        with self.store.transaction(write=True) as db:
            def apply():
                return register_receipt(db, payload, actor.name)
            return journal.once(db, actor.name, retry_key, "handover-register", payload, apply)

    def register_receipt(self, actor, payload, key=None):
        return self.register(actor, payload, key)


class ShiftHandoverService(HandoverService):
    """命名别名，便于不同调用习惯的入口引用。"""


class HandoverLedger(HandoverService):
    """台账风格别名：直接以 SQLite 文件为参数。"""


def make_service(database=None):
    return HandoverService(database)
