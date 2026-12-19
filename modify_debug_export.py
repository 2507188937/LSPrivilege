from pathlib import Path
import shutil
import re
import sys
import time

ROOT = Path.cwd()
K = Path("app/src/main/kotlin/org/lsposed/lsprivilege")
R = Path("app/src/main/res")

repo = K / "data/AndroidLSPrivilegeRepository.kt"
model = K / "domain/model/LSPrivilegeModels.kt"
interface = K / "domain/repository/LSPrivilegeRepository.kt"
ui = K / "ui/LSPrivilegeUI.kt"
advanced = K / "ui/AdvancedUI.kt"
vm = K / "ui/LSPrivilegeViewModel.kt"
activity = K / "ui/MainActivity.kt"
aidl = Path("app/src/main/aidl/org/lsposed/lsprivilege/shizuku/ILSPrivilegeUserService.aidl")
runner = K / "shizuku/ShizukuExploitRunner.kt"
service = K / "shizuku/LSPrivilegeUserService.kt"
debug_file = K / "data/DebugAttackLog.kt"

files = [
    repo, model, interface, ui, advanced, vm, activity,
    aidl, runner, service, debug_file,
]

for p in files:
    if not (ROOT / p).is_file():
        print(f"错误：找不到文件 {p}")
        sys.exit(1)

backup = ROOT.parent / f"LSPrivilege-debug-backup-{time.strftime('%Y%m%d-%H%M%S')}"
backup.mkdir(parents=True)

for p in files:
    dest = backup / p
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / p, dest)

for p in R.glob("values*/strings.xml"):
    text = p.read_text(encoding="utf-8")
    if "debug_export_" in text:
        dest = backup / p
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest)

def read(p):
    return (ROOT / p).read_text(encoding="utf-8")

def write(p, s):
    (ROOT / p).write_text(s, encoding="utf-8")

def sub(s, pattern, replacement, label, count=1, flags=0):
    result, n = re.subn(pattern, replacement, s, count=count, flags=flags)
    if n != count:
        raise RuntimeError(f"{label}：预期替换 {count} 处，实际 {n} 处")
    return result

try:
    # 1. Repository：移除 Debug 导出设置
    s = read(repo)
    for line in [
        '        const val DefaultDebugLocation = "Download/lsprivilege-debug-log"\n',
        '        const val PrefDebugExportEnabled = "debug_export_enabled"\n',
        '        const val PrefDebugExportLocation = "debug_export_location"\n',
    ]:
        if line not in s:
            raise RuntimeError(f"Repository 缺少预期内容：{line.strip()}")
        s = s.replace(line, "", 1)

    s = sub(
        s,
        r'    /\* debug-ui: preferences for the hidden debug screen\. \*/\n'
        r'    override suspend fun debugSettings\(\): DebugSettings = DebugSettings\(\n'
        r'.*?\n    \}\n\n'
        r'    override fun setDebugKernelLogEnabled',
        '''    /* Kernel log collection preference. */
    override suspend fun debugSettings(): DebugSettings = DebugSettings(
        kernelLogEnabled = preferences.getBoolean(PrefDebugKernelLogEnabled, true),
    )

    override fun setDebugKernelLogEnabled''',
        "Repository 设置",
        flags=re.S,
    )

    s = sub(
        s,
        r'    private fun normalizeDebugLocation\(value: String\?\): String \{.*?\n    \}\n\n',
        "",
        "删除日志保存路径处理",
        flags=re.S,
    )

    # 移除两处运行时配置侧写
    s = sub(
        s,
        r'                dumpRuntimeProfile\(archivedLog, writeSidecar, release, pair, runtimeBlob\)\n',
        "",
        "Shizuku 配置侧写调用",
    )
    s = sub(
        s,
        r'            dumpRuntimeProfile\(onLog, writeSidecar, release, pair, resolvedBlob\)\n',
        "",
        "Direct 配置侧写调用",
    )

    # 移除 writeSidecar 参数和传递
    s = re.sub(r'^\s*writeSidecar: \(String, ByteArray\) -> Boolean,\n', '', s, flags=re.M)
    s = re.sub(r'^\s*writeSidecar = writeSidecar,\n', '', s, flags=re.M)
    s = re.sub(r'^\s*writeSidecar = writeSidecar,\s*$', '', s, flags=re.M)
    s = s.replace('onLog = archivedLog,\n                debugDir = debugDir,',
                  'onLog = archivedLog,\n                debugDir = debugDir,')

    # 移除旧 Debug 归档包装器和 dumpRuntimeProfile 函数
    s = sub(
        s,
        r'    private suspend fun withDebugAttackLog\(.*?'
        r'    override fun requestShizukuPermission',
        '''    private suspend fun withKernelLog(
        onLog: (String) -> Unit,
        run: suspend ((String) -> Unit, String?) -> Int,
    ): Int {
        val settings = debugSettings()
        val kernelLogDir = if (settings.kernelLogEnabled) {
            File(filesDir, "kernel-logs/run-${System.currentTimeMillis()}").apply {
                mkdirs()
            }.absolutePath
        } else {
            null
        }
        return run(onLog, kernelLogDir)
    }

    override fun requestShizukuPermission''',
        "替换 Debug 归档包装器",
        flags=re.S,
    )

    # 改为独立内核日志包装器
    s = sub(
        s,
        r'    override suspend fun runExploit\(pair: CpuPair, onLog: \(String\) -> Unit\): Int =\n'
        r'        withDebugAttackLog\("direct", onLog\) \{.*?\n'
        r'        \}\n\n'
        r'    override suspend fun runExploitWithShizuku\(pair: CpuPair, onLog: \(String\) -> Unit\): Int =\n'
        r'        withDebugAttackLog\("shizuku", onLog\) \{.*?\n'
        r'        \}',
        '''    override suspend fun runExploit(pair: CpuPair, onLog: (String) -> Unit): Int =
        withKernelLog(onLog) { liveLog, kernelLogDir ->
            runOrchestratedExploit(pair, useShizuku = false, liveLog, kernelLogDir)
        }

    override suspend fun runExploitWithShizuku(pair: CpuPair, onLog: (String) -> Unit): Int =
        withKernelLog(onLog) { liveLog, kernelLogDir ->
            runOrchestratedExploit(pair, useShizuku = true, liveLog, kernelLogDir)
        }''',
        "Direct/Shizuku 入口",
        flags=re.S,
    )

    # 清除剩余的配置侧写函数
    s = re.sub(
        r'    /\*\*\n     \* Writes the effective runtime profile.*?'
        r'    private fun dumpRuntimeProfile\(.*?\n    \}\n\n',
        '',
        s,
        flags=re.S,
    )

    # 去除侧写参数残留
    if "writeSidecar" in s or "dumpRuntimeProfile" in s:
        raise RuntimeError("Repository 仍存在 writeSidecar/dumpRuntimeProfile 引用")

    # 所有执行链参数统一改名
    s = s.replace("debugDir", "kernelLogDir")
    s = s.replace("archivedLog", "liveLog")
    write(repo, s)

    # 2. DebugSettings 模型
    s = read(model)
    s = sub(
        s,
        r'/\*\* Debug-only export preferences shown by the hidden debug screen\. \*/\n'
        r'data class DebugSettings\(.*?\n\)',
        '''/** Kernel log collection preference. */
data class DebugSettings(
    val kernelLogEnabled: Boolean = true,
)''',
        "DebugSettings 模型",
        flags=re.S,
    )
    write(model, s)

    # 3. Repository 接口
    s = read(interface)
    s = sub(
        s,
        r'    fun setDebugExportEnabled\(enabled: Boolean\)\n\n'
        r'    fun setDebugExportLocation\(location: String\)\n\n',
        "",
        "Repository 导出接口",
    )
    write(interface, s)

    # 4. UI 状态
    s = read(ui)
    s = sub(
        s,
        r'    val debugExportEnabled: Boolean = true,\n'
        r'    val debugExportLocation: String = "",\n',
        "",
        "UI 导出状态",
    )
    s = sub(
        s,
        r'    fun onDebugExportChanged\(enabled: Boolean\)\n'
        r'    fun onDebugExportLocationPick\(\)\n',
        "",
        "UI 导出操作接口",
    )
    write(ui, s)

    # 5. 高级选项：内核日志开关独立显示
    s = read(advanced)
    s = sub(
        s,
        r'            item\(key = "export"\) \{.*?\n            \}\n            item\(key = "about"\)',
        '''            item(key = "kernel_log") {
                Card {
                    Column {
                        SwitchPreference(
                            checked = state.debugKernelLogEnabled,
                            onCheckedChange = actions::onDebugKernelLogChanged,
                            title = stringResource(R.string.debug_kernel_log),
                            summary = stringResource(R.string.debug_kernel_log_summary),
                        )
                        if (!BuildConfig.DEBUG) {
                            Text(
                                text = stringResource(R.string.debug_build_hint),
                                modifier = Modifier.padding(start = 16.dp, end = 16.dp, top = 8.dp, bottom = 12.dp),
                                style = MiuixTheme.textStyles.body2,
                                color = MiuixTheme.colorScheme.onSurfaceVariantSummary,
                            )
                        }
                    }
                }
            }
            item(key = "about")''',
        "高级选项 UI",
        flags=re.S,
    )
    write(advanced, s)

    # 6. ViewModel
    s = read(vm)
    s = sub(
        s,
        r'    data object PickDebugFolder : LSPrivilegeEffect\n',
        "",
        "移除文件夹选择事件",
    )
    s = sub(
        s,
        r'                it\.copy\(\n'
        r'                    debugExportEnabled = settings\.exportEnabled,\n'
        r'                    debugExportLocation = settings\.exportLocation,\n'
        r'                    debugKernelLogEnabled = settings\.kernelLogEnabled,\n'
        r'                \)',
        '''                it.copy(debugKernelLogEnabled = settings.kernelLogEnabled)''',
        "ViewModel 设置加载",
    )
    s = sub(
        s,
        r'    fun onDebugExportChanged\(enabled: Boolean\) \{.*?'
        r'    fun onDebugKernelLogChanged',
        '    fun onDebugKernelLogChanged',
        "ViewModel 导出操作",
        flags=re.S,
    )
    write(vm, s)

    # 7. MainActivity：移除文件夹选择器
    s = read(activity)
    s = sub(
        s,
        r'    private val folderPicker = registerForActivityResult\(.*?\n    \}\n\n',
        "",
        "MainActivity 文件夹选择器",
        flags=re.S,
    )
    s = sub(
        s,
        r'    /\*\* Maps a SAF tree URI.*?\n    \}\n\n',
        "",
        "MainActivity 路径转换函数",
        flags=re.S,
    )
    s = sub(
        s,
        r'            LSPrivilegeEffect\.PickDebugFolder -> folderPicker\.launch\(null\)\n\n',
        "",
        "MainActivity 文件夹选择事件",
    )
    s = s.replace("import android.provider.DocumentsContract\n", "")
    write(activity, s)

    # 8. AIDL 和 Shizuku 参数改名
    for p in [aidl, runner, service]:
        s = read(p).replace("debugDir", "kernelLogDir")
        write(p, s)

    # Repository 参数名也统一
    s = read(repo).replace("debugDir", "kernelLogDir")
    write(repo, s)

    # 9. 删除 DebugAttackLog 文件
    (ROOT / debug_file).unlink()

    # 10. 删除所有语言中的 Debug 文件导出字符串
    for p in R.glob("values*/strings.xml"):
        s = p.read_text(encoding="utf-8")
        s2 = re.sub(
            r'^\s*<string name="debug_export_[^"]+".*?</string>\s*\n',
            '',
            s,
            flags=re.M,
        )
        if s2 != s:
            p.write_text(s2, encoding="utf-8")

    print("修改完成。备份位置：")
    print(backup)

except Exception as e:
    print("\n修改中止：", e)
    print("原始文件备份位置：", backup)
    print("请把错误内容发给我，不要继续运行构建。")
    sys.exit(1)

print("\n所有预定修改已完成。")
