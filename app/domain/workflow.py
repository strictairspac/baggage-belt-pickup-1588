from .scans import Scan, key, minute


def apply(command, payload, records, policy, context):
    bag = key(payload.get("bag"))
    keys = {row["id"]: row for row in records}
    prior = keys.get(bag)
    if prior is None or prior.get("kind") != "arrival" or prior.get("at_claim") is not True:
        raise ValueError("行李批次尚未开放领取")
    scan_id = key(payload.get("scan"))
    if command == "backfill_reader_scan":
        if scan_id in keys:
            raise ValueError("扫读事件已登记")
        scan = {"kind": "scan", "id": scan_id, "bag": bag, "reader": key(payload.get("reader")),
                "position": key(payload.get("position")), "time": payload.get("time"),
                "arrived": payload.get("arrived"), "revision": 1}
        parsed = Scan.parse(scan)
        if parsed.time < minute(prior["claim_start"]):
            raise ValueError("扫读早于开放时刻")
        if parsed.position not in policy["active_belts"]:
            raise ValueError("扫读设备所属转盘停用")
    elif command == "invalidate_reader_scan":
        old = keys.get(scan_id)
        edition = payload.get("revision")
        if (not old or old.get("kind") != "scan" or old.get("bag") != bag or old.get("invalidated") is True
                or type(edition) is not int or old.get("revision") != edition):
            raise ValueError("扫读事件已撤回或换版")
        scan = {**old, "invalidated": True, "revision": edition + 1,
                "invalidated_ticket": key(payload.get("ticket"))}
    else:
        raise ValueError("未知扫读操作")
    return {"changes": [scan], "response": {"id": scan_id, "bag": bag, "revision": scan["revision"]}}
