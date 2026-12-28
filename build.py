#!/usr/bin/env python3
"""Unified root build, test, lint, and IDE compile-db orchestrator for LSPrivilege.

Uses Python 3 standard library only. Keeps Gradle confined inside app/ and places
all build outputs under build/.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import platform
import posixpath
import re
import shutil
import struct
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APP_DIR = ROOT / "app"
USERSPACE_DIR = ROOT / "userspace"
EXTRACT_DIR = ROOT / "tools" / "extract_rs"
BUILD_DIR = ROOT / "build"
JNILIBS_ARM64 = BUILD_DIR / "jniLibs" / "arm64-v8a"
PAYLOAD_SOURCE_DIR = USERSPACE_DIR / "core" / "session" / "backend" / "cve_2026_145930" / "payloads"
PAYLOAD_BUILD_DIR = BUILD_DIR / "dirtywrap" / "payloads"
PAYLOAD_OUTPUT_NAME = "crash_dump_helper"
PAYLOAD_SIZE_LIMIT = 1024 * 1024
DIRTYWRAP_BUILD_DIR = BUILD_DIR / "dirtywrap"
DIRTYWRAP_MODULE_SOURCE_DIR = ROOT / "kernel" / "cve_2026_145930"
DIRTYWRAP_MODULE_WORK_DIR = DIRTYWRAP_BUILD_DIR / "work"
DIRTYWRAP_MODULE_OUTPUT_DIR = DIRTYWRAP_BUILD_DIR / "modules"
DIRTYWRAP_MODULE_SOURCES = ("dirtywrap.c", "Makefile")
DIRTYWRAP_MODULE_OUTPUT_NAME = "dirtywrap"
DIRTYWRAP_MODULE_SIZE_LIMIT = 64 * 1024 * 1024
DIRTYWRAP_APK_ASSET_ROOT = DIRTYWRAP_BUILD_DIR / "apk-assets"
DIRTYWRAP_APK_ASSET_DIR = DIRTYWRAP_APK_ASSET_ROOT / "dirtywrap"
DIRTYWRAP_HELPER_ASSET_NAME = "dirtywrap-crash-dump-helper"
DIRTYWRAP_PATH_PLACEHOLDERS = (
    b"DIRTYWRAP_PLACEHOLDER_FORWARDER_PATH",
    b"DIRTYWRAP_PLACEHOLDER_ROOT_SCRIPT_PATH",
    b"DIRTYWRAP_PLACEHOLDER_GATE_DIR_PATH",
)

DEFAULT_API = 35
IS_WINDOWS = os.name == "nt"


@dataclass(frozen=True)
class KernelModuleBackend:
    source_dir: Path
    kmis: tuple[str, ...]
    sources: tuple[str, ...]
    output_name: str


KERNEL_MODULE_BACKENDS: dict[str, KernelModuleBackend] = {
    "cve_2026_145930": KernelModuleBackend(
        source_dir=DIRTYWRAP_MODULE_SOURCE_DIR,
        kmis=(
            "android12-5.10",
            "android13-5.10",
            "android13-5.15",
            "android14-5.15",
            "android14-6.1",
            "android15-6.6",
            "android16-6.12",
            "android17-6.18",
        ),
        sources=DIRTYWRAP_MODULE_SOURCES,
        output_name=DIRTYWRAP_MODULE_OUTPUT_NAME,
    ),
}


def fail(msg: str) -> None:
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(1)


def run(
    cmd: list[str],
    *,
    cwd: Path = ROOT,
    env: dict[str, str] | None = None,
) -> None:
    printable = " ".join(cmd)
    print(f"+ [{cwd.relative_to(ROOT) if cwd != ROOT else '.'}] {printable}", flush=True)
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    proc = subprocess.run(cmd, cwd=str(cwd), env=merged_env)
    if proc.returncode != 0:
        sys.exit(proc.returncode)


def read_local_properties() -> dict[str, str]:
    props: dict[str, str] = {}
    # Prefer app/local.properties; fall back to root local.properties.
    for path in (ROOT / "local.properties", APP_DIR / "local.properties"):
        if not path.is_file():
            continue
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            val = val.strip().replace(r"\:", ":").replace(r"\\", "\\")
            if val:
                props[key.strip()] = val
    return props


def host_prebuilt_tag() -> str:
    sys_name = platform.system().lower()
    if sys_name == "windows":
        return "windows-x86_64"
    if sys_name == "darwin":
        return "darwin-x86_64"
    return "linux-x86_64"


def resolve_ondk(props: dict[str, str]) -> Path | None:
    raw = os.environ.get("ONDK_HOME") or props.get("ondk.dir")
    return Path(raw) if raw else None


def resolve_ndk(props: dict[str, str], *, required: bool = True) -> tuple[Path | None, bool]:
    ondk = resolve_ondk(props)
    if ondk is not None:
        return ondk, True

    for var in ("ANDROID_NDK_HOME", "ANDROID_NDK_ROOT", "NDK_ROOT"):
        val = os.environ.get(var)
        if val:
            return Path(val), False

    if "ndk.dir" in props:
        return Path(props["ndk.dir"]), False

    sdk_raw = props.get("sdk.dir") or os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if sdk_raw:
        ndk_parent = Path(sdk_raw) / "ndk"
        if ndk_parent.is_dir():
            versions = sorted(p for p in ndk_parent.iterdir() if p.is_dir())
            if versions:
                return versions[-1], False

    if required:
        fail("Android NDK not found; set ONDK_HOME, ANDROID_NDK_HOME, or ndk.dir in app/local.properties")
    return None, False


def ndk_tool(ndk: Path, name: str, *, cmd_on_windows: bool = False) -> Path:
    bin_dir = ndk / "toolchains" / "llvm" / "prebuilt" / host_prebuilt_tag() / "bin"
    if IS_WINDOWS:
        suffix = ".cmd" if cmd_on_windows else ".exe"
        candidate = bin_dir / f"{name}{suffix}"
        if candidate.is_file():
            return candidate
    return bin_dir / name


PAYLOAD_CFLAGS = [
    "-O2",
    "-ffreestanding",
    "-fno-builtin",
    "-fno-stack-protector",
    "-fno-unwind-tables",
    "-fno-asynchronous-unwind-tables",
    "-fno-ident",
    "-nostdlib",
    "-static",
]


def dirtywrap_apk_asset_path(name: str) -> Path:
    return DIRTYWRAP_APK_ASSET_DIR / name


def unlink_dirtywrap_apk_asset(name: str) -> None:
    dirtywrap_apk_asset_path(name).unlink(missing_ok=True)


def stage_dirtywrap_apk_asset(artifact: Path, name: str) -> Path:
    DIRTYWRAP_APK_ASSET_DIR.mkdir(parents=True, exist_ok=True)
    staged = dirtywrap_apk_asset_path(name)
    shutil.copy2(artifact, staged)
    print(
        f"+ [dirtywrap-assets] staged {staged.relative_to(ROOT).as_posix()} "
        f"({staged.stat().st_size} bytes)",
        flush=True,
    )
    return staged


def validate_aarch64_executable(path: Path) -> None:
    def invalid(reason: str) -> None:
        path.unlink(missing_ok=True)
        fail(f"invalid dirtywrap payload {path}: {reason}")

    try:
        size = path.stat().st_size
    except OSError as exc:
        fail(f"missing dirtywrap payload {path}: {exc}")
    if size <= 0 or size > PAYLOAD_SIZE_LIMIT:
        invalid(f"size {size} outside (0, {PAYLOAD_SIZE_LIMIT}]")
    data = path.read_bytes()
    if len(data) < 64 or data[:4] != b"\x7fELF":
        invalid("missing ELF header")
    if data[4] != 2 or data[5] != 1 or data[6] != 1:
        invalid("not ELF64 little-endian ELF version 1")
    e_type, e_machine = struct.unpack_from("<HH", data, 16)
    if e_type != 2:
        invalid(f"e_type {e_type} is not ET_EXEC")
    if e_machine != 183:
        invalid(f"e_machine {e_machine} is not EM_AARCH64")
    phoff = struct.unpack_from("<Q", data, 32)[0]
    phentsize, phnum = struct.unpack_from("<HH", data, 54)
    if phnum == 0 or phentsize < 56:
        invalid("missing ELF64 program header table")
    if phoff > len(data) or phnum * phentsize > len(data) - phoff:
        invalid("truncated ELF64 program header table")
    has_load = False
    for index in range(phnum):
        p_type = struct.unpack_from("<I", data, phoff + index * phentsize)[0]
        if p_type == 2:
            invalid("contains PT_DYNAMIC")
        if p_type == 3:
            invalid("contains PT_INTERP")
        if p_type == 1:
            has_load = True
    if not has_load:
        invalid("missing PT_LOAD")


def build_dirtywrap_payloads(ndk: Path, api: str) -> Path:
    source_dir = PAYLOAD_SOURCE_DIR
    sources = [
        source_dir / "crash_dump_helper.c",
        source_dir / "crash_dump_helper_aarch64.S",
    ]
    for source in sources:
        if not source.is_file():
            fail(f"missing dirtywrap payload source: {source}")
    clang = ndk_tool(ndk, f"aarch64-linux-android{api}-clang", cmd_on_windows=True)
    PAYLOAD_BUILD_DIR.mkdir(parents=True, exist_ok=True)
    output = PAYLOAD_BUILD_DIR / PAYLOAD_OUTPUT_NAME
    if output.exists():
        output.unlink()
    unlink_dirtywrap_apk_asset(DIRTYWRAP_HELPER_ASSET_NAME)
    run(
        [
            str(clang),
            *PAYLOAD_CFLAGS,
            *(str(source) for source in sources),
            "-Wl,--build-id=none",
            "-Wl,-z,max-page-size=4096",
            "-Wl,-e,_start",
            "-o",
            str(output),
        ],
        cwd=ROOT,
    )
    validate_aarch64_executable(output)
    print(
        f"+ [dirtywrap-payload] validated {output.relative_to(ROOT).as_posix()} "
        f"({output.stat().st_size} bytes)",
        flush=True,
    )
    stage_dirtywrap_apk_asset(output, DIRTYWRAP_HELPER_ASSET_NAME)
    return output


def validate_variant_token(variant: str) -> str:
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", variant)
        or variant.endswith(".")
    ):
        fail(f"invalid module variant {variant!r}: expected safe filename token")
    return variant


def validate_dirtywrap_module(path: Path) -> bytes:
    def invalid(reason: str) -> None:
        path.unlink(missing_ok=True)
        fail(f"invalid dirtywrap module {path}: {reason}")

    try:
        size = path.stat().st_size
    except OSError as exc:
        fail(f"missing dirtywrap module {path}: {exc}")
    if size <= 0 or size > DIRTYWRAP_MODULE_SIZE_LIMIT:
        invalid(f"size {size} outside (0, {DIRTYWRAP_MODULE_SIZE_LIMIT}]")
    data = path.read_bytes()
    if len(data) < 64 or data[:4] != b"\x7fELF":
        invalid("missing ELF header")
    if data[4] != 2 or data[5] != 1 or data[6] != 1:
        invalid("not ELF64 little-endian ELF version 1")
    e_type, e_machine = struct.unpack_from("<HH", data, 16)
    if e_type != 1:
        invalid(f"e_type {e_type} is not ET_REL")
    if e_machine != 183:
        invalid(f"e_machine {e_machine} is not EM_AARCH64")
    for token in DIRTYWRAP_PATH_PLACEHOLDERS:
        count = data.count(token)
        if count == 0:
            invalid(f"missing path placeholder {token.decode('ascii')}")
        if count > 1:
            invalid(
                f"duplicate path placeholder {token.decode('ascii')} "
                f"({count} occurrences)"
            )
    return data


DDK_KERNEL_SRC_LABEL = "io.ddk.kernel.src"
DDK_KDIR_PREFIX = "/opt/ddk/kdir/"


@dataclass(frozen=True)
class LocalDdkImage:
    image_id: str
    repo_tags: tuple[str, ...]
    kernel_src: str | None
    kdir: str | None

    @property
    def display_name(self) -> str:
        if self.repo_tags:
            return self.repo_tags[0]
        return self.image_id


@dataclass(frozen=True)
class ResolvedKernelTarget:
    module_id: str
    backend: KernelModuleBackend
    kmi: str
    image: LocalDdkImage
    kdir: str


def docker_capture(cmd: list[str], context: str) -> str:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        fail("docker executable not found; install Docker to build kernel modules")
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        message = context
        if detail:
            message += f": {detail}"
        fail(message)
    return proc.stdout


def list_local_docker_images() -> list[LocalDdkImage]:
    output = docker_capture(
        [
            "docker",
            "image",
            "ls",
            "--filter",
            "dangling=false",
            "--no-trunc",
            "--format",
            "{{.ID}}",
        ],
        "failed to enumerate local Docker images",
    )
    image_ids: list[str] = []
    seen: set[str] = set()
    for raw in output.splitlines():
        image_id = raw.strip()
        if image_id and image_id not in seen:
            seen.add(image_id)
            image_ids.append(image_id)
    if not image_ids:
        return []
    output = docker_capture(
        ["docker", "image", "inspect", *image_ids],
        "failed to inspect local Docker images",
    )
    try:
        entries = json.loads(output)
    except json.JSONDecodeError as exc:
        fail(f"invalid docker image inspect JSON: {exc}")
        raise AssertionError("unreachable")
    if not isinstance(entries, list):
        fail("docker image inspect returned unexpected metadata")
    images: list[LocalDdkImage] = []
    for entry in entries:
        if not isinstance(entry, dict):
            fail("docker image inspect returned invalid image metadata")
        image_id = entry.get("Id")
        if not isinstance(image_id, str) or not image_id:
            fail("docker image inspect returned metadata without an image ID")
        config = entry.get("Config")
        labels = config.get("Labels") if isinstance(config, dict) else None
        source = labels.get(DDK_KERNEL_SRC_LABEL) if isinstance(labels, dict) else None
        env_entries = config.get("Env") if isinstance(config, dict) else None
        kdir: str | None = None
        if isinstance(env_entries, list):
            for item in env_entries:
                if isinstance(item, str) and item.startswith("KDIR="):
                    kdir = item[len("KDIR="):]
        raw_tags = entry.get("RepoTags")
        repo_tags = (
            tuple(tag for tag in raw_tags if isinstance(tag, str))
            if isinstance(raw_tags, list)
            else ()
        )
        images.append(
            LocalDdkImage(
                image_id=image_id,
                repo_tags=repo_tags,
                kernel_src=source if isinstance(source, str) else None,
                kdir=kdir,
            )
        )
    return images


def validate_ddk_image(image: LocalDdkImage, variant: str) -> str:
    if image.kernel_src != variant:
        fail(
            f"DirtyWrap DDK image {image.display_name!r} label "
            f"{DDK_KERNEL_SRC_LABEL}={image.kernel_src!r} does not match "
            f"requested KMI {variant!r}; refusing cross-KMI build"
        )
    kdir = image.kdir or ""
    normalized = posixpath.normpath(kdir) if kdir else ""
    if (
        not kdir
        or not kdir.startswith(DDK_KDIR_PREFIX)
        or normalized != kdir.rstrip("/")
        or not normalized.startswith(DDK_KDIR_PREFIX)
        or normalized == DDK_KDIR_PREFIX.rstrip("/")
    ):
        fail(
            f"DirtyWrap DDK image {image.display_name!r} Config.Env KDIR={kdir!r} "
            f"must be a nonempty path under {DDK_KDIR_PREFIX}"
        )
    return normalized


def select_kernel_targets(module_id: str | None, kmi: str | None) -> list[tuple[str, str]]:
    if module_id is not None and module_id not in KERNEL_MODULE_BACKENDS:
        fail(
            f"unknown kernel module backend {module_id!r}; supported: "
            f"{', '.join(KERNEL_MODULE_BACKENDS)}"
        )
    module_ids = [module_id] if module_id is not None else list(KERNEL_MODULE_BACKENDS)
    if kmi is None:
        return [
            (mid, token)
            for mid in module_ids
            for token in KERNEL_MODULE_BACKENDS[mid].kmis
        ]
    if module_id is not None:
        supported = KERNEL_MODULE_BACKENDS[module_id].kmis
        if kmi not in supported:
            fail(
                f"KMI {kmi!r} is not supported by kernel module backend {module_id!r}; "
                f"supported: {', '.join(supported)}"
            )
        return [(module_id, kmi)]
    targets = [
        (mid, kmi)
        for mid in module_ids
        if kmi in KERNEL_MODULE_BACKENDS[mid].kmis
    ]
    if not targets:
        supported: list[str] = []
        for backend in KERNEL_MODULE_BACKENDS.values():
            for token in backend.kmis:
                if token not in supported:
                    supported.append(token)
        fail(f"unknown KMI {kmi!r}; supported: {', '.join(supported)}")
    return targets


def preflight_kernel_targets(
    targets: list[tuple[str, str]],
) -> list[ResolvedKernelTarget]:
    for module_id in dict.fromkeys(mid for mid, _ in targets):
        backend = KERNEL_MODULE_BACKENDS[module_id]
        for name in backend.sources:
            if not (backend.source_dir / name).is_file():
                fail(f"missing dirtywrap module source: {backend.source_dir / name}")
    for _, kmi in targets:
        validate_variant_token(kmi)

    image_cache: dict[str, list[LocalDdkImage]] = {}
    for image in list_local_docker_images():
        if image.kernel_src is not None:
            image_cache.setdefault(image.kernel_src, []).append(image)

    issues: list[str] = []
    matched: list[tuple[str, str, LocalDdkImage]] = []
    for module_id, kmi in targets:
        matches = image_cache.get(kmi, [])
        if not matches:
            issues.append(
                f"{module_id} {kmi}: no local DDK image has label "
                f"{DDK_KERNEL_SRC_LABEL}={kmi!r} (pull the matching DDK image "
                "manually; automatic pull is disabled)"
            )
        elif len(matches) > 1:
            names = ", ".join(sorted(image.display_name for image in matches))
            issues.append(
                f"{module_id} {kmi}: multiple local DDK images match label "
                f"{DDK_KERNEL_SRC_LABEL}={kmi!r}: {names}"
            )
        else:
            matched.append((module_id, kmi, matches[0]))
    if issues:
        lines = [f"kernel module preflight failed for {len(issues)} selected target(s):"]
        lines.extend(f"  - {issue}" for issue in issues)
        fail("\n".join(lines))

    resolved: list[ResolvedKernelTarget] = []
    for module_id, kmi, image in matched:
        resolved.append(
            ResolvedKernelTarget(
                module_id=module_id,
                backend=KERNEL_MODULE_BACKENDS[module_id],
                kmi=kmi,
                image=image,
                kdir=validate_ddk_image(image, kmi),
            )
        )
    return resolved


def build_dirtywrap_module(
    backend: KernelModuleBackend,
    kmi: str,
    image: LocalDdkImage,
    kdir: str,
    jobs: int | None,
) -> Path:
    validate_variant_token(kmi)
    source_dir = backend.source_dir
    for name in backend.sources:
        if not (source_dir / name).is_file():
            fail(f"missing dirtywrap module source: {source_dir / name}")

    work_dir = DIRTYWRAP_MODULE_WORK_DIR / kmi
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    for name in backend.sources:
        shutil.copy2(source_dir / name, work_dir / name)

    modules_dir = DIRTYWRAP_MODULE_OUTPUT_DIR
    output = modules_dir / f"{kmi}.ko"
    output.unlink(missing_ok=True)
    asset_name = f"dirtywrap-{kmi}.ko"
    unlink_dirtywrap_apk_asset(asset_name)

    work_rel = work_dir.relative_to(DIRTYWRAP_BUILD_DIR).as_posix()
    cmd = [
        "docker",
        "run",
        "--rm",
        "--network=none",
        "-v",
        f"{DIRTYWRAP_BUILD_DIR.resolve()}:/work",
        image.image_id,
        "make",
        "-C",
        kdir,
        f"M=/work/{work_rel}",
        "ARCH=arm64",
        "LLVM=1",
    ]
    if jobs is not None:
        cmd.append(f"-j{jobs}")
    cmd.append("modules")
    run(cmd, cwd=ROOT)

    built = work_dir / f"{backend.output_name}.ko"
    if not built.is_file():
        candidates = sorted(work_dir.glob("*.ko"))
        if len(candidates) != 1:
            fail(f"kernel module output not found in {work_dir}")
        built = candidates[0]
    validate_dirtywrap_module(built)
    modules_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(built, output)
    print(
        f"+ [kernel] validated {output.relative_to(ROOT).as_posix()} "
        f"({output.stat().st_size} bytes, {kmi})",
        flush=True,
    )
    stage_dirtywrap_apk_asset(output, asset_name)
    return output


def cmd_kernel(args: argparse.Namespace) -> None:
    if args.jobs is not None and args.jobs <= 0:
        fail("--jobs must be a positive integer")
    targets = select_kernel_targets(args.module, args.kmi)
    resolved = preflight_kernel_targets(targets)
    for target in resolved:
        build_dirtywrap_module(
            target.backend,
            target.kmi,
            target.image,
            target.kdir,
            args.jobs,
        )


def resolve_cargo() -> str:
    found = shutil.which("cargo")
    if found:
        return found
    home_cargo = Path.home() / ".cargo" / "bin" / ("cargo.exe" if IS_WINDOWS else "cargo")
    if home_cargo.is_file():
        return str(home_cargo)
    return "cargo"


def gradlew_cmd() -> list[str]:
    wrapper = APP_DIR / ("gradlew.bat" if IS_WINDOWS else "gradlew")
    if not wrapper.is_file():
        fail(f"Gradle wrapper not found at {wrapper}")
    return [str(wrapper)]


def parse_makefile_srcs(variable: str, suffix: str) -> list[str]:
    text = (USERSPACE_DIR / "Makefile").read_text(encoding="utf-8")
    match = re.search(
        rf"^{re.escape(variable)}\s*:=\s*(.*?)(?:\n\s*\n|\Z)",
        text,
        re.MULTILINE | re.DOTALL,
    )
    if not match:
        fail(f"Failed to parse {variable} from userspace/Makefile")
    raw = match.group(1).replace("\\\n", " ")
    return [tok.strip() for tok in raw.split() if tok.strip().endswith(suffix)]


def parse_makefile_cxx_srcs() -> list[str]:
    return parse_makefile_srcs("CXX_SRCS", ".cpp")


def parse_makefile_asm_srcs() -> list[str]:
    return parse_makefile_srcs("ASM_SRCS", ".S")


NATIVE_CXXFLAGS = [
    "-O2",
    "-flto",
    "-Wall",
    "-Wextra",
    "-Wconversion",
    "-Wsign-conversion",
    "-Wno-unused-parameter",
    "-Wno-sign-compare",
    "-Wno-unused-function",
    "-Icore",
    '-DTARGET_CONFIG_H="kernel/target.h"',
    "-std=c++23",
    "-fno-rtti",
]
NATIVE_LDFLAGS = ["-fPIE", "-pie", "-pthread", "-flto", "-static-libstdc++"]


def newest_header_mtime() -> float:
    core = USERSPACE_DIR / "core"
    mtimes = [
        p.stat().st_mtime
        for p in core.rglob("*")
        if p.is_file() and p.suffix in (".h", ".hpp") and "tests" not in p.parts
    ]
    return max(mtimes, default=0.0)


def run_checked(cmd: list[str], *, cwd: Path = ROOT, env: dict[str, str] | None = None) -> tuple[int, str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    proc = subprocess.run(
        cmd,
        cwd=str(cwd),
        env=merged_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    return proc.returncode, proc.stdout


def cmd_userspace(args: argparse.Namespace) -> None:
    props = read_local_properties()
    ndk, _ = resolve_ndk(props, required=True)
    assert ndk is not None
    api = str(args.api)
    build_dirtywrap_payloads(ndk, api)
    cxx = str(ndk_tool(ndk, "clang++"))
    cc = str(ndk_tool(ndk, f"aarch64-linux-android{api}-clang", cmd_on_windows=True))
    target_flag = f"--target=aarch64-linux-android{api}"
    sources = parse_makefile_cxx_srcs()
    asm_sources = parse_makefile_asm_srcs()
    hdr_mtime = newest_header_mtime()
    makefile_mtime = (USERSPACE_DIR / "Makefile").stat().st_mtime

    native_out = BUILD_DIR / "native"
    objs: list[Path] = []
    compile_jobs: list[tuple[str, Path, list[str]]] = []

    for rel in sources:
        src_path = USERSPACE_DIR / rel
        obj_path = native_out / Path(rel).with_suffix(".o")
        objs.append(obj_path)
        need_build = (
            not obj_path.is_file()
            or obj_path.stat().st_mtime < max(src_path.stat().st_mtime, hdr_mtime, makefile_mtime)
        )
        if need_build:
            obj_path.parent.mkdir(parents=True, exist_ok=True)
            compile_jobs.append(
                (rel, obj_path, [cxx, target_flag, *NATIVE_CXXFLAGS, "-c", rel, "-o", str(obj_path)])
            )

    for rel in asm_sources:
        src_path = USERSPACE_DIR / rel
        obj_path = native_out / Path(rel).with_suffix(".o")
        objs.append(obj_path)
        need_build = (
            not obj_path.is_file()
            or obj_path.stat().st_mtime < max(src_path.stat().st_mtime, makefile_mtime)
        )
        if need_build:
            obj_path.parent.mkdir(parents=True, exist_ok=True)
            compile_jobs.append((rel, obj_path, [cc, "-c", rel, "-o", str(obj_path)]))

    total_sources = len(sources) + len(asm_sources)
    if compile_jobs:
        print(f"+ [userspace] compiling {len(compile_jobs)}/{total_sources} native units (API {api})...", flush=True)

        def _compile(job: tuple[str, Path, list[str]]) -> tuple[str, int, str]:
            rel, _, cmd = job
            rc, out = run_checked(cmd, cwd=USERSPACE_DIR)
            return rel, rc, out

        failed = False
        with concurrent.futures.ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as pool:
            for rel, rc, out in pool.map(_compile, compile_jobs):
                if out.strip():
                    print(out, end="" if out.endswith("\n") else "\n", flush=True)
                if rc != 0:
                    print(f"error: failed to compile {rel} (rc={rc})", file=sys.stderr)
                    failed = True
        if failed:
            sys.exit(1)

    built = native_out / "lsprivilege"
    newest_obj = max((o.stat().st_mtime for o in objs), default=0.0)
    if not built.is_file() or built.stat().st_mtime < max(newest_obj, makefile_mtime):
        built.parent.mkdir(parents=True, exist_ok=True)
        run(
            [cxx, target_flag, *(str(o) for o in objs), *NATIVE_LDFLAGS, "-o", str(built)],
            cwd=USERSPACE_DIR,
        )

    if not args.no_stage:
        JNILIBS_ARM64.mkdir(parents=True, exist_ok=True)
        staged = JNILIBS_ARM64 / "liblsprivilege.so"
        shutil.copy2(built, staged)
        strip = ndk_tool(ndk, "llvm-strip")
        run([str(strip), "--strip-all", str(staged)])


def cmd_extract(args: argparse.Namespace) -> None:
    cargo = resolve_cargo()
    features: list[str] = ["--features", ",".join(args.features)] if args.features else []

    if not args.android:
        run([cargo, "build", "--release", *features], cwd=EXTRACT_DIR)
        return

    props = read_local_properties()
    ndk, is_ondk = resolve_ndk(props, required=True)
    assert ndk is not None
    api = str(args.api)
    clang = ndk_tool(ndk, f"aarch64-linux-android{api}-clang", cmd_on_windows=True)
    ar = ndk_tool(ndk, "llvm-ar")

    cmd = [cargo]
    if is_ondk:
        cmd.append("+ondk")
    cmd += ["build", "--release", "--target", "aarch64-linux-android", *features]
    if is_ondk:
        cmd += ["-Z", "build-std=std,panic_abort", "-Z", "build-std-features=optimize_for_size"]

    env = {
        "CC_aarch64_linux_android": str(clang),
        "AR_aarch64_linux_android": str(ar),
        "CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER": str(clang),
        "RUSTFLAGS": "-C force-unwind-tables=no -C link-arg=-Wl,--icf=all",
    }
    if is_ondk:
        env["RUSTC_BOOTSTRAP"] = "1"

    run(cmd, cwd=EXTRACT_DIR, env=env)

    built = BUILD_DIR / "extract" / "aarch64-linux-android" / "release" / "lsprivilege-extract"
    if not args.no_stage:
        JNILIBS_ARM64.mkdir(parents=True, exist_ok=True)
        shutil.copy2(built, JNILIBS_ARM64 / "libextract.so")


def cmd_apk(args: argparse.Namespace) -> None:
    if not args.skip_native:
        cmd_userspace(argparse.Namespace(api=args.api, no_stage=False))
        cmd_extract(argparse.Namespace(api=args.api, android=True, features=[], no_stage=False))

    task = "assembleRelease" if args.release else "assembleDebug"
    gradle_args = list(args.gradle_arg or [])
    if args.no_daemon:
        gradle_args.append("--no-daemon")
    run([*gradlew_cmd(), task, *gradle_args], cwd=APP_DIR)


def cmd_profiles(args: argparse.Namespace) -> None:
    extra = ["--no-daemon"] if args.no_daemon else []
    run([*gradlew_cmd(), ":profile-core:exportKernelProfiles", *extra], cwd=APP_DIR)


def cmd_test(args: argparse.Namespace) -> None:
    any_selected = args.native or args.dataflow or args.kotlin or args.rust
    run_native = args.native or not any_selected
    run_dataflow = args.dataflow or not any_selected
    run_kotlin = args.kotlin or not any_selected
    run_rust = args.rust or not any_selected

    if run_native:
        run(["make", "-C", str(USERSPACE_DIR), "native-host-tests"])
    if run_dataflow:
        run(["make", "-C", str(USERSPACE_DIR), "host-attack-dataflow-test"])
    if run_kotlin:
        extra = ["--no-daemon"] if args.no_daemon else []
        run([*gradlew_cmd(), ":profile-core:test", "testDebugUnitTest", *extra], cwd=APP_DIR)
    if run_rust:
        features = ["--features", ",".join(args.features)] if args.features else []
        run([resolve_cargo(), "test", "--release", *features], cwd=EXTRACT_DIR)


def resolve_clang_tidy(primary_ndk: Path, props: dict[str, str]) -> tuple[Path, Path]:
    ndk_candidates: list[Path] = [primary_ndk]
    for var in ("ANDROID_NDK_HOME", "ANDROID_NDK_ROOT", "ANDROID_NDK_LATEST_HOME", "NDK_ROOT"):
        val = os.environ.get(var)
        if val:
            ndk_candidates.append(Path(val))
    sdk_raw = props.get("sdk.dir") or os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if sdk_raw:
        ndk_parent = Path(sdk_raw) / "ndk"
        if ndk_parent.is_dir():
            for ver in sorted((p for p in ndk_parent.iterdir() if p.is_dir()), reverse=True):
                ndk_candidates.append(ver)
    prebuilt = host_prebuilt_tag()
    for cand_ndk in ndk_candidates:
        tidy = ndk_tool(cand_ndk, "clang-tidy")
        if tidy.is_file():
            sysroot = cand_ndk / "toolchains" / "llvm" / "prebuilt" / prebuilt / "sysroot"
            return tidy, sysroot
    on_path = shutil.which("clang-tidy")
    if on_path:
        sysroot = primary_ndk / "toolchains" / "llvm" / "prebuilt" / prebuilt / "sysroot"
        return Path(on_path), sysroot
    fail("clang-tidy not found in NDK or PATH")
    raise AssertionError("unreachable")


def cmd_lint(args: argparse.Namespace) -> None:
    props = read_local_properties()
    ndk, _ = resolve_ndk(props, required=True)
    assert ndk is not None
    api = str(args.api)
    tidy_path, sysroot = resolve_clang_tidy(ndk, props)
    tidy = str(tidy_path)
    sources = parse_makefile_cxx_srcs()
    print(f"+ [userspace] running clang-tidy on {len(sources)} C++ units (API {api})...", flush=True)

    def _tidy(rel: str) -> tuple[str, int, str]:
        cmd = [
            tidy,
            rel,
            "--warnings-as-errors=*",
            "--",
            "-std=c++23",
            "-fno-rtti",
            "-Icore",
            f"--target=aarch64-linux-android{api}",
            f"--sysroot={sysroot.as_posix()}",
            '-DTARGET_CONFIG_H="kernel/target.h"',
        ]
        rc, out = run_checked(cmd, cwd=USERSPACE_DIR)
        return rel, rc, out

    failed = False
    with concurrent.futures.ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as pool:
        for rel, rc, out in pool.map(_tidy, sources):
            if rc != 0:
                if out.strip():
                    print(out, end="" if out.endswith("\n") else "\n", flush=True)
                print(f"error: clang-tidy failed on {rel} (rc={rc})", file=sys.stderr)
                failed = True
    if failed:
        sys.exit(1)
    print(f"clang-tidy: 0 findings ({len(sources)} files)")

    if args.rust:
        run([resolve_cargo(), "clippy", "--all-targets", "--", "-D", "warnings"], cwd=EXTRACT_DIR)


def cmd_compile_db(args: argparse.Namespace) -> None:
    props = read_local_properties()
    ndk, _ = resolve_ndk(props, required=False)
    api = str(args.api)
    sources = parse_makefile_cxx_srcs()

    if ndk is not None:
        compiler = str(ndk_tool(ndk, "clang++"))
        sysroot = ndk / "toolchains" / "llvm" / "prebuilt" / host_prebuilt_tag() / "sysroot"
        target_flags = [f"--target=aarch64-linux-android{api}", f"--sysroot={sysroot.as_posix()}"]
    else:
        compiler = "clang++"
        target_flags = [f"--target=aarch64-linux-android{api}"]
        print("note: NDK not found; generated compile_commands.json without --sysroot", file=sys.stderr)

    entries = []
    for rel in sources:
        src_path = USERSPACE_DIR / rel
        obj_path = BUILD_DIR / "native" / Path(rel).with_suffix(".o")
        entries.append(
            {
                "directory": str(USERSPACE_DIR),
                "file": str(src_path),
                "output": str(obj_path),
                "arguments": [compiler, *target_flags, *NATIVE_CXXFLAGS, "-c", rel, "-o", str(obj_path)],
            }
        )

    out_path = Path(args.out) if args.out else BUILD_DIR / "compile_commands.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out_path} ({len(entries)} entries)")


def cmd_clean(_: argparse.Namespace) -> None:
    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)
        print(f"removed {BUILD_DIR}")
    else:
        print(f"{BUILD_DIR} does not exist")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="LSPrivilege root build orchestrator")
    parser.add_argument(
        "--api",
        type=int,
        default=int(os.environ.get("API", DEFAULT_API)),
        help=f"Android NDK API level (default: {DEFAULT_API})",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_userspace = sub.add_parser(
        "userspace", help="Build userspace binary and stage stripped liblsprivilege.so"
    )
    p_userspace.add_argument(
        "--no-stage", action="store_true", help="Do not copy/strip into build/jniLibs"
    )
    p_userspace.set_defaults(func=cmd_userspace)

    p_kernel = sub.add_parser(
        "kernel", help="Build and validate kernel modules using local DDK images"
    )
    p_kernel.add_argument(
        "--module",
        metavar="ID",
        help="Kernel module backend id (default: all registered backends)",
    )
    p_kernel.add_argument(
        "--kmi",
        metavar="KMI",
        help="KMI token to build (default: all supported KMIs)",
    )
    p_kernel.add_argument("--jobs", type=int, metavar="N", help="Parallel Kbuild jobs")
    p_kernel.set_defaults(func=cmd_kernel)

    p_extract = sub.add_parser("extract", help="Build Rust kernel offset extractor")
    p_extract.add_argument("--android", action="store_true", help="Cross-compile for aarch64-linux-android")
    p_extract.add_argument("--features", action="append", default=[], help="Cargo features to enable")
    p_extract.add_argument("--no-stage", action="store_true", help="Do not copy into build/jniLibs")
    p_extract.set_defaults(func=cmd_extract)

    p_apk = sub.add_parser("apk", help="Build native payloads and Android APK")
    p_apk.add_argument("--release", action="store_true", help="Build release APK (default: debug)")
    p_apk.add_argument("--skip-native", action="store_true", help="Skip native & Android extractor build")
    p_apk.add_argument("--no-daemon", action="store_true", help="Pass --no-daemon to Gradle")
    p_apk.add_argument("--gradle-arg", action="append", default=[], help="Extra argument forwarded to Gradle")
    p_apk.set_defaults(func=cmd_apk)

    p_profiles = sub.add_parser("profiles", help="Export bundled HOCON profiles to PRIV1 .bin")
    p_profiles.add_argument("--no-daemon", action="store_true", help="Pass --no-daemon to Gradle")
    p_profiles.set_defaults(func=cmd_profiles)

    p_test = sub.add_parser("test", help="Run test suites (default: all)")
    p_test.add_argument("--native", action="store_true", help="Run userspace C++ host unit tests")
    p_test.add_argument("--dataflow", action="store_true", help="Run userspace attack-dataflow host tests")
    p_test.add_argument("--kotlin", action="store_true", help="Run :profile-core and app JVM tests")
    p_test.add_argument("--rust", action="store_true", help="Run tools/extract_rs cargo tests")
    p_test.add_argument("--features", action="append", default=[], help="Cargo features for Rust tests")
    p_test.add_argument("--no-daemon", action="store_true", help="Pass --no-daemon to Gradle")
    p_test.set_defaults(func=cmd_test)

    p_lint = sub.add_parser("lint", help="Run clang-tidy (and optionally cargo clippy)")
    p_lint.add_argument("--rust", action="store_true", help="Also run cargo clippy")
    p_lint.set_defaults(func=cmd_lint)

    p_db = sub.add_parser("compile-db", help="Generate build/compile_commands.json from userspace/Makefile")
    p_db.add_argument("--out", help="Output path (default: build/compile_commands.json)")
    p_db.set_defaults(func=cmd_compile_db)

    p_clean = sub.add_parser("clean", help="Delete the root build/ directory")
    p_clean.set_defaults(func=cmd_clean)

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
