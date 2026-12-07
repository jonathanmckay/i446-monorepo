plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.mckay.neg1n.phone"
    compileSdk = 34

    defaultConfig {
        // Same applicationId as the wear module, deliberately: Wear OS's
        // Data Layer scopes DataItems/listeners per package identity, so a
        // phone half and watch half of one companion app must share it to
        // see each other's data at all (see DataLayerReader's doc comment
        // for how this was found — different ids meant the data genuinely
        // never crossed devices, confirmed via dumpsys). `namespace` above
        // stays module-specific; only applicationId needs to match.
        applicationId = "com.mckay.neg1n"
        minSdk = 28
        targetSdk = 34
        versionCode = 1
        versionName = "1.0"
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
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("com.google.android.material:material:1.12.0")
    implementation("com.google.android.gms:play-services-wearable:18.2.0")
    implementation("androidx.work:work-runtime-ktx:2.9.1")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-play-services:1.8.1")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.4")
    // VO2max + resting HR (CardioSync). alpha07: the newest that builds
    // against compileSdk 34, the only platform installed on the build Macs.
    implementation("androidx.health.connect:connect-client:1.1.0-alpha07")
}
