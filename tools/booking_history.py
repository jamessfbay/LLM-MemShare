"""Enforce an offline plan's month, archive and purpose limits for delayed replay."""


def select(records, month, cutoff, manifest, pin, authorize):
    # The manifest is constructed from the fixed public archive before scoring.
    # It never grants access to external or production records.
    if manifest.get("purpose") != "public-development" or manifest.get("recipient") != "kee-booking-dense":
        raise ValueError("wrong development scope")
    permitted = manifest["months"]
    if month not in permitted:
        raise ValueError("outside plan")
    prior = [m for m in sorted(permitted) if m+4 <= month]
    eligible = [r for r in records if r["month"]+4 <= month]
    if [r["month"] for r in eligible] != prior:
        raise ValueError("missing or repeated history")
    parents, ids, allowed = {}, {}, {"current"}
    for r in eligible:
        m, head = r["month"], r["head"]
        if (r["plan"] != pin(manifest) or r["evaluation"] != permitted[m]
                or r["reward"]["month"] != m or r["settled"] >= cutoff
                or head != pin({k:v for k,v in r.items() if k!="head"})
                or r["parents"] != [ids[i] for i in prior if i+4 <= m]):
            raise ValueError("invalid development record")
        ids[m] = head
        allowed.add(head)
        parents[head] = r["parents"]
    parents["current"] = list(ids.values())
    if not authorize("current", parents, allowed.__contains__):
        raise ValueError("invalid ancestry")
    return [r["reward"] for r in eligible], parents["current"]
