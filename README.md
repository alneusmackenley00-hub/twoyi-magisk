# TwoYi + Magisk

TwoYi (`io.twoyi`) runs a full Android guest inside a normal, non-rooted Android
app. The official 0.5.4 ROM ships **Superuser** (Koush's `su --daemon` +
`Superuser.apk`) to give the guest root.

This repo rebuilds that ROM with **Magisk** instead, and repacks the official
APK — no Gradle build, no Rust/NDK, no dependency on the dead `jcenter`.

## What changes inside the ROM

| path | before | after |
|---|---|---|
| `system/app/Superuser/` | Superuser.apk + odex/vdex | **deleted** |
| `system/xbin/su` | Superuser `su --daemon` | Magisk binary (`04750`) |
| `system/etc/init/init.superuser.rc` | `service su_daemon /system/xbin/su --daemon` | `service magiskd /data/adb/magisk/magisk --daemon` |
| `init.superuser.rc` (root) | duplicate `su_daemon` | neutralised |
| `data/adb/magisk/` | – | `magisk`, `magiskboot`, `magiskpolicy`, `busybox`, `magisk.apk` |
| `system/app/Magisk/Magisk.apk` | – | Magisk Manager (v31.1) |
| `rom.ini` | code `20220321182552` | code `20261225000000` (forces re-extract) |

`magiskd` is started by init (`class core` + `on boot`), and the original
`persist.sys.root_access` property triggers are preserved, so turning root off in
the guest still stops the daemon.

## How the build works

`.github/workflows/build.yml` runs on a GitHub runner:

1. downloads the official `twoyi_0.5.4-03211927-release.apk`
2. extracts `assets/rootfs.7z` with `7z`
3. applies `overlay/` over the extracted ROM, deletes `Superuser`, bumps `rom.ini`
4. repacks `rootfs.7z` (`7z a -mx=5`) and sanity-checks the result
5. rewrites the APK zip with the new asset (old signature entries dropped)
6. `zipalign` + `apksigner sign` with a freshly generated key
7. uploads the APK as an artifact and publishes a release

Everything heavy happens on the runner; a phone only has to push this repo
(~25 MB of overlay).

## Install

```bash
# the APK is signed with a new key: uninstall the existing TwoYi first
adb uninstall io.twoyi
adb install twoyi-magisk.apk
```

Then open TwoYi, let it extract the ROM (~600 MB, first run only), and Magisk
Manager will be in the guest's app drawer.

## Notes / limits

* Magisk runs as a userspace daemon (`magiskd`) — there is no boot image to patch
  inside a container, so `magiskinit` is not used.
* Modules and `su` work; Zygisk injection depends on the guest's ability to
  ptrace zygote and may not work in every TwoYi build.
* The guest is permissive/no-SELinux (the container has no policy loaded), which
  is why no `seclabel` is needed on the service.
* `overlay/` is extracted from the official ROM only as *replacement* files; the
  rest of the ROM stays byte-identical to upstream.
