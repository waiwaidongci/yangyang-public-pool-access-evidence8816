"""Attendant credentials, renewal records and per-counter reception scope.

An attendant accepts a visitor group's material at a named counter.  A credential
gathers the arrangements in force for one validity interval:

* ``register`` entries directly record an acceptable material category,
* ``accept`` entries record a commission taken on from a group,
* ``transfer`` entries record a commission transferred out to another counter.

Renewing a credential issues a new version and keeps a renewal record describing
what the same counter actually gains or loses compared with the previous
credential.  A renewal that only extends the validity dates therefore records no
additions and no removals.
"""
import json

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import releases

ENTRY_KINDS = ("register", "accept", "transfer")


def configure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS roster_counters (
        desk TEXT NOT NULL, counter TEXT NOT NULL,
        PRIMARY KEY(desk,counter)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS roster_groups (
        desk TEXT NOT NULL, visitor_group TEXT NOT NULL,
        PRIMARY KEY(desk,visitor_group)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS roster_attendants (
        desk TEXT NOT NULL, attendant TEXT NOT NULL,
        PRIMARY KEY(desk,attendant)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS attendant_credentials (
        desk TEXT NOT NULL, attendant TEXT NOT NULL, version INTEGER NOT NULL,
        effective INTEGER NOT NULL, expires INTEGER NOT NULL,
        entries TEXT NOT NULL, scope TEXT NOT NULL, signature TEXT NOT NULL,
        PRIMARY KEY(desk,attendant,version)
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS credential_lookup
        ON attendant_credentials(desk,attendant,version)""")
    db.execute("""CREATE TABLE IF NOT EXISTS credential_renewals (
        desk TEXT NOT NULL, attendant TEXT NOT NULL, version INTEGER NOT NULL,
        previous_version INTEGER NOT NULL,
        old_effective INTEGER NOT NULL, old_expires INTEGER NOT NULL,
        new_effective INTEGER NOT NULL, new_expires INTEGER NOT NULL,
        changes TEXT NOT NULL,
        PRIMARY KEY(desk,attendant,version)
    )""")


def _require(db, table, id_column, desk, identifier, error_code):
    row = db.execute(
        f"SELECT 1 FROM {table} WHERE desk=? AND {id_column}=?", (desk, identifier),
    ).fetchone()
    if row is None:
        raise ServiceError(404, error_code, "The roster entry has not been registered")


def require_counter(db, desk, counter):
    _require(db, "roster_counters", "counter", desk, counter, "counter_unknown")


def require_group(db, desk, group):
    _require(db, "roster_groups", "visitor_group", desk, group, "visitor_group_unknown")


def require_attendant(db, desk, attendant):
    _require(db, "roster_attendants", "attendant", desk, attendant, "attendant_unknown")


def register_counter(db, data):
    releases.fields(data, ("desk", "counter"))
    desk, counter = releases.key(data["desk"]), releases.key(data["counter"])
    db.execute("INSERT OR IGNORE INTO roster_counters VALUES(?,?)", (desk, counter))
    return {"desk": desk, "counter": counter}


def register_group(db, data):
    releases.fields(data, ("desk", "visitor_group"))
    desk, group = releases.key(data["desk"]), releases.key(data["visitor_group"])
    db.execute("INSERT OR IGNORE INTO roster_groups VALUES(?,?)", (desk, group))
    return {"desk": desk, "visitor_group": group}


def register_attendant(db, data):
    releases.fields(data, ("desk", "attendant"))
    desk, attendant = releases.key(data["desk"]), releases.key(data["attendant"])
    db.execute("INSERT OR IGNORE INTO roster_attendants VALUES(?,?)", (desk, attendant))
    return {"desk": desk, "attendant": attendant}


def _interval(data):
    effective = releases.integer(data["effective"])
    expires = releases.integer(data["expires"], effective + 1)
    return effective, expires


def _entries(db, desk, raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= 64:
        raise ValueError("Provide one to 64 credential entries")
    entries, seen = [], set()
    for row in raw:
        releases.fields(row, ("kind", "visitor_group", "counter"))
        kind = row["kind"]
        if kind not in ENTRY_KINDS:
            raise ValueError("Entry kind must be register, accept or transfer")
        group, counter = releases.key(row["visitor_group"]), releases.key(row["counter"])
        require_group(db, desk, group)
        require_counter(db, desk, counter)
        if (group, counter) in seen:
            raise ValueError("One credential cannot list the same group and counter twice")
        seen.add((group, counter))
        entries.append({"kind": kind, "visitor_group": group, "counter": counter})
    return entries


def effective_scope(entries):
    """Collapse credential entries into the groups actually accepted per counter."""
    scope = {}
    for entry in entries:
        bucket = scope.setdefault(entry["counter"], set())
        if entry["kind"] == "transfer":
            bucket.discard(entry["visitor_group"])
        else:
            bucket.add(entry["visitor_group"])
    return {counter: groups for counter, groups in scope.items() if groups}


def _scope_json(scope):
    return encode({counter: sorted(groups) for counter, groups in sorted(scope.items())})


def _latest(db, desk, attendant):
    return db.execute(
        "SELECT * FROM attendant_credentials WHERE desk=? AND attendant=? "
        "ORDER BY version DESC LIMIT 1", (desk, attendant),
    ).fetchone()


def scope_changes(old_scope, new_scope):
    """Per-counter groups gained and lost between two effective scopes."""
    changes = []
    for counter in sorted(old_scope.keys() | new_scope.keys()):
        before, after = old_scope.get(counter, frozenset()), new_scope.get(counter, frozenset())
        added, removed = sorted(after - before), sorted(before - after)
        if added or removed:
            changes.append({"counter": counter, "added": added, "removed": removed})
    return changes


def issue_credential(db, data):
    releases.fields(data, ("desk", "attendant", "effective", "expires", "entries"))
    desk, attendant = releases.key(data["desk"]), releases.key(data["attendant"])
    require_attendant(db, desk, attendant)
    if _latest(db, desk, attendant) is not None:
        raise ServiceError(409, "credential_exists", "Renew the existing credential instead")
    effective, expires = _interval(data)
    entries = _entries(db, desk, data["entries"])
    scope = effective_scope(entries)
    signature = payload_hash({"effective": effective, "expires": expires, "entries": entries})
    db.execute("INSERT INTO attendant_credentials VALUES(?,?,1,?,?,?,?,?)",
               (desk, attendant, effective, expires, encode(entries), _scope_json(scope), signature))
    return {"desk": desk, "attendant": attendant, "version": 1,
            "effective": effective, "expires": expires, "scope": json.loads(_scope_json(scope))}


def renew_credential(db, data):
    releases.fields(data, ("desk", "attendant", "expected_version", "effective", "expires", "entries"))
    desk, attendant = releases.key(data["desk"]), releases.key(data["attendant"])
    require_attendant(db, desk, attendant)
    expected = releases.integer(data["expected_version"], 1)
    previous = _latest(db, desk, attendant)
    if previous is None:
        raise ServiceError(404, "credential_unknown", "Issue the first credential before renewing")
    effective, expires = _interval(data)
    entries = _entries(db, desk, data["entries"])
    signature = payload_hash({"effective": effective, "expires": expires, "entries": entries})
    if previous["version"] != expected:
        # A retried request for the version already in force can still replay.
        if previous["version"] == expected + 1:
            existing = db.execute(
                "SELECT * FROM attendant_credentials WHERE desk=? AND attendant=? AND version=?",
                (desk, attendant, expected + 1),
            ).fetchone()
            if existing is not None and existing["signature"] == signature:
                record = db.execute(
                    "SELECT * FROM credential_renewals WHERE desk=? AND attendant=? AND version=?",
                    (desk, attendant, expected + 1),
                ).fetchone()
                return renewal_payload(desk, attendant, dict(record))
        raise ServiceError(409, "credential_moved", "Refresh the attendant's current credential version")
    existing = db.execute(
        "SELECT * FROM attendant_credentials WHERE desk=? AND attendant=? AND version=?",
        (desk, attendant, expected + 1),
    ).fetchone()
    if existing is not None:
        if existing["signature"] != signature:
            raise ServiceError(409, "renewal_conflict", "That credential version already carries different terms")
        record = db.execute(
            "SELECT * FROM credential_renewals WHERE desk=? AND attendant=? AND version=?",
            (desk, attendant, expected + 1),
        ).fetchone()
        return renewal_payload(desk, attendant, dict(record))
    scope = effective_scope(entries)
    old_scope = {counter: set(groups) for counter, groups in json.loads(previous["scope"]).items()}
    changes = scope_changes(old_scope, scope)
    db.execute("INSERT INTO attendant_credentials VALUES(?,?,?,?,?,?,?,?)",
               (desk, attendant, expected + 1, effective, expires,
                encode(entries), _scope_json(scope), signature))
    db.execute("INSERT INTO credential_renewals VALUES(?,?,?,?,?,?,?,?,?)",
               (desk, attendant, expected + 1, expected,
                previous["effective"], previous["expires"], effective, expires, encode(changes)))
    return renewal_payload(desk, attendant, {
        "version": expected + 1, "previous_version": expected,
        "old_effective": previous["effective"], "old_expires": previous["expires"],
        "new_effective": effective, "new_expires": expires, "changes": encode(changes),
    })


def renewal_payload(desk, attendant, record):
    changes = json.loads(record["changes"])
    return {
        "desk": desk,
        "attendant": attendant,
        "version": record["version"],
        "previous_version": record["previous_version"],
        "old_interval": [record["old_effective"], record["old_expires"]],
        "new_interval": [record["new_effective"], record["new_expires"]],
        "changes": changes,
        "added_counters": [item["counter"] for item in changes if item["added"]],
        "removed_counters": [item["counter"] for item in changes if item["removed"]],
    }


def _valid(interval, day):
    return interval[0] <= day < interval[1]


def read_renewal(db, data):
    releases.fields(data, ("desk", "attendant"), ("version", "day"))
    desk, attendant = releases.key(data["desk"]), releases.key(data["attendant"])
    require_attendant(db, desk, attendant)
    if "version" in data:
        version = releases.integer(data["version"], 2)
    else:
        version = None
    day = releases.integer(data["day"]) if "day" in data else None
    rows = db.execute(
        "SELECT * FROM credential_renewals WHERE desk=? AND attendant=? "
        + ("AND version=? " if version is not None else "")
        + "ORDER BY version",
        (desk, attendant, *((version,) if version is not None else ())),
    ).fetchall()
    if version is not None and not rows:
        raise ServiceError(404, "renewal_unknown", "The renewal record is unavailable")
    renewals = []
    for row in rows:
        record = dict(row)
        changes = json.loads(record["changes"])
        item = {
            "version": record["version"],
            "previous_version": record["previous_version"],
            "old_interval": [record["old_effective"], record["old_expires"]],
            "new_interval": [record["new_effective"], record["new_expires"]],
            "changes": changes,
            "added": [entry for change in changes for entry in change["added"]],
            "removed": [entry for change in changes for entry in change["removed"]],
        }
        if day is not None:
            item["day"] = day
            item["both_valid"] = (
                _valid(item["old_interval"], day) and _valid(item["new_interval"], day)
            )
        renewals.append(item)
    return {"desk": desk, "attendant": attendant, "renewals": renewals}


def current_credential(db, desk, attendant, day):
    """Return the credential version in force for the attendant on a day."""
    row = db.execute(
        "SELECT * FROM attendant_credentials WHERE desk=? AND attendant=? "
        "AND effective<=? AND expires>? ORDER BY version DESC LIMIT 1",
        (desk, attendant, day, day),
    ).fetchone()
    return dict(row) if row is not None else None


def inspect_scope(db, data):
    releases.fields(data, ("desk", "attendant", "day"))
    desk, attendant = releases.key(data["desk"]), releases.key(data["attendant"])
    require_attendant(db, desk, attendant)
    day = releases.integer(data["day"])
    credential = current_credential(db, desk, attendant, day)
    if credential is None:
        raise ServiceError(403, "credential_unavailable", "No credential is valid on that day")
    return {"desk": desk, "attendant": attendant, "day": day,
            "version": credential["version"],
            "interval": [credential["effective"], credential["expires"]],
            "scope": json.loads(credential["scope"])}


def qualified(db, desk, attendant, group, counter, day):
    """Whether the attendant may accept the group's material at the counter today."""
    credential = current_credential(db, desk, attendant, day)
    if credential is None:
        return False
    scope = json.loads(credential["scope"])
    return group in scope.get(counter, [])
