"""Encrypt a resumable Tushare SQLite history without publishing plaintext.

File format: magic + random salt + random GCM nonce + zlib-compressed AES-GCM
ciphertext + authentication tag.  Decryption authenticates before accepting
the restored SQLite database.  Password is read ONLY from WORKBENCH_DATA_KEY.
"""
import argparse
import hashlib
import os
from pathlib import Path
import sqlite3
import zlib
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

MAGIC = b"TSDB1"
HEADER = len(MAGIC) + 16 + 12
TAG_BYTES = 16
CHUNK = 1024 * 1024


def password_key(salt):
    password = os.environ.get("WORKBENCH_DATA_KEY", "")
    if len(password) < 32:
        raise RuntimeError("WORKBENCH_DATA_KEY is missing or shorter than 32 characters")
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600000, 32)


def check_database(path):
    with sqlite3.connect(str(path)) as db:
        result = db.execute("PRAGMA integrity_check").fetchone()
        if not result or result[0] != "ok":
            raise RuntimeError("Decrypted historical database failed integrity check")
        count, first, last = db.execute(
            "SELECT COUNT(*), MIN(d), MAX(d) FROM daily"
        ).fetchone()
        if not count or not first or not last:
            raise RuntimeError("Decrypted historical database contains no trading days")
        print(f"Historical cache verified: {count} sessions, {first} through {last}")
        return count, first, last


def encrypt(source, target):
    check_database(source)
    salt, nonce = os.urandom(16), os.urandom(12)
    cipher = Cipher(algorithms.AES(password_key(salt)), modes.GCM(nonce)).encryptor()
    compressor = zlib.compressobj(level=6)
    temp = target.with_suffix(target.suffix + ".tmp")
    try:
        with source.open("rb") as inp, temp.open("wb") as out:
            out.write(MAGIC + salt + nonce)
            while chunk := inp.read(CHUNK):
                packed = compressor.compress(chunk)
                if packed:
                    out.write(cipher.update(packed))
            out.write(cipher.update(compressor.flush()))
            out.write(cipher.finalize())
            out.write(cipher.tag)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    print("Encrypted historical SQLite artifact written (plaintext not uploaded)")


def decrypt(source, target):
    if not source.is_file() or source.stat().st_size <= HEADER + TAG_BYTES:
        raise RuntimeError("Encrypted historical cache is missing or incomplete")
    temp = target.with_suffix(target.suffix + ".tmp")
    try:
        with source.open("rb") as inp, temp.open("wb") as out:
            header = inp.read(HEADER)
            if header[:len(MAGIC)] != MAGIC:
                raise RuntimeError("Unexpected private history archive format")
            salt, nonce = header[len(MAGIC):len(MAGIC)+16], header[-12:]
            inp.seek(-TAG_BYTES, os.SEEK_END)
            tag = inp.read(TAG_BYTES)
            remaining = source.stat().st_size - HEADER - TAG_BYTES
            inp.seek(HEADER)
            cipher = Cipher(algorithms.AES(password_key(salt)), modes.GCM(nonce, tag)).decryptor()
            decompressor = zlib.decompressobj()
            while remaining:
                block = inp.read(min(CHUNK, remaining))
                if not block:
                    raise RuntimeError("Encrypted history truncated")
                remaining -= len(block)
                out.write(decompressor.decompress(cipher.update(block)))
            cipher.finalize()  # Raises InvalidTag for wrong key or tampering
            out.write(decompressor.flush())
            if not decompressor.eof:
                raise RuntimeError("Compressed historical database is incomplete")
        check_database(temp)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    print("Historical cache restored and authenticated")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("encrypt", "decrypt", "check"))
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path, nargs="?")
    args = parser.parse_args()
    if args.operation == "check":
        check_database(args.source)
    elif args.target is None:
        parser.error("target required for encrypt/decrypt")
    elif args.operation == "encrypt":
        encrypt(args.source, args.target)
    else:
        decrypt(args.source, args.target)
