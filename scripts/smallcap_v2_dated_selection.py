"""Validate a date-stamped source proof against the accepted selection."""
from datetime import date

def build_candidate(pair, proof, accepted, source_run, artifact_id):
    sig, eff = map(date.fromisoformat, (pair["signal"], pair["effective"]))
    if eff <= sig or eff.month == sig.month or source_run <= 0 or artifact_id <= 0:
        raise ValueError("invalid publication dates or provenance")
    for doc, mode in ((proof, "author_v2_monthly_target_preview"), (accepted, "author_v2_monthly_targets_only")):
        if doc["mode"] != mode or date.fromisoformat(doc["signal"]) != sig or date.fromisoformat(doc["execution"]) != eff:
            raise ValueError("selection date or mode mismatch")
    if proof["previousTargetsSameOrder"] is not True or proof["icMonths"] != 12 or proof["usedAuthorFallback"] is not False:
        raise ValueError("unverified source proof")
    def stocks(doc):
        return [{k: item[k] for k in ("rank", "code", "name")} for item in doc["stocks"]]
    picks = stocks(proof)
    if [v["rank"] for v in picks] != list(range(1, 21)) or len({v["code"] for v in picks}) != 20 or picks != stocks(accepted):
        raise ValueError("accepted selection differs")
    return dict(mode="author_v2_monthly_selection_proof", signal=sig.isoformat(), execution=eff.isoformat(),
                sourceRun=source_run, sourceArtifact=artifact_id, stocks=picks)
