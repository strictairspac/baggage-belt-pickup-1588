from collections import defaultdict
from dataclasses import dataclass
import re


def key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z0-9-]{2,40}", value):
        raise ValueError("转运标签或设备编号无效")
    return value


def minute(value):
    if type(value) is not int or not 0 <= value < 10080:
        raise ValueError("需提供当周分钟序号")
    return value


@dataclass(frozen=True)
class Scan:
    id: str
    position: str
    time: int
    arrived: int
    revision: int

    @classmethod
    def parse(cls, row):
        if type(row["revision"]) is not int or not 1 <= row["revision"] <= 100:
            raise ValueError("扫读更正序号无效")
        scan = cls(key(row["id"]), key(row["position"]), minute(row["time"]),
                   minute(row["arrived"]), row["revision"])
        if scan.arrived < scan.time:
            raise ValueError("报码先于扫读事件")
        return scan


def read_scans(rows, bag, clock):
    scans = defaultdict(list)
    skipped = 0
    for row in rows:
        if row.get("kind") != "scan" or row.get("bag") != bag:
            continue
        try:
            signal = Scan.parse(row)
            source = key(row["reader"])
            if clock >= signal.arrived and row.get("invalidated") is not True:
                scans[source].append(signal)
        except (ValueError, TypeError, KeyError):
            skipped += 1
    return [scan for individual in scans.values() for scan in individual], skipped
