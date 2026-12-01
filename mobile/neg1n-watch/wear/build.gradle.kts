plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.mckay.neg1n.wear"
    compileSdk = 34

    defaultConfig {
        // Same applicationId as the phone module — see that build.gradle.kts
        // comment / DataLayerReader's doc comment for why.
        applicationId = "com.mckay.neg1n"
        minSdk = 30
        targetSdk = 34
        versionCode = 1
        versionName = "1.0"

        // The watch's own route to Ix when no phone is connected (DirectApi,
        // 2026-11-30). The token is this watch's alone, synced to the build
        // Mac through ~/files/i447/secrets; absent = direct path disabled.
        val tokenFile = File(System.getProperty("user.home"), "files/i447/secrets/neg1n-watch.token")
        val directToken = if (tokenFile.exists()) tokenFile.readText().trim() else ""
        buildConfigField("String", "DIRECT_BASE", "\"https://ix.tail9c51d5.ts.net:8443/neg1n\"")
        buildConfigField("String", "DIRECT_TOKEN", "\"$directToken\"")
    }

    buildFeatures {
        buildConfig = true
    }

    // Sign debug builds with Straylight's debug key, synced to every build Mac
    // through ~/files/i447/secrets (`wear key`). Phone and watch halves must
    // share one signature (Data Layer, `adb install -r`), and Ix's own debug
    // key differs. Absent file = this Mac's own key (install -r will refuse).
    val sharedDebugKey = File(System.getProperty("user.home"), "files/i447/secrets/android-debug.keystore")
    if (sharedDebugKey.exists()) {
        signingConfigs.getByName("debug") { storeFile = sharedDebugKey }
    } else {
        logger.warn("neg1n: $sharedDebugKey missing; signing with this Mac's own debug key")
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.wear:wear:1.3.0")
    implementation("androidx.wear.watchface:watchface-complications-data-source-ktx:1.2.1")
    implementation("com.google.android.gms:play-services-wearable:18.2.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-play-services:1.8.1")
    implementation("androidx.recyclerview:recyclerview:1.3.2")
    // RemoteInputIntentHelper: Wear's system text entry (keyboard + voice
    // dictation) for the -1g goal tap — see RitualListActivity.
    implementation("androidx.wear:wear-input:1.1.0")
    testImplementation("junit:junit:4.13.2")
}
