"""Export only the verified historical aggregate dynamic account NAV, encrypted to the requesting research session."""
import json, os, sys, math
from pathlib import Path
from cryptography.hazmat.primitives import serialization, hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import smallcap_v2_full_history_research as source
PUBKEY="-----BEGIN PUBLIC KEY-----\nMIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAooOWsK6UjQ9w/PL8L8lQ\nt7nuD6Xow346DJnK4R9vmNl8bJ8mUF1mu1xzGLysmI4KkvawHwEoCBUerFlJZ8gq\nLXDwnNiubl2ua1JTCRe1h8BOoLj6KtryLuick9OOgy4TIbHt96s9lS3OAOYb007+\nvN4JfvfJknHO0w4neO3AHRlVy/CY319U8+uTCp46Xa+MLrJItdOuHkqsnTFjLo3z\nWuq/B9x11rqyrGbIf7GuY62fQC7rmj1PcJL7838cd75n9/eUzDqfLTu+OiuT8/Ri\n+z0mIf/gSrx+RLyMzJwFNfpmf78jSKKCsNi3TdJXSUsf35W0eU6vnxko+wu37cdV\nHwIDAQAB\n-----END PUBLIC KEY-----\n"
original=source.replay_both
captured={}
def capture(sessions,plans):
    monthly,full,risk=original(sessions,plans)
    captured["rows"]=[{"date":r["date"],"nav":r["nav"],"dailyReturn":r["dailyReturn"]} for r in risk if r["date"]<="20261127"]
    return monthly,full,risk
source.replay_both=capture
source.replay(Path(sys.argv[1]),Path(sys.argv[2]))
rows=captured["rows"]
assert len(rows)==3138 and rows[1]["date"]=="20140102" and rows[-1]["date"]=="20261127"
assert abs(rows[-1]["nav"]-13.840136052432069)<1e-7
assert all(math.isclose(rows[i]["nav"]/rows[i-1]["nav"]-1,rows[i]["dailyReturn"],rel_tol=1e-8,abs_tol=1e-12) for i in range(1,len(rows)))
data=json.dumps({"source_run":50079087625,"rows":rows},allow_nan=False,separators=(",",":")).encode()
pub=serialization.load_pem_public_key(PUBKEY.encode())
key=AESGCM.generate_key(bit_length=256);nonce=os.urandom(12)
wrapped=pub.encrypt(key,padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()),algorithm=hashes.SHA256(),label=None))
Path("dynamic-nav.enc").write_bytes(wrapped+nonce+AESGCM(key).encrypt(nonce,data,b"aggregate-nav-v1"))
print("Verified 3137 daily sessions against the pinned historical account; encrypted aggregate NAV exported.")
