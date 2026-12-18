// Read-only preflight for month-stamped selection and sizing proof artifacts.
// Caller supplies reviewed producer records, successful runs and inventory from each run.
// This is a metadata gate; proof payload must still be independently checked after restore.
function monthlyArtifacts(month, reviewed, records, now) {
  if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(month) || !Number.isFinite(now))
    throw new Error("invalid month or verification time");
  const result = {};
  for (const kind of ["selection","sizing"]) {
    const pin = reviewed[kind], rows = records[kind] ?? [];
    if (!pin || pin.month !== month || !/^[a-f0-9]{40}$/.test(pin.sha) ||
        !Number.isSafeInteger(pin.runId) || pin.runId < 1)
      throw new Error(kind + ": no reviewed producer for target month");
    const matches = rows.filter(({run}) => run.id === pin.runId);
    if (matches.length !== 1) throw new Error(kind + ": ambiguous or missing pinned run");
    const {run, artifacts} = matches[0];
    if (run.repository?.full_name !== pin.repo || run.path !== pin.path ||
        run.head_branch !== pin.branch || run.head_sha !== pin.sha ||
        run.status !== "completed" || run.conclusion !== "success")
      throw new Error(kind + ": untrusted or incomplete run");
    const name = "smallcap-v2-" + kind + "-" + month;
    const found = artifacts.filter(a => a.name === name);
    if (found.length !== 1) throw new Error(kind + ": ambiguous or missing proof artifact");
    const a = found[0];
    if (a.expired !== false || !(Date.parse(a.expires_at) > now) ||
        a.workflow_run?.id !== run.id || a.workflow_run?.head_sha !== pin.sha ||
        !Number.isSafeInteger(a.id) || a.id < 1 ||
        !Number.isSafeInteger(a.size_in_bytes) || a.size_in_bytes < 1)
      throw new Error(kind + ": unhealthy or mismatched proof artifact");
    result[kind] = { runId: run.id, artifactId: a.id };
  }
  return result;
}
if (typeof module !== "undefined") module.exports = monthlyArtifacts;
