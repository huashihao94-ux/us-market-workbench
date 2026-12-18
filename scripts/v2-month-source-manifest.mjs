// Read-only admission for an independently verified encrypted source inventory.
// The caller must pin the successful audited run and its SHA, then attest the
// scope from decrypted source evidence, not from the requested collection end.
export function selectMonthSources({signal, trusted, required, manifest, now}) {
  const iso = x => typeof x === "string" && /^\d{4}-\d{2}-\d{2}$/.test(x)
      && Number.isFinite(Date.parse(x)) && new Date(x).toISOString().slice(0,10)===x;
  const id = x => Number.isSafeInteger(x) && x>0;
  const need = x => { if (!x) throw new Error("uncertified monthly source bundle"); };
  need(iso(signal) && iso(now) && signal<=now && Array.isArray(required) && required.length);
  need(trusted && manifest && id(trusted.run) && /^[a-f0-9]{40}$/.test(trusted.sha)
       && manifest.run===trusted.run && manifest.sha===trusted.sha
       && manifest.conclusion==="success" && manifest.signal===signal
       && Array.isArray(manifest.sources));
  const used = new Set();
  const result = required.map(r=>{
    need(iso(r.start) && iso(r.end) && r.start<=r.end && r.end<=signal
       && /^private-v2-bulk-(market|finance|dividend|execution)-\d{4}-\d{4}$/.test(r.name));
    const matches=manifest.sources.filter(s=>s.name===r.name);
    need(matches.length===1);
    const [s]=matches;
    need(id(s.artifact) && !used.has(s.artifact) && id(s.producerRun)
      && /^[a-f0-9]{40}$/.test(s.producerSha) && s.producerWorkflow==="smallcap-v2-bulk.yml"
      && s.authenticated===true && s.intervalVerified===true && iso(s.expiresOn) && s.expiresOn>now
      && iso(s.verifiedStart) && iso(s.verifiedEnd)
      && s.verifiedStart<=r.start && r.end<=s.verifiedEnd);
    used.add(s.artifact);
    return {name:s.name, artifact:s.artifact, producerRun:s.producerRun};
  });
  return result;
}
