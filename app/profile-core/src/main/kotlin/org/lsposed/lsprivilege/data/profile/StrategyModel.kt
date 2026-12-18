package org.lsposed.lsprivilege.data.profile

import org.lsposed.lsprivilege.data.ValueMap
import org.lsposed.lsprivilege.data.component.BackendKind
import org.lsposed.lsprivilege.data.component.ComponentAvailability
import org.lsposed.lsprivilege.data.component.FrontendKind
import org.lsposed.lsprivilege.data.route.RouteKind

enum class StrategyTier(val token: String, val sortRank: Int) {
    EXACT_VERIFIED("exact_verified", 300),
    GENERIC("generic", 200),
    EXPERIMENTAL("experimental", 100),
    ;

    companion object {
        fun fromToken(token: String?): StrategyTier? = entries.firstOrNull { it.token == token }
    }
}

enum class StrategySource(val sortRank: Int) {
    USER_IMPORTED(30),
    BUILTIN_EXACT(20),
    BUILTIN_GENERIC(10),
}

sealed interface MatchOutcome {
    data class Matched(val reason: String) : MatchOutcome
    data class Rejected(val reason: String) : MatchOutcome
}

/**
 * Declarative frontend matching rule for a schema v2 strategy (or normalized
 * v1 exact profile). All populated constraints are AND-ed together.
 */
data class StrategyMatchRule(
    val unameExact: String? = null,
    val kernelMin: String? = null,
    val kernelMax: String? = null,
    val kmi: List<String> = emptyList(),
    val sdkMin: Int? = null,
    val sdkMax: Int? = null,
    val securityPatchMax: String? = null,
    val excludeBrands: List<String> = emptyList(),
    val any: Boolean = false,
) {
    fun evaluate(facts: DeviceFacts): MatchOutcome {
        if (unameExact != null) {
            return if (facts.unameRelease == unameExact) {
                MatchOutcome.Matched("exact uname match")
            } else {
                MatchOutcome.Rejected("uname mismatch")
            }
        }
        val reasons = mutableListOf<String>()
        val ver = facts.kernelVersion
        if (kernelMin != null) {
            val min = KernelVersion.parse(kernelMin)
                ?: return MatchOutcome.Rejected("invalid kernel_min: $kernelMin")
            if (ver == null || ver < min) {
                return MatchOutcome.Rejected("kernel ${ver ?: "unknown"} < $min")
            }
            reasons += ">=$kernelMin"
        }
        if (kernelMax != null) {
            val max = KernelVersion.parse(kernelMax)
                ?: return MatchOutcome.Rejected("invalid kernel_max: $kernelMax")
            // Treat "6.18" (no patch component) as covering the whole 6.18.x line.
            val ceiling = if (kernelMax.count { it == '.' } < 2) {
                KernelVersion(max.major, max.minor, Int.MAX_VALUE)
            } else {
                max
            }
            if (ver == null || ver > ceiling) {
                return MatchOutcome.Rejected("kernel ${ver ?: "unknown"} > $kernelMax")
            }
            reasons += "<=$kernelMax"
        }
        if (kmi.isNotEmpty()) {
            val actualKmi = facts.kmi
            if (actualKmi == null || actualKmi !in kmi) {
                return MatchOutcome.Rejected("kmi ${actualKmi ?: "unknown"} not in $kmi")
            }
            reasons += "kmi=$actualKmi"
        }
        if (sdkMin != null && facts.sdkInt > 0 && facts.sdkInt < sdkMin) {
            return MatchOutcome.Rejected("sdk ${facts.sdkInt} < $sdkMin")
        }
        if (sdkMax != null && facts.sdkInt > 0 && facts.sdkInt > sdkMax) {
            return MatchOutcome.Rejected("sdk ${facts.sdkInt} > $sdkMax")
        }
        if (securityPatchMax != null && facts.securityPatch.isNotBlank()) {
            if (facts.securityPatch > securityPatchMax) {
                return MatchOutcome.Rejected("patch ${facts.securityPatch} > $securityPatchMax")
            }
            reasons += "patch<=$securityPatchMax"
        }
        if (excludeBrands.isNotEmpty() && facts.brand.isNotBlank()) {
            val lower = facts.brand.lowercase()
            if (excludeBrands.any { it.equals(lower, ignoreCase = true) }) {
                return MatchOutcome.Rejected("brand ${facts.brand} excluded")
            }
        }
        if (reasons.isEmpty() && !any && sdkMin == null && sdkMax == null && excludeBrands.isEmpty()) {
            return MatchOutcome.Rejected("empty match rule")
        }
        val label = if (reasons.isEmpty()) "generic fallback" else reasons.joinToString(", ")
        return MatchOutcome.Matched(label)
    }
}

/** Normalized descriptor for either a schema v1 exact profile or a schema v2 strategy. */
data class StrategyDescriptor(
    val schemaVersion: Int,
    val id: String,
    val title: String,
    val frontend: FrontendKind,
    val backend: BackendKind,
    val route: RouteKind?,
    val fallbackRoute: RouteKind?,
    val match: StrategyMatchRule,
    val tier: StrategyTier,
    val priority: Int,
    val autoProbe: Boolean,
    val stopChainOnDirty: Boolean,
    val recommendShizuku: Boolean,
    val source: StrategySource,
    val sourceFile: String? = null,
    val rawProfile: ValueMap? = null,
) {
    val pipelineAvailable: Boolean
        get() = ComponentAvailability.frontendAvailable(frontend) &&
            ComponentAvailability.backendAvailable(backend)
}

/** One evaluated strategy against [DeviceFacts]. */
data class StrategyCandidate(
    val descriptor: StrategyDescriptor,
    val matchOutcome: MatchOutcome,
    val lastSucceeded: Boolean = false,
) {
    val isMatched: Boolean get() = matchOutcome is MatchOutcome.Matched

    val isRunnable: Boolean get() = isMatched && descriptor.pipelineAvailable

    val matchReason: String
        get() = when (matchOutcome) {
            is MatchOutcome.Matched -> matchOutcome.reason
            is MatchOutcome.Rejected -> matchOutcome.reason
        }
}

/** Deterministic ordering for the auto-probe queue and strategy picker UI. */
object StrategyRanker {
    fun evaluateAll(
        descriptors: List<StrategyDescriptor>,
        facts: DeviceFacts,
        lastSucceededId: String? = null,
    ): List<StrategyCandidate> = descriptors
        .map { desc ->
            StrategyCandidate(
                descriptor = desc,
                matchOutcome = desc.match.evaluate(facts),
                lastSucceeded = lastSucceededId != null && desc.id == lastSucceededId,
            )
        }
        .sortedWith(CandidateComparator)

    /**
     * Builds the ordered execution queue:
     * - When [pinnedStrategyId] is set, only that runnable strategy runs.
     * - Otherwise all runnable strategies with `autoProbe == true` (excluding
     *   experimental tier unless explicitly pinned) run in ranked order.
     */
    fun buildQueue(
        evaluated: List<StrategyCandidate>,
        pinnedStrategyId: String? = null,
    ): List<StrategyCandidate> {
        if (pinnedStrategyId != null) {
            return evaluated.filter { it.descriptor.id == pinnedStrategyId && it.isRunnable }
        }
        return evaluated.filter {
            it.isRunnable &&
                it.descriptor.autoProbe &&
                it.descriptor.tier != StrategyTier.EXPERIMENTAL
        }
    }

    private val CandidateComparator = compareByDescending<StrategyCandidate> { it.isRunnable }
        .thenByDescending { it.isMatched }
        .thenByDescending { it.lastSucceeded }
        .thenByDescending { it.descriptor.source.sortRank }
        .thenByDescending { it.descriptor.tier.sortRank }
        .thenByDescending { it.descriptor.priority }
        .thenBy { it.descriptor.id }
}
