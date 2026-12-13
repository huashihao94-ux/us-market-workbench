"""Download licensed data only inside account-controlled runner; publish only encrypted archives.
Archive v1: magic SHARADAR1, 16-byte salt, 12-byte nonce, ciphertext, 16-byte GCM tag.
PBKDF2-HMAC-SHA256 600000 rounds; AAD = magic+salt+nonce.
No raw rows, URLs, keys, or exception messages in logs.
"""
import csv, hashlib, io, json, os, pathlib, secrets, sys, urllib.error, urllib.parse, urllib.request, zipfile
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes

FIELDS = {
    "stocks": {"ticker","date","close","closeadj","closeunadj","volume"},
    "funds": {"ticker","date","close","closeadj","closeunadj","volume"},
    "daily": {"ticker","date","marketcap","pe","pb","ps","evebitda"},
    "fundamentals": {"ticker","date","dimension","calendardate","netinc","revenue"},
    "actions": {"ticker","date","action"},
    "sp500": {"ticker","date","action"},
    "tickers": {"ticker","name"},
}
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None
opener=urllib.request.build_opener(NoRedirect())
def fetch_zip(table, key, path):
    url="https://api.sharadar.com/v1.0/data/"+table+"?"+urllib.parse.urlencode({"api_key":key,"years":"full"})
    try:
        with opener.open(url,timeout=45) as r:
            raise RuntimeError("expected signed redirect")
    except urllib.error.HTTPError as e:
        if e.code not in (301,302,303,307,308):
            print(json.dumps({"table":table,"http":e.code}),flush=True)
            raise RuntimeError("bulk permission") from None
        dest=e.headers.get("Location","")
    u=urllib.parse.urlsplit(dest)
    if u.scheme!="https" or not u.hostname or u.username or u.password:
        raise RuntimeError("unsafe redirect")
    count=0
    with opener.open(dest,timeout=90) as r, path.open("wb") as out:
        expected=r.headers.get("Content-Length")
        while True:
            b=r.read(4*1024*1024)
            if not b: break
            out.write(b);count+=len(b)
        if expected and count!=int(expected): raise RuntimeError("truncated")
    if count<100: raise RuntimeError("empty download")
    return count
def validate(table,path):
    with zipfile.ZipFile(path) as z:
        files=[x for x in z.infolist() if not x.is_dir() and x.filename.lower().endswith(".csv")]
        if len(files)!=1: raise RuntimeError("unexpected archive layout")
        with z.open(files[0]) as raw, io.TextIOWrapper(raw,encoding="utf-8-sig",newline="") as stream:
            reader=csv.reader(stream)
            header=next(reader); columns=set(header)
            if not FIELDS[table]<=columns:
                print(json.dumps({"table":table,"missing_fields":sorted(FIELDS[table]-columns)}),flush=True)
                raise RuntimeError("missing columns")
            di=header.index("date") if "date" in columns else None
            ti=header.index("ticker")
            lo=None;hi=None;n=0;symbols=set();years={};dims=set()
            for row in reader:
                if len(row)!=len(header): raise RuntimeError("row length")
                n+=1
                if row[ti]: symbols.add(row[ti])
                if di is not None and row[di]:
                    d=row[di][:10]
                    lo=d if lo is None or d<lo else lo
                    hi=d if hi is None or d>hi else hi
                    years[d[:4]]=years.get(d[:4],0)+1
            if n==0: raise RuntimeError("empty table")
            return {"rows":n,"symbols":len(symbols),"earliest":lo,"latest":hi,"year_counts":years,"columns":header}
def encrypt(path,out,secret):
    salt=secrets.token_bytes(16);nonce=secrets.token_bytes(12);header=b"SHARADAR1"+salt+nonce
    key=PBKDF2HMAC(algorithm=hashes.SHA256(),length=32,salt=salt,iterations=600000).derive(secret.encode())
    encryptor=Cipher(algorithms.AES(key),modes.GCM(nonce)).encryptor()
    encryptor.authenticate_additional_data(header)
    with path.open("rb") as src,out.open("wb") as dst:
        dst.write(header)
        while True:
            chunk=src.read(4*1024*1024)
            if not chunk: break
            dst.write(encryptor.update(chunk))
        dst.write(encryptor.finalize());dst.write(encryptor.tag)
    # Authenticate the entire archive and compare plaintext hash before allowing upload.
    with out.open("rb") as src:
        if src.read(len(header))!=header: raise RuntimeError("header mismatch")
        src.seek(-16,2);tag=src.read(16);src.seek(len(header))
        dec=Cipher(algorithms.AES(key),modes.GCM(nonce,tag)).decryptor()
        dec.authenticate_additional_data(header)
        h=hashlib.sha256();remaining=path.stat().st_size
        while remaining:
            b=src.read(min(remaining,4*1024*1024))
            if not b: raise RuntimeError("ciphertext truncated")
            remaining-=len(b);h.update(dec.update(b))
        h.update(dec.finalize())
    with path.open("rb") as f:
        if h.digest()!=hashlib.file_digest(f,"sha256").digest(): raise RuntimeError("roundtrip mismatch")

def main():
    table=sys.argv[1];root=pathlib.Path(sys.argv[2])
    if table not in FIELDS: raise RuntimeError("unknown table")
    key=os.environ.get("SHARADAR_API_KEY","").strip();secret=os.environ.get("WORKBENCH_DATA_KEY","").strip()
    if not key or len(secret)<16: raise RuntimeError("missing or insufficient encryption key")
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    raw=root/(table+".zip");enc=root/(table+".enc")
    try:
        size=fetch_zip(table,key,raw)
        info=validate(table,raw)
        encrypt(raw,enc,secret)
        print(json.dumps({"table":table,"state":"encrypted_roundtrip_verified","bytes":size,**info}),flush=True)
    except Exception:
        enc.unlink(missing_ok=True);raise
    finally:
        raw.unlink(missing_ok=True)
if __name__=="__main__":
    try: main()
    except Exception as e:
        print(json.dumps({"state":"failed","error_type":type(e).__name__}),flush=True)
        sys.exit(1)
