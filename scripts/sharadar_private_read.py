"""Shared private Sharadar table reader; only authenticated local files are exposed to consumers.
No raw data or credentials printed. Source archive format matches sharadar_bulk_collect.py.
"""
import os, pathlib, zipfile, sys, hashlib, json
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

MAGIC=b"SHARADAR1"
HEADER=len(MAGIC)+16+12
def restore(enc, target):
    secret=os.environ.get("WORKBENCH_DATA_KEY","").strip()
    if len(secret)<16: raise RuntimeError("missing encryption key")
    tmp=target.with_suffix(".tmp")
    try:
        with enc.open("rb") as src,tmp.open("wb") as dst:
            header=src.read(HEADER)
            if header[:len(MAGIC)]!=MAGIC: raise RuntimeError("archive format")
            salt=header[len(MAGIC):len(MAGIC)+16];nonce=header[-12:]
            key=hashlib.pbkdf2_hmac("sha256",secret.encode(),salt,600000,32)
            remaining=enc.stat().st_size-HEADER-16
            if remaining<=0: raise RuntimeError("empty ciphertext")
            src.seek(-16,2);tag=src.read(16);src.seek(HEADER)
            dec=Cipher(algorithms.AES(key),modes.GCM(nonce,tag)).decryptor()
            dec.authenticate_additional_data(header)
            while remaining:
                chunk=src.read(min(4*1024*1024,remaining))
                if not chunk: raise RuntimeError("truncated")
                remaining-=len(chunk);dst.write(dec.update(chunk))
            dst.write(dec.finalize())
        tmp.replace(target)
    finally: tmp.unlink(missing_ok=True)
def unpack_table(enc, root, table):
    import shutil
    zp=root/(table+".zip");csv=root/(table+".csv")
    try:
        restore(enc,zp)
        with zipfile.ZipFile(zp) as z:
            files=[i for i in z.infolist() if not i.is_dir() and i.filename.lower().endswith(".csv")]
            if len(files)!=1: raise RuntimeError("unexpected table layout")
            with z.open(files[0]) as r,csv.open("wb") as w: shutil.copyfileobj(r,w,4*1024*1024)
    finally: zp.unlink(missing_ok=True)
    return csv
def attach(db,root,table):
    csv=unpack_table(root/(table+".enc"),root,table)
    # Read as strings to avoid inferring dates or IDs from a partial sample.
    path=str(csv).replace("'","''")
    parquet=root/(table+".parquet")
    dest=str(parquet).replace("'","''")
    db.execute(f"COPY (SELECT * FROM read_csv('{path}',header=true,all_varchar=true)) TO '{dest}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    csv.unlink()
    (root/(table+".enc")).unlink()
    db.execute(f"CREATE VIEW {table} AS SELECT * FROM read_parquet('{dest}')")
    return parquet
def encrypt_output(source,target):
    from sharadar_bulk_collect import encrypt
    encrypt(source,target,os.environ["WORKBENCH_DATA_KEY"].strip())
