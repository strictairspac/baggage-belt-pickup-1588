from .scans import key, minute, read_scans


def evaluate(query, records, policy, context):
    bag = key(query.get("bag"))
    clock = minute(query.get("now"))
    matching = next((row for row in records if row.get("kind") == "arrival" and row["id"] == bag), None)
    if matching is None or matching.get("at_claim") is not True:
        return {"items": [], "status": "claim_not_open"}
    if clock < minute(matching["claim_start"]):
        return {"items": [], "status": "claim_not_open"}
    signals, malformed = read_scans(records, bag, clock)
    signals = [scan for scan in signals if 0 <= clock - scan.time <= policy["max_age"]]
    newest = max((scan.time for scan in signals), default=None)
    current = sorted((scan for scan in signals if scan.time == newest), key=lambda item: item.id)
    belts = {signal.position for signal in current}
    if len(belts) > 1:
        return {"items": [], "status": "conflicting_scans", "latest_minute": newest,
                "unreadable_scans": malformed}
    if not current:
        return {"items": [], "status": "no_fresh_scan", "unreadable_scans": malformed}
    chosen = current[0]
    if chosen.position not in policy["active_belts"]:
        return {"items": [], "status": "belt_unavailable", "unreadable_scans": malformed}
    item = {"id": chosen.position, "bag": bag, "event_minute": chosen.time,
            "ingest_delay": chosen.arrived - chosen.time, "scan_ids": [signal.id for signal in current]}
    return {"items": [item], "status": "reportable", "unreadable_scans": malformed}
