"""Shift handoff schedules, live qualification checks and document sign-offs.

A shift binds one desk to a day.  Groups and attendants each file tiered
preferences; an entry is a tier and tiers run from most to least preferred.
Schedules only pair mutually named parties whose credentials accept the group's
material at the named counter on the shift day.

A signed document leaves the desk with its attendant: both the document and the
attendant stop taking part in further scheduling.  Re-reading a shift replays
signed receipts from their original document numbers and re-matches every
remaining group and attendant against current credentials and preferences.
"""
import json

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import credentials, matching, releases


def configure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS handoff_shifts (
        desk TEXT NOT NULL, shift TEXT NOT NULL, day INTEGER NOT NULL,
        groups TEXT NOT NULL, attendants TEXT NOT NULL,
        group_prefs TEXT NOT NULL, attendant_prefs TEXT NOT NULL,
        schedule TEXT NOT NULL, signature TEXT NOT NULL,
        PRIMARY KEY(desk,shift)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS handoff_documents (
        desk TEXT NOT NULL, shift TEXT NOT NULL, document TEXT NOT NULL,
        visitor_group TEXT NOT NULL, counter TEXT NOT NULL,
        PRIMARY KEY(desk,shift,document)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS handoff_signoffs (
        desk TEXT NOT NULL, shift TEXT NOT NULL, document TEXT NOT NULL,
        attendant TEXT NOT NULL, version INTEGER NOT NULL, receipt TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(desk,shift,document),
        UNIQUE(desk,shift,attendant)
    )""")


def _tiered(raw, allowed, field_name):
    # An empty profile means the party is willing to take nobody this shift.
    if raw == []:
        return []
    if not isinstance(raw, list) or not 1 <= len(raw) <= matching.MAX_SIDE:
        raise ValueError(f"{field_name} needs between zero and {matching.MAX_SIDE} tiers")
    tiers, seen = [], set()
    for tier in raw:
        if not isinstance(tier, list) or not tier:
            raise ValueError("Every preference tier must be a nonempty list")
        members = [releases.key(member) for member in tier]
        unknown = [member for member in members if member not in allowed]
        if unknown:
            raise ValueError(f"{field_name} names an unknown party: {unknown[0]}")
        if len(set(members)) != len(members) or seen.intersection(members):
            raise ValueError(f"{field_name} repeats a party across tiers")
        seen.update(members)
        tiers.append(members)
    return tiers


def _shift(db, desk, shift):
    row = db.execute("SELECT * FROM handoff_shifts WHERE desk=? AND shift=?",
                     (desk, shift)).fetchone()
    if row is None:
        raise ServiceError(404, "shift_unknown", "The handoff shift is unavailable")
    return dict(row)


def _load_documents(db, desk, shift):
    return [dict(row) for row in db.execute(
        "SELECT * FROM handoff_documents WHERE desk=? AND shift=? ORDER BY document",
        (desk, shift)).fetchall()]


def open_shift(db, data):
    releases.fields(data, ("desk", "shift", "day", "groups", "attendants",
                           "group_preferences", "attendant_preferences", "documents"))
    desk, shift = releases.key(data["desk"]), releases.key(data["shift"])
    day = releases.integer(data["day"])
    if not isinstance(data["groups"], list) or not 1 <= len(data["groups"]) <= matching.MAX_SIDE:
        raise ValueError(f"Provide one to {matching.MAX_SIDE} groups")
    if not isinstance(data["attendants"], list) or not 1 <= len(data["attendants"]) <= matching.MAX_SIDE:
        raise ValueError(f"Provide one to {matching.MAX_SIDE} attendants")
    groups = [releases.key(group) for group in data["groups"]]
    attendants = [releases.key(attendant) for attendant in data["attendants"]]
    if len(set(groups)) != len(groups) or len(set(attendants)) != len(attendants):
        raise ValueError("Groups and attendants must be unique")
    for group in groups:
        credentials.require_group(db, desk, group)
    for attendant in attendants:
        credentials.require_attendant(db, desk, attendant)
    group_prefs = {releases.key(group): _tiered(prefs, set(attendants), "group_preferences")
                   for group, prefs in data["group_preferences"].items()}
    attendant_prefs = {releases.key(attendant): _tiered(prefs, set(groups), "attendant_preferences")
                       for attendant, prefs in data["attendant_preferences"].items()}
    missing_groups = set(groups) - group_prefs.keys()
    missing_attendants = set(attendants) - attendant_prefs.keys()
    if missing_groups or missing_attendants:
        raise ValueError("Every group and attendant needs a preference profile")
    if set(group_prefs) != set(groups) or set(attendant_prefs) != set(attendants):
        raise ValueError("Preference profiles must belong to the shift roster")
    documents = data["documents"]
    if not isinstance(documents, list) or not 1 <= len(documents) <= matching.MAX_SIDE:
        raise ValueError(f"Provide one to {matching.MAX_SIDE} waiting documents")
    document_rows, seen_groups, seen_documents = [], set(), set()
    for row in documents:
        releases.fields(row, ("document", "visitor_group", "counter"))
        document, group, counter = (releases.key(row["document"]),
                                    releases.key(row["visitor_group"]),
                                    releases.key(row["counter"]))
        if group not in set(groups) or group in seen_groups or document in seen_documents:
            raise ValueError("Each group contributes one unique waiting document")
        credentials.require_counter(db, desk, counter)
        document_rows.append((desk, shift, document, group, counter))
        seen_groups.add(group)
        seen_documents.add(document)
    if seen_groups != set(groups):
        raise ValueError("Every group needs exactly one waiting document")

    signature = payload_hash({
        "day": day, "groups": sorted(groups), "attendants": sorted(attendants),
        "group_preferences": group_prefs, "attendant_preferences": attendant_prefs,
        "documents": sorted(document_rows, key=lambda item: item[2]),
    })
    known = db.execute("SELECT * FROM handoff_shifts WHERE desk=? AND shift=?",
                       (desk, shift)).fetchone()
    if known is not None:
        if known["signature"] != signature:
            raise ServiceError(409, "shift_conflict", "The shift already has a different roster")
        return _shift_report(db, _shift(db, desk, shift))

    counters = {row[3]: row[4] for row in document_rows}
    schedule = matching.build_schedule(
        sorted(groups), sorted(attendants), group_prefs, attendant_prefs,
        lambda group, attendant: credentials.qualified(
            db, desk, attendant, group, counters[group], day),
    )
    db.execute("INSERT INTO handoff_shifts VALUES(?,?,?,?,?,?,?,?,?)",
               (desk, shift, day, encode(sorted(groups)), encode(sorted(attendants)),
                encode(group_prefs), encode(attendant_prefs), encode(schedule), signature))
    db.executemany("INSERT INTO handoff_documents VALUES(?,?,?,?,?)", document_rows)
    return _shift_report(db, _shift(db, desk, shift))


def _first_choice(prefs, group, attendant):
    return bool(prefs.get(group)) and attendant in prefs[group][0]


def _assignment(db, shift, pairs, group_prefs, attendant_prefs, documents, day):
    assignments = []
    counters = {row["visitor_group"]: row["counter"] for row in documents}
    for group, attendant in pairs:
        credential = credentials.current_credential(db, shift["desk"], attendant, day)
        assignments.append({
            "visitor_group": group,
            "attendant": attendant,
            "counter": counters[group],
            "group_first_choice": _first_choice(group_prefs, group, attendant),
            "attendant_first_choice": _first_choice(attendant_prefs, attendant, group),
            "credential_version": credential["version"] if credential else None,
        })
    return assignments


def _remaining_schedule(db, shift, signed):
    day, desk = shift["day"], shift["desk"]
    groups = [group for group in json.loads(shift["groups"]) if group not in signed["groups"]]
    attendants = [attendant for attendant in json.loads(shift["attendants"])
                  if attendant not in signed["attendants"]]
    group_prefs = {group: prefs for group, prefs in json.loads(shift["group_prefs"]).items()
                   if group in groups}
    attendant_prefs = {attendant: prefs
                       for attendant, prefs in json.loads(shift["attendant_prefs"]).items()
                       if attendant in attendants}
    documents = [row for row in _load_documents(db, desk, shift["shift"])
                 if row["visitor_group"] in groups]
    counters = {row["visitor_group"]: row["counter"] for row in documents}
    pairs = matching.build_schedule(
        groups, attendants, group_prefs, attendant_prefs,
        lambda group, attendant: credentials.qualified(
            db, desk, attendant, group, counters[group], day),
    )
    return _assignment(db, shift, pairs, group_prefs, attendant_prefs, documents, day)


def _document_group(db, desk, shift, document):
    row = db.execute(
        "SELECT visitor_group FROM handoff_documents WHERE desk=? AND shift=? AND document=?",
        (desk, shift, document)).fetchone()
    return row["visitor_group"] if row else None


def _shift_report(db, shift):
    desk, shift_id = shift["desk"], shift["shift"]
    signoffs = db.execute(
        "SELECT * FROM handoff_signoffs WHERE desk=? AND shift=? ORDER BY receipt",
        (desk, shift_id)).fetchall()
    signed_groups = {_document_group(db, desk, shift_id, row["document"]) for row in signoffs}
    signed_attendants = {row["attendant"] for row in signoffs}
    documents = _load_documents(db, desk, shift_id)
    group_prefs, attendant_prefs = (json.loads(shift["group_prefs"]),
                                    json.loads(shift["attendant_prefs"]))
    original = _assignment(db, shift, json.loads(shift["schedule"]),
                           group_prefs, attendant_prefs, documents, shift["day"])
    signed = {"groups": signed_groups, "attendants": signed_attendants,
              "rows": [dict(row) for row in signoffs]}
    remaining = _remaining_schedule(db, shift, signed)
    assigned_groups = {entry["visitor_group"] for entry in remaining}
    waiting = [row["document"] for row in documents
               if row["visitor_group"] not in signed_groups
               and row["visitor_group"] not in assigned_groups]
    signed_report = [{
        "document": row["document"],
        "visitor_group": _document_group(db, desk, shift_id, row["document"]),
        "attendant": row["attendant"], "receipt": row["receipt"],
        "credential_version": row["version"],
    } for row in signoffs]
    return {
        "desk": desk,
        "shift": shift_id,
        "day": shift["day"],
        "schedule": original,
        "signed": signed_report,
        "remaining_schedule": remaining,
        "waiting_documents": waiting,
        "handed_off": len(signed_report) + len(remaining),
    }


def sign_document(db, data):
    releases.fields(data, ("desk", "shift", "document", "attendant"))
    desk, shift_id = releases.key(data["desk"]), releases.key(data["shift"])
    document, attendant = releases.key(data["document"]), releases.key(data["attendant"])
    shift = _shift(db, desk, shift_id)
    day = shift["day"]
    document_row = db.execute(
        "SELECT * FROM handoff_documents WHERE desk=? AND shift=? AND document=?",
        (desk, shift_id, document)).fetchone()
    if document_row is None:
        raise ServiceError(404, "document_unknown", "The waiting document is unavailable")
    group = document_row["visitor_group"]
    already = db.execute(
        "SELECT * FROM handoff_signoffs WHERE desk=? AND shift=? AND document=?",
        (desk, shift_id, document)).fetchone()
    if already is not None:
        if already["attendant"] != attendant:
            raise ServiceError(409, "document_signed", "The document was already signed by another attendant")
        return {"desk": desk, "shift": shift_id, "document": document,
                "visitor_group": group, "attendant": attendant,
                "receipt": already["receipt"], "credential_version": already["version"],
                "replayed": True}
    prior = db.execute(
        "SELECT * FROM handoff_signoffs WHERE desk=? AND shift=? AND attendant=?",
        (desk, shift_id, attendant)).fetchone()
    if prior is not None:
        raise ServiceError(409, "attendant_busy", "The attendant already signed another document")
    report = _shift_report(db, shift)
    current_pair = next((entry for entry in report["remaining_schedule"]
                         if entry["visitor_group"] == group), None)
    if current_pair is None or current_pair["attendant"] != attendant:
        raise ServiceError(409, "handoff_not_scheduled",
                          "Current qualifications and preferences do not allow this handoff")
    if not credentials.qualified(db, desk, attendant, group, document_row["counter"], day):
        raise ServiceError(403, "credential_unavailable",
                           "The attendant cannot accept this material at the counter today")
    credential = credentials.current_credential(db, desk, attendant, day)
    receipt = payload_hash({"desk": desk, "shift": shift_id, "document": document,
                            "attendant": attendant, "version": credential["version"]})
    db.execute("INSERT INTO handoff_signoffs(desk,shift,document,attendant,version,receipt) "
               "VALUES(?,?,?,?,?,?)",
               (desk, shift_id, document, attendant, credential["version"], receipt))
    return {"desk": desk, "shift": shift_id, "document": document,
            "visitor_group": group, "attendant": attendant,
            "receipt": receipt, "credential_version": credential["version"],
            "replayed": False}


def read_receipt(db, data):
    releases.fields(data, ("desk", "shift", "receipt"))
    desk, shift_id = releases.key(data["desk"]), releases.key(data["shift"])
    receipt = releases.text(data["receipt"], 80)
    row = db.execute(
        "SELECT * FROM handoff_signoffs WHERE desk=? AND shift=? AND receipt=?",
        (desk, shift_id, receipt)).fetchone()
    if row is None:
        raise ServiceError(404, "receipt_unknown", "No signed document carries that receipt")
    return {"desk": desk, "shift": shift_id, "document": row["document"],
            "visitor_group": _document_group(db, desk, shift_id, row["document"]),
            "attendant": row["attendant"], "credential_version": row["version"],
            "receipt": receipt}


def read_shift(db, data):
    releases.fields(data, ("desk", "shift"))
    desk, shift_id = releases.key(data["desk"]), releases.key(data["shift"])
    return _shift_report(db, _shift(db, desk, shift_id))
