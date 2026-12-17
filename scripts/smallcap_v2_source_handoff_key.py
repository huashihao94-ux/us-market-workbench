import base64, hashlib, os
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, PublicFormat, NoEncryption
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
key=rsa.generate_private_key(public_exponent=65537,key_size=3072)
pub=key.public_key().public_bytes(Encoding.PEM,PublicFormat.SubjectPublicKeyInfo)
private=key.private_bytes(Encoding.PEM,PrivateFormat.PKCS8,NoEncryption())
nonce=os.urandom(12); secret=hashlib.sha256(os.environ["WORKBENCH_DATA_KEY"].encode()).digest()
Path("handoff-key.enc").write_bytes(nonce+AESGCM(secret).encrypt(nonce,private,b"sw-source-handoff-v1"))
print("SW_HANDOFF_PUBLIC_KEY="+base64.b64encode(pub).decode(),flush=True)
