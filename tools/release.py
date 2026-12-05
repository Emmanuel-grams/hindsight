"""Making a release of Hindsight: sign the installer for the update check, publish it on GitHub, keep the key safe.

    python tools\\release.py keygen          once: make the release key; prints its public half, which goes in
                                            egrec\\updates.py (PUBLIC_KEY)
    python tools\\release.py sign            write releases\\Hindsight-Setup-<version>.exe.sig: the installer's
                                            version, size and SHA-256, signed (after make_installer.ps1 -Build)
    python tools\\release.py publish [--notes-file F]
                                            create the GitHub release v<version> with the installer and its .sig
    python tools\\release.py check [FILE]    check an installer's .sig the way Hindsight does (default: this version's)
    python tools\\release.py backup FILE     write the key, unencrypted, to FILE, for safe keeping
    python tools\\release.py restore FILE    take the key back from a backup, on this PC and Windows account

The key never goes near the project: it's kept in %LOCALAPPDATA%\\Hindsight release\\release-signing.key, encrypted
for this Windows user (DPAPI), and not in %LOCALAPPDATA%\\Hindsight, which uninstalling Hindsight empties. Keep a
backup somewhere safe (a password manager, a USB stick). Without the key no update can be signed, and copies of
Hindsight already out there would need one update by hand, to a version that trusts a new key.
"""
from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from egrec import ed25519, updates  # noqa: E402

VERSION = updates.VERSION
KEY_FILE = Path(os.environ.get("HINDSIGHT_SIGNING_KEY") or
                Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Hindsight release" / "release-signing.key")
RELEASES = ROOT / "releases"


class Problem(Exception):
    pass


# ---------------------------------------------------------------- the key, encrypted for this Windows user

class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if not fn(ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)):
        raise OSError("DPAPI call failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _store(secret: bytes):
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_text("dpapi:" + base64.b64encode(_dpapi(secret.hex().encode("ascii"), True)).decode("ascii"),
                        encoding="ascii")


def load_key() -> bytes:
    try:
        text = KEY_FILE.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        raise Problem(f"No release key at {KEY_FILE}: make one (keygen) or restore a backup (restore FILE).") from None
    try:
        kind, _, payload = text.partition(":")
        if kind != "dpapi":
            raise ValueError(kind)
        secret = bytes.fromhex(_dpapi(base64.b64decode(payload), False).decode("ascii"))
    except (OSError, ValueError):
        secret = b""
    if len(secret) != 32:
        raise Problem(f"{KEY_FILE} can't be read: it can only be decrypted on the PC and Windows account that made "
                      "it. Restore it from the backup.")
    return secret


def keygen() -> None:
    if KEY_FILE.exists():
        raise Problem(f"There's already a release key at {KEY_FILE}. Delete it first if you mean to replace it "
                      "(copies of Hindsight that trust it would then need one update by hand).")
    secret = ed25519.new_secret()
    _store(secret)
    print(f"Made the release key: {KEY_FILE}")
    print(f"Its public half, for PUBLIC_KEY in egrec/updates.py:\n{ed25519.public_key(secret).hex()}")


def _matches(secret: bytes):
    if ed25519.public_key(secret) != updates.PUBLIC_KEY:
        raise Problem("This release key isn't the one in egrec/updates.py (PUBLIC_KEY).")


def backup(target: Path) -> None:
    if target.exists():
        raise Problem(f"{target} is already there.")
    secret = load_key()
    _matches(secret)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        f"# Hindsight's release key (Ed25519), backed up {time.strftime('%Y-%m-%d')}.\n"
        f"# Public half (in egrec/updates.py): {ed25519.public_key(secret).hex()}\n"
        "# It signs Hindsight's installers: whoever has it can sign an update that copies of Hindsight will trust.\n"
        "# Keep it where only you can reach it (a password manager, a USB stick in a drawer); not in a cloud folder,\n"
        "# not in git, not in an email.\n"
        "# To use it on a new PC or Windows account:  python tools\\release.py restore \"<this file>\"\n"
        f"{secret.hex()}\n", encoding="ascii")
    print(f"Wrote the release key to {target}. It isn't encrypted: keep it somewhere only you can reach.")


def restore(source: Path) -> None:
    try:
        lines = [ln.strip() for ln in source.read_text(encoding="ascii").splitlines()]
        secret = bytes.fromhex("".join(ln for ln in lines if ln and not ln.startswith("#")))
    except (OSError, ValueError) as e:
        raise Problem(f"{source} can't be read as a release key ({e}).") from None
    if len(secret) != 32:
        raise Problem(f"{source} isn't a release key.")
    _matches(secret)
    if KEY_FILE.exists():
        raise Problem(f"There's already a release key at {KEY_FILE}.")
    _store(secret)
    print(f"Restored the release key: {KEY_FILE}. Keep {source} somewhere only you can reach.")


# ---------------------------------------------------------------- signing and publishing

def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def sign(setup: Path) -> Path:
    if not setup.is_file():
        raise Problem(f"No {setup}: build it first (installer\\make_installer.ps1 -Build).")
    secret = load_key()
    _matches(secret)
    manifest = updates.make_manifest(secret, VERSION, setup.stat().st_size, sha256_of(setup), setup.name)
    updates.check_manifest(manifest, VERSION)                   # as Hindsight will check it
    out = setup.with_name(setup.name + ".sig")
    out.write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    print(f"Signed {setup.name} ({manifest['size']:,} bytes, SHA-256 {manifest['sha256']}): {out}")
    return out


def check(sig: Path) -> tuple[int, str]:
    setup = sig.with_name(sig.name.removesuffix(".sig"))
    version = setup.stem.removeprefix("Hindsight-Setup-")
    try:
        manifest = json.loads(sig.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Problem(f"{sig} can't be read ({e}).") from None
    size, digest = updates.check_manifest(manifest, version, file=setup.name)
    if not setup.is_file() or setup.stat().st_size != size or sha256_of(setup) != digest:
        raise Problem(f"{setup.name} isn't the file that was signed (or isn't beside its .sig): sign it again.")
    print(f"{setup.name}: signed with Hindsight's release key ({size:,} bytes, SHA-256 {digest}).")
    return size, digest


def gh() -> str:
    found = shutil.which("gh") or r"C:\Program Files\GitHub CLI\gh.exe"
    if not Path(found).exists():
        raise Problem("The GitHub CLI (gh) isn't installed.")
    return found


def publish(notes_file: Path | None) -> None:
    setup = RELEASES / updates.setup_name(VERSION)
    sig = setup.with_name(setup.name + ".sig")
    check(sig)
    command = [gh(), "release", "create", f"v{VERSION}", str(setup), str(sig), "--repo", updates.REPO, "--title",
               f"Hindsight {VERSION}", "--target", "main"]
    command += ["--notes-file", str(notes_file)] if notes_file else ["--notes", ""]
    subprocess.run(command, check=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog=r"python tools\release.py", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("keygen")
    sub.add_parser("sign")
    p = sub.add_parser("publish")
    p.add_argument("--notes-file", type=Path)
    p = sub.add_parser("check")
    p.add_argument("file", nargs="?", type=Path,
                   default=RELEASES / (updates.setup_name(VERSION) + ".sig"))
    for name in ("backup", "restore"):
        p = sub.add_parser(name)
        p.add_argument("file", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "keygen":
            keygen()
        elif args.command == "sign":
            sign(RELEASES / updates.setup_name(VERSION))
        elif args.command == "publish":
            publish(args.notes_file)
        elif args.command == "check":
            check(args.file)
        else:
            (backup if args.command == "backup" else restore)(args.file)
    except (Problem, updates.UpdateError) as e:
        print(e, file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as e:
        return e.returncode or 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
