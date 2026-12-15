"""Repair broken links within a generated four-record Automation vehicle."""

import re

from .dotcar import Table


_RECORDS = ("Model", "Trim", "Family", "Variant")
_LINKS = (("Trim", "MUID", "Model"), ("Trim", "VUID", "Variant"), ("Variant", "FUID", "Family"))
_GUID = re.compile(rb"[0-9A-F]{32}")


def repair_local_vehicle_links(document: Table) -> dict:
    """Point each link at the generated record that owns it.

    Only use this for a generated document whose intended records are known.
    Invalid or ambiguous record identities are rejected before modifying any link.
    """
    records = {kind: document.table(kind) for kind in _RECORDS}
    identifiers = {kind: record.get("UID") for kind, record in records.items()}
    if any(not isinstance(uid, bytes) or _GUID.fullmatch(uid) is None or uid == b"0" * 32
           for uid in identifiers.values()) or len(set(identifiers.values())) != len(_RECORDS):
        raise ValueError("Cannot repair vehicle links without distinct generated record UIDs.")

    repairs = []
    for owner, field, recipient in _LINKS:
        if records[owner].get(field) == identifiers[recipient]:
            continue
        records[owner].set(field, identifiers[recipient])
        repairs.append({"category": "invalid_reference", "rule": "link_generated_record_v1",
                        "field": f"{owner}.{field}", "target_record": recipient,
                        "evidence": "reference did not resolve to the intended generated record"})
    return {"repairs": repairs} if repairs else {}
