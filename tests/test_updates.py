"""Checks the signed update check: Ed25519 against RFC 8032's examples, a signed installer description made and
checked, every kind of change to it refused, GitHub's answer judged (signed, unsigned, swapped installer), and this
version's own .sig if it's in releases\\. Nothing goes on the network. Run: python tests\\test_updates.py"""
import base64
import json
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
from egrec import ed25519, updates  # noqa: E402

ok = True


def check(cond, what):
    global ok
    print(("  ok   " if cond else "  FAIL ") + what)
    ok &= bool(cond)


def refused(manifest, release="1.2.0", public=None):
    try:
        updates.check_manifest(manifest, release, public)
    except updates.UpdateError as e:
        return str(e)
    return ""


print("Ed25519 (RFC 8032, section 7.1):")
for n, (secret, public, message, signature) in enumerate((
        ("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
         "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
         "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5"
         "f0595bbe24655141438e7a100b"),
        ("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
         "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
         "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2e"
         "aeb4302aeeb00d291612bb0c00")), 1):
    secret, public, message, signature = (bytes.fromhex(x) for x in (secret, public, message, signature))
    check(ed25519.public_key(secret) == public, f"test {n}: public key")
    check(ed25519.sign(secret, message) == signature, f"test {n}: signature")
    check(ed25519.verify(public, message, signature), f"test {n}: signature checks")
    check(not ed25519.verify(public, message + b"!", signature), f"test {n}: a changed message fails")
    check(not ed25519.verify(public, message, signature[:-1] + bytes([signature[-1] ^ 1])),
          f"test {n}: a changed signature fails")

print("a signed installer description:")
check(len(updates.PUBLIC_KEY) == 32, "PUBLIC_KEY is an Ed25519 public key")
secret = ed25519.new_secret()
public = ed25519.public_key(secret)
digest = "AB" * 32
good = updates.make_manifest(secret, "1.2.0", 150_000_000, digest, "Hindsight-Setup-1.2.0.exe")
check(updates.check_manifest(good, "1.2.0", public) == (150_000_000, "ab" * 32), "made and checked; SHA-256 lower case")
check(updates.check_manifest(good, "v1.2.0", public) == (150_000_000, "ab" * 32), "a tag with a v matches")
check(refused(good) == "it isn't signed with Hindsight's release key", "another key's signature is refused")
for field, value in (("size", 150_000_001), ("sha256", "cd" * 32), ("version", "1.3.0")):
    changed = dict(good, **{field: value})
    check(refused(changed, public=public) == "it isn't signed with Hindsight's release key",
          f"a changed {field} is refused")
check(refused(good, "1.3.0", public).startswith("it's signed as version 1.2.0"),
      "an older installer passed off as a newer release is refused")
moved = updates.make_manifest(secret, "1.2.0", 150_000_000, digest, "Other.exe")
check(refused(moved, public=public) == "it's signed as Other.exe, not Hindsight-Setup-1.2.0.exe",
      "a signature for another file is refused")
check(refused(dict(good, file=None), public=public) == "its description can't be read", "no file name is refused")
for what, bad in (("not a dictionary", ["x"]), ("no signature", dict(good, signature="")),
                  ("a signature that isn't base64", dict(good, signature="%%%")),
                  ("a size that's true", dict(good, size=True)), ("a size of 0", dict(good, size=0)),
                  ("a SHA-256 that isn't hex", dict(good, sha256="zz" * 32)),
                  ("a short SHA-256", dict(good, sha256="ab" * 31)),
                  ("a version that's a number", dict(good, version=1.2))):
    check(refused(bad, public=public), f"{what} is refused")

print("GitHub's answer:")
real_get, real_key = updates._get, updates.PUBLIC_KEY
updates.PUBLIC_KEY = public
sig_bytes = json.dumps(good).encode()


def answer(assets):
    def fake_get(url, limit, accept):
        if url == updates.URL:
            return json.dumps({"tag_name": "v1.2.0", "html_url": "https://example.invalid/r", "assets": assets}).encode()
        if url == "sig":
            if len(sig_bytes) > limit:
                raise updates.UpdateError("too long")
            return sig_bytes
        raise AssertionError(url)
    updates._get = fake_get
    got = updates._ask()
    return (got.version, got.page, got.unsigned) if got else None


setup = {"name": "Hindsight-Setup-1.2.0.exe", "size": 150_000_000, "digest": "sha256:" + "ab" * 32,
         "browser_download_url": f"{updates.PAGE}/releases/download/v1.2.0/Hindsight-Setup-1.2.0.exe"}
sig = {"name": "Hindsight-Setup-1.2.0.exe.sig", "browser_download_url": "sig"}
check(answer([setup, sig]) == ("1.2.0", "https://example.invalid/r", ""), "a signed release is offered")
check(updates._ask().url == setup["browser_download_url"] and updates._ask().size == 150_000_000,
      "with its installer's address and signed size")
check(answer([dict(setup, digest=None), sig])[2] == "", "a release without GitHub's digest is offered on size alone")
check(answer([setup])[2] == "it has no signed installer", "a release without a .sig isn't offered")
check(answer([sig])[2] == "it has no signed installer", "a release without the installer isn't offered")
check(answer([dict(setup, size=1), sig])[2] == "its installer isn't the one that was signed",
      "an installer of another size isn't offered")
check(answer([dict(setup, digest="sha256:" + "cd" * 32), sig])[2] == "its installer isn't the one that was signed",
      "an installer with another SHA-256 isn't offered")
check(answer([dict(setup, browser_download_url="https://example.invalid/x.exe"), sig])[2] ==
      "its installer isn't on Hindsight's own page", "an installer somewhere else isn't offered")
sig_bytes = json.dumps(dict(good, size=1)).encode()
check(answer([setup, sig])[2] == "it isn't signed with Hindsight's release key", "a forged .sig isn't offered")
sig_bytes = b"x" * (updates.MAX_SIG + 1)
check(answer([setup, sig])[2], "a .sig that's far too long isn't offered")
updates._get, updates.PUBLIC_KEY = real_get, real_key

print("this version's release:")
sig_path = os.path.join(ROOT, "releases", updates.sig_name(updates.VERSION))
if os.path.exists(sig_path):
    with open(sig_path, encoding="utf-8") as f:
        manifest = json.load(f)
    size, digest = updates.check_manifest(manifest, updates.VERSION)
    check(size > 0, f"{os.path.basename(sig_path)} is signed with Hindsight's release key")
    check(base64.b64decode(manifest["signature"]) and len(base64.b64decode(manifest["signature"])) == 64,
          "its signature is 64 bytes")
else:
    print(f"  (no {os.path.basename(sig_path)} in releases\\: skipped)")

print("all ok" if ok else "SOME CHECKS FAILED")
sys.exit(0 if ok else 1)
