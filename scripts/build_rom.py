#!/usr/bin/env python3
"""Rebuild TwoYi's rootfs.7z with Magisk (instead of Superuser) and repack the APK.

Runs on a Linux x86_64 runner: uses the real `7z` binary, so the ROM is repacked
natively and no archive is ever rebuilt on a phone.
"""
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile

APK_URL = ("https://github.com/twoyi/twoyi/releases/download/0.5.4/"
           "twoyi_0.5.4-03211927-release.apk")
SRC_APK = "in/twoyi-release.apk"
WORK = "work"
ROM = os.path.join(WORK, "rom")            # will contain rom/rootfs/...
NEW_ROM7Z = os.path.join(WORK, "rootfs.7z")
UNSIGNED = "out/twoyi-unsigned.apk"
OVERLAY = "overlay"
# relative links 7z 26 refuses to create on extraction
SKIPPED_LINKS = {
    "sbin/ueventd": "../init",
    "sbin/watchdogd": "../init",
    "system/bin/su": "../xbin/su",
}
ROM_VERSION = "1.0.0-magisk-20261225"
ROM_CODE = "20261225000000"

# overlay path (relative to rootfs/) -> unix mode
MODES = {
    "system/xbin/su": 0o4750,
    "system/etc/init/init.superuser.rc": 0o644,
    "init.superuser.rc": 0o644,
    "data/adb": 0o700,
    "data/adb/magisk": 0o700,
    "data/adb/magisk/magisk": 0o755,
    "data/adb/magisk/magiskboot": 0o755,
    "data/adb/magisk/magiskpolicy": 0o755,
    "data/adb/magisk/busybox": 0o755,
    "data/adb/magisk/magisk.apk": 0o644,
    "system/app/Magisk": 0o755,
    "system/app/Magisk/Magisk.apk": 0o644,
}


def log(*a):
    print("[build]", *a, flush=True)


def run(cmd, cwd=None, ok_rc=(0,)):
    log("$", " ".join(cmd) if isinstance(cmd, list) else cmd)
    r = subprocess.run(cmd, cwd=cwd)
    if r.returncode not in ok_rc:
        raise subprocess.CalledProcessError(r.returncode, cmd)
    if r.returncode != 0:
        log("  (7z returned %d - tolerated, links recreated below)" % r.returncode)
    return r.returncode


def download():
    os.makedirs(os.path.dirname(SRC_APK), exist_ok=True)
    if os.path.exists(SRC_APK) and os.path.getsize(SRC_APK) > 100_000_000:
        log("using cached apk")
        return
    log("downloading official apk ...")
    req = urllib.request.Request(APK_URL, headers={"User-Agent": "twoyi-magisk"})
    with urllib.request.urlopen(req) as r, open(SRC_APK, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)
    log("apk size %.1f MB" % (os.path.getsize(SRC_APK) / 1e6))


def unpack_rom():
    shutil.rmtree(WORK, ignore_errors=True)
    os.makedirs(WORK, exist_ok=True)
    with zipfile.ZipFile(SRC_APK) as z:
        z.extract("assets/rootfs.7z", WORK)
    src = os.path.join(WORK, "assets", "rootfs.7z")
    log("rootfs.7z %.1f MB" % (os.path.getsize(src) / 1e6))
    # 7z 26 refuses "dangerous" relative links (../init); recreate them below
    run(["7z", "x", "-y", "-o" + ROM, src], ok_rc=(0, 1, 2))

    root = os.path.join(ROM, "rootfs")
    for rel, target in SKIPPED_LINKS.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if os.path.islink(p) or os.path.exists(p):
            os.remove(p)
        os.symlink(target, p)
        log("  symlink %s -> %s" % (rel, target))

    n_links = 0
    for dirpath, dirnames, filenames in os.walk(root):
        for n in list(dirnames) + filenames:
            if os.path.islink(os.path.join(dirpath, n)):
                n_links += 1
    log("symlinks in extracted rom: %d" % n_links)
    assert n_links >= 320, "too many symlinks missing"


def apply_overlay():
    root = os.path.join(ROM, "rootfs")
    # remove Superuser (app + odex + vdex)
    sup = os.path.join(root, "system/app/Superuser")
    if os.path.isdir(sup):
        shutil.rmtree(sup)
        log("removed system/app/Superuser")
    else:
        log("WARNING: Superuser dir not found")

    for rel, mode in MODES.items():
        src = os.path.join(OVERLAY, rel)
        dst = os.path.join(root, rel)
        if not os.path.exists(src):
            log("WARNING: overlay missing", rel)
            continue
        if os.path.isdir(src):
            os.makedirs(dst, exist_ok=True)
        else:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
        os.chmod(dst, mode)
        log("  %-40s %04o" % (rel, mode))

    # bump rom.ini so existing installs re-extract
    ini = os.path.join(root, "rom.ini")
    txt = ""
    if os.path.exists(ini):
        txt = open(ini).read()
    lines = []
    seen_code = seen_ver = False
    for line in txt.splitlines():
        if line.startswith("code="):
            lines.append("code=" + ROM_CODE); seen_code = True
        elif line.startswith("version="):
            lines.append("version=" + ROM_VERSION); seen_ver = True
        else:
            lines.append(line)
    if not seen_code:
        lines.append("code=" + ROM_CODE)
    if not seen_ver:
        lines.append("version=" + ROM_VERSION)
    open(ini, "w").write("\n".join(lines) + "\n")
    log("rom.ini ->", ROM_CODE, ROM_VERSION)


def make_readable():
    """Some ROM files are mode 0000; 7z runs as a normal user and must be able
    to read them, so grant u+rwX (the guest never needs mode 0 on these)."""
    root = os.path.join(ROM, "rootfs")
    fixed = 0
    for dirpath, dirnames, filenames in os.walk(root):
        for n in dirnames + filenames:
            p = os.path.join(dirpath, n)
            if os.path.islink(p):
                continue
            try:
                st = os.stat(p)
            except OSError:
                continue
            need = 0
            if not st.st_mode & 0o400:
                need |= 0o400
            if not st.st_mode & 0o100 and os.path.isdir(p):
                need |= 0o100
            if need:
                os.chmod(p, (st.st_mode & 0o7777) | need)
                fixed += 1
                log("  chmod +%o %s" % (need, os.path.relpath(p, root)))
    log("made %d entries readable" % fixed)


def pack_rom():
    if os.path.exists(NEW_ROM7Z):
        os.remove(NEW_ROM7Z)
    # 7z from inside WORK so entries are "rootfs/..."
    run(["7z", "a", "-t7z", "-mx=5", "-mmt=on", "-snl", "-bd",
         os.path.abspath(NEW_ROM7Z), "rootfs"], cwd=ROM)
    log("new rootfs.7z %.1f MB" % (os.path.getsize(NEW_ROM7Z) / 1e6))

    # sanity check
    out = subprocess.run(["7z", "l", NEW_ROM7Z], capture_output=True, text=True).stdout
    for must in ["rootfs/system/xbin/su", "rootfs/data/adb/magisk/magisk",
                 "rootfs/system/app/Magisk/Magisk.apk", "rootfs/init"]:
        assert must in out, "missing in new archive: " + must
    assert "rootfs/system/app/Superuser" not in out, "Superuser still present!"
    log("archive sanity check OK")


def repack_apk():
    os.makedirs("out", exist_ok=True)
    if os.path.exists(UNSIGNED):
        os.remove(UNSIGNED)
    with zipfile.ZipFile(SRC_APK) as src, zipfile.ZipFile(UNSIGNED, "w") as dst:
        for item in src.infolist():
            name = item.filename
            if name == "assets/rootfs.7z":
                continue
            if name.startswith("META-INF/") and (name.endswith((".SF", ".RSA", ".DSA", ".EC"))
                                                 or name == "META-INF/MANIFEST.MF"):
                continue
            dst.writestr(item, src.read(name))
        # keep the original storage method for the big asset
        with zipfile.ZipFile(SRC_APK) as src:
            try:
                ctype = src.getinfo("assets/rootfs.7z").compress_type
            except KeyError:
                ctype = zipfile.ZIP_STORED
        dst.write(NEW_ROM7Z, "assets/rootfs.7z", compress_type=ctype)
    log("unsigned apk %.1f MB" % (os.path.getsize(UNSIGNED) / 1e6))


def main():
    download()
    unpack_rom()
    apply_overlay()
    make_readable()
    pack_rom()
    repack_apk()
    log("done")


if __name__ == "__main__":
    main()
