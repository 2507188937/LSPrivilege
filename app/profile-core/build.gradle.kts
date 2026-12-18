@file:Suppress("UnstableApiUsage")

plugins {
    alias(libs.plugins.kotlin.jvm)
}

val repoBuildDir = rootProject.layout.projectDirectory.dir("../build")
layout.buildDirectory.set(repoBuildDir.dir("profile-core"))

kotlin {
    jvmToolchain(21)
}

dependencies {
    implementation(libs.typesafe.config)
    testImplementation(libs.junit)
}

/**
 * Serializes every bundled HOCON kernel profile into the v2 binary layout the
 * native side reads. The exporter runs the same [ProfileMerger] /
 * [ProfileResolver] / `NativeProfileDocument` code as the app.
 */
tasks.register<JavaExec>("exportKernelProfiles") {
    description = "Serialize bundled HOCON kernel profiles into v2 .bin documents"
    group = "build"
    val profilesDir = rootProject.layout.projectDirectory.dir("src/main/assets/kernel_profiles")
    val outputDir = repoBuildDir.dir("kernel-profiles")
    inputs.dir(profilesDir)
    outputs.dir(outputDir)
    classpath = sourceSets["main"].runtimeClasspath
    mainClass.set("org.lsposed.lsprivilege.data.profile.ProfileExporter")
    args(
        profilesDir.asFile.absolutePath,
        outputDir.asFile.absolutePath,
        outputDir.asFile.absolutePath,
    )
}
