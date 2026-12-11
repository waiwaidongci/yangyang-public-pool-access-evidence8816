"""Wire each guide's actions through the same transactional operator interface."""
from . import audiences, credentials, decisions, desk, handoff, index, releases


def configure(db):
    releases.configure(db)
    audiences.configure(db)
    index.configure(db)
    desk.configure(db)
    credentials.configure(db)
    handoff.configure(db)


def stage(db, data):
    return releases.stage(db, data, decisions.validate, index.write)


ACTIONS = {
    "open-evidence-shelf": releases.create,
    "advance-evidence-clock": releases.advance,
    "edition-change-summary": releases.edition_changes,
    "stage-pool-access-bundle": stage,
    "publish-pool-access-bundle": releases.publish,
    "register-audience": audiences.grant,
    "revoke-audience": audiences.revoke,
    "show-audience": audiences.inspect,
    "check-audience-export": audiences.check_export,
    "review-audience-transfer": audiences.review_transfer,
    "reader-epoch-history": audiences.replay_summary,
    "compare-audience-epoch": audiences.profile_change,
    "find-lift-access-permit": index.answer,
    "verify-reference": index.verify,
    "recheck-proof-set": index.compare_proof_set,
    "diagnose-lift-booking-window": index.reconcile,
    "compare-evidence-questions": index.compare,
    "explain-retrieved-excerpts": index.explain,
    "open-lift-access-question": desk.open_file,
    "refine-evidence-question": desk.follow,
    "read-current-evidence": desk.reread,
    "list-evidence-turns": desk.recent_turns,
    "record-evidence-diagnostic": desk.record_diagnostic,
    "diagnostic-run-history": desk.diagnostic_timeline,
    "prepare-evidence-copy": desk.prepare,
    "issue-evidence-copy": desk.issue,
    "withdraw-evidence-copy": desk.withdraw,
    "register-reception-counter": credentials.register_counter,
    "register-visitor-group": credentials.register_group,
    "register-reception-attendant": credentials.register_attendant,
    "issue-reception-credential": credentials.issue_credential,
    "renew-reception-credential": credentials.renew_credential,
    "read-renewal-record": credentials.read_renewal,
    "inspect-reception-scope": credentials.inspect_scope,
    "open-handoff-shift": handoff.open_shift,
    "read-handoff-shift": handoff.read_shift,
    "sign-handoff-document": handoff.sign_document,
    "read-handoff-receipt": handoff.read_receipt,
}

REPLAY_ACTIONS = {
    "sign-handoff-document",
}

READ_ACTIONS = {
    "read-renewal-record",
    "inspect-reception-scope",
    "read-handoff-shift",
    "read-handoff-receipt",
}
