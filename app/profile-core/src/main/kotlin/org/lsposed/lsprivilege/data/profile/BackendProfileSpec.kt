package org.lsposed.lsprivilege.data.profile

import org.lsposed.lsprivilege.data.asValueMap
import org.lsposed.lsprivilege.data.component.BackendKind
import org.lsposed.lsprivilege.data.component.FrontendKind
import org.lsposed.lsprivilege.data.route.RouteKind

/** Named PRIV1 v2 wire section carrying key -> 64-bit value pairs. */
data class WireSection(
    val name: String,
    val entries: List<Pair<String, ULong>>,
)

/**
 * Capability flags exposed by each backend so the UI gates backend-specific
 * controls (CPU pair, safe mode, fallback route, offline image extraction)
 * without hardcoding backend enum checks in Compose screens.
 */
data class BackendCapabilities(
    val needsCpuPair: Boolean,
    val supportsFallbackRoute: Boolean,
    val supportsOfflineImageExtract: Boolean,
    val supportsLegacyV1Import: Boolean,
    val supportsAutoProbe: Boolean = true,
) {
    companion object {
        /** Empty capabilities when no backend is active or matched. */
        val None = BackendCapabilities(
            needsCpuPair = false,
            supportsFallbackRoute = false,
            supportsOfflineImageExtract = false,
            supportsLegacyV1Import = false,
            supportsAutoProbe = false,
        )
    }
}

enum class FieldValueKind { INT, BOOL, ENUM, TEXT }

/** Metadata for one editable field owned by a backend or route. */
data class FieldDescriptor(
    val path: String,
    val kind: FieldValueKind = FieldValueKind.INT,
    val required: Boolean = false,
    val enumOptions: List<String> = emptyList(),
)

/**
 * Modular contract per exploit backend. Consolidates capabilities, allowed
 * routes/frontends, validation, wire section encoding, and run-step metadata
 * in one place.
 */
interface BackendProfileSpec {
    val kind: BackendKind
    val defaultFrontend: FrontendKind
    val allowedFrontends: Set<FrontendKind>
    val allowedRoutes: List<RouteKind>
    val capabilities: BackendCapabilities
    val runSteps: List<String>
    val allowedTopLevelKeys: Set<String>
    val generalExecutionPaths: List<String>

    fun validate(
        profile: Map<String, Any?>,
        route: String?,
        fallbackTo: String?,
    ): List<ConfigError>

    /** Encodes backend-private config entries into named PRIV1 v2 wire sections. */
    fun extraWireSections(profile: Map<String, Any?>): List<WireSection> = emptyList()
}

object BackendRegistry {
    val CommonV2TopLevelKeys: Set<String> = setOf(
        "schema_version", "id", "title", "release", "kernel_major",
        "frontend", "backend", "pipeline", "match", "strategy",
        "recommend_shizuku", "route", "fallback", "config", "execution",
    )

    val CommonHandoffExecutionPaths: List<String> = listOf(
        "execution.handoff.pre_dispatch_settle_ms",
        "execution.handoff.module_poll_attempts",
        "execution.handoff.module_poll_interval_ms",
        "execution.handoff.enforce_poll_attempts",
        "execution.handoff.enforce_poll_interval_ms",
    )

    fun specFor(kind: BackendKind): BackendProfileSpec = when (kind) {
        BackendKind.Cve2026_43499 -> Cve2026_43499Spec
        BackendKind.Cve2026_64560 -> GenericPlaceholderBackendSpec(BackendKind.Cve2026_64560)
    }

    fun allSpecs(): List<BackendProfileSpec> = BackendKind.entries.map(::specFor)
}

/** Existing PI-futex backend (`cve_2026_43499`) spec. */
object Cve2026_43499Spec : BackendProfileSpec {
    override val kind: BackendKind = BackendKind.Cve2026_43499
    override val defaultFrontend: FrontendKind = FrontendKind.RootChild
    override val allowedFrontends: Set<FrontendKind> = setOf(FrontendKind.RootChild)
    override val allowedRoutes: List<RouteKind> = listOf(
        RouteKind.TCP_ZEROCOPY,
        RouteKind.SELECT_STACK,
        RouteKind.MULTICAST_WAITER,
    )
    override val capabilities: BackendCapabilities = BackendCapabilities(
        needsCpuPair = true,
        supportsFallbackRoute = true,
        supportsOfflineImageExtract = true,
        supportsLegacyV1Import = true,
        supportsAutoProbe = true,
    )
    override val runSteps: List<String> = listOf("w1a", "w1b", "w2a", "w2b", "w3a", "w3b", "w3c")

    override val allowedTopLevelKeys: Set<String> = BackendRegistry.CommonV2TopLevelKeys + setOf(
        "kernelsnitch", "task_struct", "cred", "offset",
        "kernel_phys_load", "kernel_phys_offset",
    )

    override val generalExecutionPaths: List<String> = listOf(
        "execution.selected_cpus.main",
        "execution.selected_cpus.consumer",
        "execution.heap.prepare_max_attempts",
        "execution.heap.prepare_timeout_ms",
        "execution.heap.kernelsnitch_timeout_ms",
        "execution.race.route_wait_ms",
        "execution.race.route_done_timeout_ms",
        "execution.race.setup_settle_us",
        "execution.race.state_poll_interval_us",
        "execution.stages.w1_attempts",
        "execution.stages.w1_settle_us",
        "execution.stages.w1_scratch_repair_attempts",
        "execution.stages.w2_attempts",
        "execution.stages.w2_settle_us",
        "execution.stages.w3_chain_rounds",
        "execution.stages.w3_attempts",
        "execution.stages.w3_settle_us",
    ) + BackendRegistry.CommonHandoffExecutionPaths

    override fun validate(
        profile: Map<String, Any?>,
        route: String?,
        fallbackTo: String?,
    ): List<ConfigError> = ProfileResolver.validateCve202643499(profile, route, fallbackTo)
}

/**
 * Lightweight spec for non-43499 / generic strategy backends that do not
 * depend on `task_struct` / `cred` / `offset` kernel geometry.
 */
class GenericPlaceholderBackendSpec(
    override val kind: BackendKind,
    override val defaultFrontend: FrontendKind = FrontendKind.UmhForward,
    override val allowedFrontends: Set<FrontendKind> = setOf(FrontendKind.UmhForward, FrontendKind.RootChild),
    override val allowedRoutes: List<RouteKind> = emptyList(),
    override val runSteps: List<String> = listOf("probe", "exploit", "handoff"),
) : BackendProfileSpec {
    override val capabilities: BackendCapabilities = BackendCapabilities(
        needsCpuPair = false,
        supportsFallbackRoute = false,
        supportsOfflineImageExtract = false,
        supportsLegacyV1Import = false,
        supportsAutoProbe = true,
    )

    override val allowedTopLevelKeys: Set<String> = BackendRegistry.CommonV2TopLevelKeys

    override val generalExecutionPaths: List<String> = BackendRegistry.CommonHandoffExecutionPaths

    override fun validate(
        profile: Map<String, Any?>,
        route: String?,
        fallbackTo: String?,
    ): List<ConfigError> {
        val errors = mutableListOf<ConfigError>()
        for (key in profile.keys) {
            if (key !in allowedTopLevelKeys) {
                errors += ConfigError(key, "unknown top-level key")
            }
        }
        val version = SchemaNormalizer.schemaVersionOf(profile)
        if (!SchemaNormalizer.isSupportedVersion(version)) {
            errors += ConfigError("schema_version", "unsupported schema_version $version")
        }
        val id = (profile["id"] as? String) ?: (profile["release"] as? String)
        if (id.isNullOrBlank()) {
            errors += ConfigError("id", "missing strategy id")
        }
        if (route != null && allowedRoutes.isNotEmpty() && allowedRoutes.none { it.token == route }) {
            errors += ConfigError("route", "route $route is not supported by ${kind.token}")
        }
        if (fallbackTo != null && fallbackTo != "none" && !capabilities.supportsFallbackRoute) {
            errors += ConfigError("fallback.to", "${kind.token} does not support fallback routes")
        }
        return errors
    }

    override fun extraWireSections(profile: Map<String, Any?>): List<WireSection> {
        val config = profile["config"].asValueMap() ?: return emptyList()
        val entries = mutableListOf<Pair<String, ULong>>()
        fun walk(prefix: String, map: Map<*, *>) {
            for ((k, v) in map) {
                val path = if (prefix.isEmpty()) k.toString() else "$prefix.$k"
                when (v) {
                    is Map<*, *> -> walk(path, v)
                    is Number -> entries += path to v.toLong().toULong()
                    is Boolean -> entries += path to if (v) 1uL else 0uL
                }
            }
        }
        walk("", config)
        return if (entries.isEmpty()) emptyList() else listOf(WireSection("backend.${kind.token}", entries))
    }
}
