# AGENTS.md

LSPrivilege: Android temporary kernel privilege-escalation tool. Uses a PI-futex race to run W1 (SELinux), W2 (cred/uid 0), and W3 (seccomp), then hands off to a root child to load root-manager modules. Kernels match by exact `uname -r` against HOCON profiles.

## Repository layout & build

| Path | Role |
|---|---|
| `build.py` | Root build/test orchestrator (stdlib Python 3). All outputs go under `build/`. |
| `app/` | Self-contained Android Gradle project (Kotlin/Compose UI, Shizuku, `app/profile-core/`). Keep all Gradle files inside `app/`. |
| `userspace/` | C++23 native runtime (`userspace/core/`), Makefile builds `build/native/lsprivilege`. |
| `tools/` | Rust offset extractor (`tools/extract_rs/`), `cmp_disasm.py`, firmware/MTK helpers. |

```sh
python3 build.py native             # NDK build -> build/native/lsprivilege + stripped jniLibs
python3 build.py extract            # Host Rust extractor (use --android for arm64)
python3 build.py apk                # Debug APK (use --release for release)
python3 build.py profiles           # Export PRIV1 .bin files -> build/kernel-profiles/
python3 build.py test               # Native host + dataflow + Kotlin + Rust tests
python3 build.py lint               # clang-tidy (0 findings required)
python3 build.py compile-db         # Generate build/compile_commands.json for IDEs
python3 tools/cmp_disasm.py <baseline> build/native/lsprivilege
```

## Hard invariants

- **Process boundary**: `liblsprivilege.so` is an executable PIE ELF launched via `ProcessBuilder`, not JNI. CLI: `--lsprivilege-app-call` (PRIV1 via stdin) or `--load-prebuilt-profile <bin>`.
- **Component pipeline**: `Pipeline<Frontend, Backend, Middleware>` is fixed at compile time. `userspace/core/route/component_catalog.hpp` is the single authority for availability and dispatch. Selection comes explicitly from profile/wire, never inferred from kernel version. See [adding-a-component.md](docs/development/adding-a-component.md) when adding components.
- **Wire & config authority**: PRIV1 v2 (`header + sections[name -> fields[name -> u64]]`, presence = key exists) and HOCON profiles are the sole config authority. Do not bump the wire version or add config env vars (only `LSPRIVILEGE_HOME`, `TMPDIR`, `LSPRIVILEGE_KSU_LOG` are allowed).
- **Native <-> Kotlin sync**: Keep `userspace/core/profile/model.h` (`RouteKind`/`kRouteCatalog`) and `profile/binary.cpp` field tables synchronized with `app/profile-core` (`RouteKind.kt`, `*Config.kt` `entries()/apply()/from()`, `NativeProfile.kt`). Put route-private fields in the route extension section.
- **Native C++23 rules**: `-fno-rtti`, static libc++, `-Wall -Wextra -Wconversion -Wsign-conversion` (0 warnings, 0 `clang-tidy` findings). Use includes relative to `userspace/core` (e.g. `#include "route/tcp_zerocopy_route.h"`).
- **Global state & PI race window**: Only `g_exploit_session` (mutable singleton) and `g_direct_map_end` (read-only after startup) are permitted as globals. No virtual dispatch, exceptions, allocations, or blocking logging in the PI race window. Routes follow `prepare -> execute -> disarm -> destroy` and report only via `status`.
- **Frozen code**: Do not rewrite `userspace/core/kernelsnitch/` (ported upstream) or expand `LegacyProfileConverter.kt` (v1 `offsets.json` compatibility stays Kotlin-only; native does not parse v1).

## Core attack-path review (only when touched)

Apply these checks only when editing waiter/race/payload/route/exec code or its resource preparation/cleanup paths:

- **Ownership & UAF**: Trace creator, owner, borrowers, access intervals, and teardown for every key object/resource. Verify no UAF on any non-target resource (only the intentional vulnerability target is excepted).
- **Teardown order**: Verify cleanup across success, failure, retry, cancel, and early-return paths. Do not alter the stop-access -> unlink/sync -> reclaim order for PI memory and waiters.
- **Disassembly & device gate**: Run `tools/cmp_disasm.py` against a confirmed baseline binary and inspect attack + prepare/cleanup machine code order before accepting changes. Require cold-device verification (fixed CPU pair, single route, clean boot without KernelSU) before marking a path/profile supported. `KERNEL-PANIC-01` is a known timing/environment issue; attributing it to code requires same-build cold-device reproduction and stack evidence.

## Documentation & repo hygiene

- **Language split**: Agent/developer docs (`AGENTS.md`, `userspace/core/README.md`, `docs/development/*.md`) are **English-only**. Keep EN/ZH pairs only for user-facing docs (`README*.md`, `docs/kernel_profiles/*`, `tools/mtk-phys/README*.md`).
- **No doc slop**: Do not add process/philosophy/meta-writing docs. Do not duplicate rules already enforced by compiler flags, linters, or tests.
- **No volatile facts**: Do not hardcode test/profile counts, directory dumps, or git-history file lists in docs (`git log` is the history index). Do not leave completed temporary plans in the working tree.
- **Git**: Branch flow `very-not-stable-dev` -> `main`; Conventional Commits (`type(scope): summary`). Do not commit or push unless explicitly asked. Never commit `build/`, `*.so`, or `local.properties`.
