import gzip, hashlib, os, sys
from pathlib import Path
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
root=Path(sys.argv[1]);envelope=(root/"handoff-key.enc").read_bytes()
key=hashlib.sha256(os.environ["WORKBENCH_DATA_KEY"].encode()).digest()
private=load_pem_private_key(AESGCM(key).decrypt(envelope[:12],envelope[12:],b"sw-source-handoff-v1"),password=None)
chunks=sorted(Path("private-v2-source-handoff").glob("*.enc"));assert len(chunks)==11
blob=b"".join(p.read_bytes() for p in chunks); n=private.key_size//8
session=private.decrypt(blob[:n],padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=None))
data=gzip.decompress(AESGCM(session).decrypt(blob[n:n+12],blob[n+12:],b"sw-file-v1"))
assert hashlib.sha256(data).hexdigest()=="15979d9cf8a3b83ccc8dadc967de52f35e667b4f4da5e4e4e3dd5a8bb1f17402"
(root/"source.xls").write_bytes(data)
print("Verified exact user-provided official source bytes",len(data))
