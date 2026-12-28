# LSPrivilege

[中文](README_ZH.md)

LSPrivilege is a modular Android kernel privilege-escalation app for gaining temporary root on supported kernels and loading root managers such as KernelSU or APatch. It supports multiple exploit backends and currently ships CVE-2026-43499 and a clean-room CVE-2026-145930/DirtyWrap backend.

## Issue maintenance rules

- **Standalone device support requests are out of scope.** Requests to add a device, kernel, or profile, questions about support timelines, and requests for kernels that have patched the vulnerability used by the current exploit may be closed as not planned.
- Device-specific failure reports require an in-scope kernel. First parse your device's OTA package and test the generated profile. Open an issue only if parsing does not report that the vulnerability has been patched **and** privilege escalation still fails with that profile. Include your device model, OS/build version, full `uname -r` output, parsing result, and relevant failure logs. If the generated profile works, please submit a pull request to add it.
- Search [open and closed issues](https://github.com/LSPosed/LSPrivilege/issues?q=is%3Aissue) before filing. Add information about the same problem to the existing thread. A shared model or version alone does not establish a duplicate.
- Empty or unrelated posts may be closed as invalid. Success reports with no outstanding action may be closed as completed.
- Issues labeled `need more info` may be closed as not planned if 14 days pass without a substantive response to a specific request for information.

## Backends

| Backend | Matching | Notes |
|---|---|---|
| CVE-2026-43499 | Exact `uname -r` offset profile | PI-futex race routes; verified kernels are listed in [supported devices](docs/kernel_profiles/SUPPORTED_DEVICES.md). |
| CVE-2026-145930 / DirtyWrap | Single experimental `dirtywrap-default` V2 strategy with per-KMI `SUBLEVEL` ranges | Clean-room implementation with automatic KMI-to-DDK module selection. A range match is only a probe candidate, not proof of support. |

The [supported devices](docs/kernel_profiles/SUPPORTED_DEVICES.md) list covers CVE-2026-43499 only; CVE-2026-43499 requires an exact `uname -r` match.

DirtyWrap is experimental and has not been cold-device verified. A KMI/`SUBLEVEL` range match only makes the strategy a probe candidate: clean preflight rejections or clean failures fall through to the next candidate, while dirty or unknown failures stop the probe chain. After a dirty failure, further runs are blocked until the device reboots.

DirtyWrap prerequisites: aarch64; vulnerable, unpatched kTLS with `CONFIG_TLS` available (`tls` loaded if modular); `CONFIG_KPROBES`; `CONFIG_SECURITY_SELINUX_DEVELOP`; loadable temporary module (module signatures not forced, `CONFIG_RANDSTRUCT_NONE`); required `crash_dump` and `init -> vendor_modprobe` SELinux policy; enabled system log buffer.

## Use the app

1. Install a root manager APK from [KernelSU](https://github.com/tiann/KernelSU), [SukiSU Ultra](https://github.com/SukiSU-Ultra/SukiSU-Ultra), [BakaSU/ReSukiSU](https://github.com/Baka-SU/BakaSU), [KowSU](https://github.com/KOWX712/KernelSU), or [APatch](https://github.com/bmax121/APatch).
2. Install the LSPrivilege APK and open it.
3. Check the [backend requirements](#backends) for your kernel, then tap **Run**.

If Shizuku is enabled, start it with ADB before running LSPrivilege. Tap LSPrivilege's status card to grant access.

Any root manager that ships `libksud.so` or `libapd.so` provides `ksud`/`apd` for module loading. The built-in list (KernelSU, SukiSU Ultra, ReSukiSU, BakaSU, KowSU, APatch) is auto-detected, and other managers can be picked in **Settings → Root manager**. Without `ksud`/`apd`, escalation may still succeed, but no root-manager module is loaded regardless of backend.

## Add a kernel profile

You can import a profile without rebuilding the app:

- **Parse OTA link** accepts a full OTA ZIP URL.
- **Parse local image** accepts `boot.img` and an optional `xbl_config.img`.
- **Import offsets.conf (v2)** accepts a HOCON profile. **Import offsets.json (v1)** converts an older JSON report in the app.

Extractor output is an unverified candidate. The app checks missing or invalid fields before execution. Generating a profile does not prove device support. See the [porting guide](docs/kernel_profiles/README.md) for validation and built-in registration.

See the [MediaTek guide](docs/kernel_profiles/MEDIATEK.md) for image-based address recovery and the rooted-device fallback.

## Command-line tools

<details>
<summary>Run the native binary with an exported profile</summary>

Requires the Android NDK, `make`, Gradle, and ADB. An adb shell run skips the app's seccomp bypass stage.

```sh
python3 build.py userspace
python3 build.py profiles
adb push build/native/lsprivilege /data/local/tmp/lsprivilege
adb push "build/kernel-profiles/<release>.bin" /data/local/tmp/profile.bin
adb shell chmod 755 /data/local/tmp/lsprivilege
adb shell /data/local/tmp/lsprivilege --load-prebuilt-profile /data/local/tmp/profile.bin
```

</details>

<details>
<summary>Build DirtyWrap kernel modules</summary>

Requires Docker and local DDK images. `python3 build.py kernel` builds all backends and KMIs; `--module cve_2026_145930` selects one backend (all its KMIs), `--kmi android16-6.12` selects one KMI, and both together select one target.

```sh
python3 build.py kernel --module cve_2026_145930 --kmi android16-6.12
```

Local DDK images are auto-matched by the `io.ddk.kernel.src` label, requiring exactly one match per KMI; images are never pulled automatically. Outputs stay under `build/dirtywrap/`. `python3 build.py apk` packages modules already built there and does not invoke kernel module builds.

</details>

<details>
<summary>Build and run the offset extractor</summary>

Requires Rust. The extractor accepts a boot image, a full OTA ZIP, or an HTTP(S) URL.

```sh
python3 build.py extract
build/extract/release/lsprivilege-extract boot.img --xbl-config xbl_config.img --format conf --out profile.conf
build/extract/release/lsprivilege-extract OTA.zip --format conf --out profile.conf
```

Import `profile.conf` in the app. Omit `--xbl-config` if you do not have that image. The extractor rejects a patched `remove_waiter()` with exit code `6`.

</details>

## Reference

- [Profile schema](docs/kernel_profiles/PROFILE_SCHEMA.md) and [execution defaults](docs/kernel_profiles/defaults.md)
- [Native core](userspace/core/README.md) and [adding a component](docs/development/adding-a-component.md)

## Credits and license

- Files under [`kernel/`](kernel/README.md) are licensed under [GPL-2.0-only](kernel/LICENSE).
- All other parts of this repository are licensed under [GPL-3.0-or-later](LICENSE).

Based on:

- [NebuSec/CyberMeowfia](https://github.com/NebuSec/CyberMeowfia)
- [JoinChang/ghostlock-oneplus](https://github.com/JoinChang/ghostlock-oneplus)
- [x-spy/CVE-2026-43499-popsicle](https://github.com/x-spy/CVE-2026-43499-popsicle)

DirtyWrap backend credit:

- DirtyWrap research: [agus.red/DirtyWrap](https://agus.red/DirtyWrap) (Juan Agustin Niccolini / @agusnicco).
- This repository's DirtyWrap backend is an independent clean-room implementation; see [NOTICE](NOTICE) for provenance. No upstream DirtyWrap source code or prebuilt artifacts are vendored.
