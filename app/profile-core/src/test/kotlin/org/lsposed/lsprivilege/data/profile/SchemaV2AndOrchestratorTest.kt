package org.lsposed.lsprivilege.data.profile

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.lsposed.lsprivilege.data.HoconSupport
import org.lsposed.lsprivilege.data.NativeProfileDocument
import org.lsposed.lsprivilege.data.asValueMap
import org.lsposed.lsprivilege.data.component.BackendKind
import org.lsposed.lsprivilege.data.component.FrontendKind

class SchemaV2AndOrchestratorTest {
    @Test
    fun `DeviceFacts parses kernel version and GKI KMI`() {
        val facts = DeviceFacts(
            unameRelease = "6.6.118-android15-8-g93e223c276e7-abogki500782043-4k",
            sdkInt = 35,
            securityPatch = "2026-05-01",
            brand = "OnePlus",
        )
        assertEquals(KernelVersion(6, 6, 118), facts.kernelVersion)
        assertEquals("android15-6.6", facts.kmi)
    }

    @Test
    fun `SchemaNormalizer parses schema v2 generic strategy without hardcoded release`() {
        val text = """
            schema_version = 2
            id = "generic-64560-kmi"
            title = "Generic 64560 (6.1–6.12)"
            pipeline {
              frontend = "umh_forward"
              backend = "cve_2026_64560"
            }
            match {
              kernel_min = "6.1"
              kernel_max = "6.12"
              kmi = ["android14-6.1", "android15-6.6", "android16-6.12"]
              security_patch_max = "2026-08-01"
              exclude_brands = ["BlockedBrand"]
            }
            strategy {
              tier = "generic"
              priority = 60
              auto_probe = true
              stop_chain_on_dirty = true
            }
            config {
              max_attempts = 4
              dry_run = false
            }
            execution {
              handoff {
                module_poll_attempts = 20
              }
            }
        """.trimIndent()
        val map = requireNotNull(HoconSupport.parseValue(text).asValueMap())
        val desc = requireNotNull(SchemaNormalizer.parse(map, StrategySource.BUILTIN_GENERIC, "generic.conf"))
        assertEquals(2, desc.schemaVersion)
        assertEquals("generic-64560-kmi", desc.id)
        assertEquals(FrontendKind.UmhForward, desc.frontend)
        assertEquals(BackendKind.Cve2026_64560, desc.backend)
        assertEquals(StrategyTier.GENERIC, desc.tier)
        assertEquals(60, desc.priority)
        assertTrue(desc.stopChainOnDirty)

        // Non-43499 v2 strategy validates cleanly without task_struct / cred / offset.
        assertEquals(emptyList<ConfigError>(), ProfileResolver.validateMerged(map, null, null))

        val goodDevice = DeviceFacts(
            unameRelease = "6.6.89-android15-8-g123456-4k",
            sdkInt = 35,
            securityPatch = "2026-06-01",
            brand = "Pixel",
        )
        assertTrue(desc.match.evaluate(goodDevice) is MatchOutcome.Matched)

        val patchedDevice = goodDevice.copy(securityPatch = "2026-09-01")
        assertTrue(desc.match.evaluate(patchedDevice) is MatchOutcome.Rejected)

        val blockedBrand = goodDevice.copy(brand = "blockedbrand")
        assertTrue(desc.match.evaluate(blockedBrand) is MatchOutcome.Rejected)

        // PRIV1 v2 round-trip preserves non-43499 frontend/backend header ids and backend.* section.
        val doc = NativeProfileDocument.fromStrategy(
            descriptor = desc,
            runtimeRelease = goodDevice.unameRelease,
            resolvedProfile = map,
        ) { path -> ProfileResolver.nativeValue(map, null, null, path) }
        val decoded = requireNotNull(NativeProfileDocument.fromBinary(doc.toBinary()))
        assertEquals(goodDevice.unameRelease, decoded.release)
        assertEquals(FrontendKind.UmhForward.wire.toUShort(), decoded.frontendKind)
        assertEquals(BackendKind.Cve2026_64560.wire.toUShort(), decoded.backendKind)
        val backendSec = decoded.extraSections.firstOrNull { it.name == "backend.cve_2026_64560" }
        assertNotNull(backendSec)
        assertEquals(4uL, backendSec!!.entries.toMap()["max_attempts"])
        assertEquals(0uL, backendSec.entries.toMap()["dry_run"])
    }

    @Test
    fun `StrategyRanker prioritizes lastSucceeded then source, tier, and priority`() {
        val facts = DeviceFacts("6.6.118-android15-8-test-4k", sdkInt = 35)
        fun mk(id: String, tier: StrategyTier, priority: Int, source: StrategySource) =
            StrategyDescriptor(
                schemaVersion = 2,
                id = id,
                title = id,
                frontend = FrontendKind.RootChild,
                backend = BackendKind.Cve2026_43499,
                route = null,
                fallbackRoute = null,
                match = StrategyMatchRule(any = true),
                tier = tier,
                priority = priority,
                autoProbe = true,
                stopChainOnDirty = true,
                recommendShizuku = false,
                source = source,
            )

        val genericHigh = mk("gen-high", StrategyTier.GENERIC, 90, StrategySource.BUILTIN_GENERIC)
        val genericLow = mk("gen-low", StrategyTier.GENERIC, 10, StrategySource.BUILTIN_GENERIC)
        val exact = mk("exact", StrategyTier.EXACT_VERIFIED, 50, StrategySource.BUILTIN_EXACT)
        val experimental = mk("exp", StrategyTier.EXPERIMENTAL, 999, StrategySource.BUILTIN_GENERIC)

        val evaluated = StrategyRanker.evaluateAll(
            descriptors = listOf(genericLow, experimental, genericHigh, exact),
            facts = facts,
            lastSucceededId = "gen-low",
        )
        // Experimental stays out of auto queue; lastSucceeded wins first slot.
        val queue = StrategyRanker.buildQueue(evaluated, pinnedStrategyId = null)
        assertEquals(listOf("gen-low", "exact", "gen-high"), queue.map { it.descriptor.id })

        // Pinning allows explicitly running an experimental strategy alone.
        val pinned = StrategyRanker.buildQueue(evaluated, pinnedStrategyId = "exp")
        assertEquals(listOf("exp"), pinned.map { it.descriptor.id })
    }

    @Test
    fun `ProbeOrchestrator advances on clean skip and halts immediately on dirty failure`() {
        fun candidate(id: String, stopOnDirty: Boolean = true) = StrategyCandidate(
            descriptor = StrategyDescriptor(
                schemaVersion = 2,
                id = id,
                title = id,
                frontend = FrontendKind.RootChild,
                backend = BackendKind.Cve2026_43499,
                route = null,
                fallbackRoute = null,
                match = StrategyMatchRule(any = true),
                tier = StrategyTier.GENERIC,
                priority = 50,
                autoProbe = true,
                stopChainOnDirty = stopOnDirty,
                recommendShizuku = false,
                source = StrategySource.BUILTIN_GENERIC,
            ),
            matchOutcome = MatchOutcome.Matched("any"),
        )

        val q1 = listOf(candidate("s1"), candidate("s2"), candidate("s3"))
        val resSuccess = ProbeOrchestrator.runQueue(q1) { c ->
            when (c.descriptor.id) {
                "s1" -> ProbeOutcome.CleanSkip("patched")
                "s2" -> ProbeOutcome.Succeeded
                else -> error("should not run s3 after s2 succeeded")
            }
        }
        assertEquals("s2", resSuccess.succeeded?.descriptor?.id)
        assertEquals(2, resSuccess.attempts.size)
        assertFalse(resSuccess.abortedDirty)

        val resDirty = ProbeOrchestrator.runQueue(q1) { c ->
            when (c.descriptor.id) {
                "s1" -> ProbeOutcome.CleanSkip("not vulnerable")
                "s2" -> ProbeOutcome.DirtyFailure(2, "race timeout")
                else -> error("must not run s3 after dirty failure on s2")
            }
        }
        assertNull(resDirty.succeeded)
        assertTrue(resDirty.abortedDirty)
        assertEquals(2, resDirty.attempts.size)
        assertEquals(2, resDirty.exitCode)
    }
}
