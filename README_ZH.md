# LSPrivilege

[English](README.md)

LSPrivilege 是一款面向 Android 的模块化内核临时提权工具，用于在支持的内核上获取临时 root 并加载 KernelSU、APatch 等 root 管理器。项目支持多个漏洞利用后端，当前已内置 CVE-2026-43499 以及洁净室实现的 CVE-2026-145930/DirtyWrap 后端。

## Issue 维护规则

- **不接受单纯的设备适配请求**，包括添加机型、内核或 profile、询问适配时间，以及要求支持已修复当前利用所依赖漏洞的内核。此类请求可按「不计划处理」关闭。
- 设备运行故障仅限于支持范围内的内核。请先解析设备的 OTA 完整包并测试生成的 profile；只有在解析未提示漏洞已修复，且使用该 profile 提权仍失败时，才另开 issue。请附上设备型号、系统/构建版本、完整 `uname -r` 输出、解析结果和相关失败日志。如果生成的 profile 可以正常使用，欢迎提交 pull request 添加该 profile。
- 提交前请搜索[已有 issue（含已关闭）](https://github.com/LSPosed/LSPrivilege/issues?q=is%3Aissue)。同一问题请在原帖补充。仅机型或版本相同不足以判重。
- 空帖或无关内容可按无效关闭。没有待处理事项的成功反馈可按已完成关闭。
- 标记为 `need more info` 的 issue，自明确要求补充信息起满 14 天仍无实质回复，可按「不计划处理」关闭。

## 后端

| 后端 | 匹配方式 | 说明 |
|---|---|---|
| CVE-2026-43499 | 精确匹配 `uname -r` 的 offset profile | PI-futex 竞态路线；已验证内核见[支持设备列表](docs/kernel_profiles/SUPPORTED_DEVICES_ZH.md)。 |
| CVE-2026-145930 / DirtyWrap | 单个实验性 `dirtywrap-default` V2 策略，按 KMI 的 `SUBLEVEL` 范围匹配 | 洁净室实现，自动按 KMI 选择 DDK 模块。范围匹配仅是探测候选，不代表设备受支持。 |

[支持设备列表](docs/kernel_profiles/SUPPORTED_DEVICES_ZH.md)仅涵盖 CVE-2026-43499；CVE-2026-43499 要求 `uname -r` 精确匹配。

DirtyWrap 为实验性后端，尚未经过冷设备验证。KMI/`SUBLEVEL` 范围匹配只将该策略列为探测候选：干净的前置拒绝或干净失败会继续尝试下一个候选，脏状态或未知失败会中止探测链。发生脏状态失败后，在设备重启前会阻止再次运行。

DirtyWrap 前提条件：aarch64；存在漏洞且未修复的 kTLS，`CONFIG_TLS` 可用（`tls` 为模块时已加载）；`CONFIG_KPROBES`；`CONFIG_SECURITY_SELINUX_DEVELOP`；可加载的临时模块（未强制模块签名，`CONFIG_RANDSTRUCT_NONE`）；满足所需的 `crash_dump` 与 `init -> vendor_modprobe` SELinux 策略；系统日志缓冲区已启用。

## 使用

1. 从 [KernelSU](https://github.com/tiann/KernelSU)、[SukiSU Ultra](https://github.com/SukiSU-Ultra/SukiSU-Ultra)、[BakaSU/ReSukiSU](https://github.com/Baka-SU/BakaSU)、[KowSU](https://github.com/KOWX712/KernelSU) 或 [APatch](https://github.com/bmax121/APatch) 下载并安装管理器 APK。
2. 安装 LSPrivilege APK 并打开。
3. 确认内核满足[后端要求](#后端)后，点击 **执行**。

如果启用了 Shizuku，请先通过 ADB 启动，再运行 LSPrivilege。点击 LSPrivilege 的状态卡授权。

任何自带 `libksud.so` 或 `libapd.so` 的 root 管理器都可提供 `ksud`/`apd` 用于加载模块。内置列表（KernelSU、SukiSU Ultra、ReSukiSU、BakaSU、KowSU、APatch）会自动检测；其他管理器可在 **设置 → 根管理器** 中手动选择。缺少 `ksud`/`apd` 时，提权仍可能成功，但无论使用哪个后端都不会加载 root 管理器模块。

## 添加内核 profile

无需重新打包 App 即可导入 profile：

- **解析完整包链接**：输入完整 OTA ZIP 的链接。
- **解析本地镜像**：选择 `boot.img`，可附加 `xbl_config.img`。
- **导入 offsets.conf（v2）**：选择 HOCON profile。旧 JSON 报告通过 **导入 offsets.json（v1）** 在 App 内转换。

提取结果是尚未验证的候选 profile。App 会在执行前检查缺失或无效字段，生成成功不代表设备已获支持。验证和内置登记流程见[适配指南](docs/kernel_profiles/README_ZH.md)。

联发科的镜像地址提取和已 root 设备补充取值流程见[联发科指南](docs/kernel_profiles/MEDIATEK_ZH.md)。

## 命令行工具

<details>
<summary>导出 profile 并运行原生程序</summary>

需要 Android NDK、`make`、Gradle 和 ADB。通过 adb shell 运行时会跳过 App 的 seccomp 绕过阶段。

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
<summary>编译 DirtyWrap 内核模块</summary>

需要 Docker 及本地 DDK 镜像。`python3 build.py kernel` 默认编译全部后端和 KMI；`--module cve_2026_145930` 选择一个后端（其全部 KMI），`--kmi android16-6.12` 选择一个 KMI，两者同时使用则选中单个目标。

```sh
python3 build.py kernel --module cve_2026_145930 --kmi android16-6.12
```

本地 DDK 镜像按 `io.ddk.kernel.src` 标签自动匹配，每个 KMI 必须恰好匹配一个镜像；命令不会自动拉取镜像。产物保留在 `build/dirtywrap/`。`python3 build.py apk` 仅打包该目录中已编译好的模块，不会触发内核模块编译。

</details>

<details>
<summary>编译并运行偏移提取器</summary>

需要 Rust。提取器支持 boot 镜像、完整 OTA ZIP 或 HTTP(S) 链接。

```sh
python3 build.py extract
build/extract/release/lsprivilege-extract boot.img --xbl-config xbl_config.img --format conf --out profile.conf
build/extract/release/lsprivilege-extract OTA.zip --format conf --out profile.conf
```

在 App 中导入 `profile.conf`。没有 `xbl_config.img` 时省略 `--xbl-config`。若 `remove_waiter()` 已修复，提取器会以退出码 `6` 拒绝该内核。

</details>

## 参考

- [Profile 结构](docs/kernel_profiles/PROFILE_SCHEMA_ZH.md)与[执行默认值](docs/kernel_profiles/defaults_ZH.md)
- [原生核心（English）](userspace/core/README.md)与[新增组件（English）](docs/development/adding-a-component.md)

## 来源与许可证

- [`kernel/`](kernel/README.md) 目录下的文件采用 [GPL-2.0-only](kernel/LICENSE) 许可证。
- 仓库其余部分采用 [GPL-3.0-or-later](LICENSE) 许可证。

基于以下项目：

- [NebuSec/CyberMeowfia](https://github.com/NebuSec/CyberMeowfia)
- [JoinChang/ghostlock-oneplus](https://github.com/JoinChang/ghostlock-oneplus)
- [x-spy/CVE-2026-43499-popsicle](https://github.com/x-spy/CVE-2026-43499-popsicle)

DirtyWrap 后端致谢：

- DirtyWrap 研究：[agus.red/DirtyWrap](https://agus.red/DirtyWrap)（Juan Agustin Niccolini / @agusnicco）。
- 本仓库的 DirtyWrap 后端为独立洁净室实现；来源说明见 [NOTICE](NOTICE)。仓库未内置任何上游 DirtyWrap 源码或预编译产物。
