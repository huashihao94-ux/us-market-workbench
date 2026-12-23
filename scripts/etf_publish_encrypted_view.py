"""Publish only authenticated ciphertext of the already validated private ETF HTML.
Uses the existing workbench data viewing passphrase; no plaintext in Git or logs.
"""
import argparse,base64,gzip,hashlib,json,os,re
from pathlib import Path
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

def envelope(market,asof,html,password):
    if len(password)<32: raise ValueError('workbench data key missing or too short')
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',asof): raise ValueError('invalid asof')
    if not html.startswith('<!doctype html>'): raise ValueError('invalid dashboard HTML')
    raw=json.dumps(dict(kind='etf-dashboard',market=market,asof=asof,synthetic=False,html=html),ensure_ascii=False,separators=(',',':')).encode()
    salt,iv=os.urandom(16),os.urandom(12)
    key=hashlib.pbkdf2_hmac('sha256',password.encode(),salt,600000,32)
    cipher=AESGCM(key).encrypt(iv,gzip.compress(raw,mtime=0),None)
    assert gzip.decompress(AESGCM(key).decrypt(iv,cipher,None))==raw
    b=lambda x:base64.b64encode(x).decode()
    return dict(version=1,kind='etf-dashboard',iterations=600000,compression='gzip',salt=b(salt),iv=b(iv),ciphertext=b(cipher))

def main():
    p=argparse.ArgumentParser();p.add_argument('market',choices=['A','US']);p.add_argument('html',type=Path);p.add_argument('source_status',type=Path);p.add_argument('output',type=Path);a=p.parse_args()
    status=json.loads(a.source_status.read_text()); windows=status['authorWindows']; assert windows['windowDataReady'] and windows['privatePackWritten']
    e=envelope(a.market,windows['asof'],a.html.read_text(),os.environ['WORKBENCH_DATA_KEY'])
    raw=json.dumps(e,separators=(',',':'))
    if len(raw)>90_000_000: raise ValueError('encrypted view exceeds safe Git file size')
    a.output.write_text(raw);print('Authenticated encrypted ETF view generated:',a.market,windows['asof'],len(raw),'bytes')
if __name__=='__main__':main()
