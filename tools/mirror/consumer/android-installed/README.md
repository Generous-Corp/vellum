# Installed Android consumer

An app built from a packed `android-arm64-v8a` SDK archive. It compiles no Vellum
source and sets no mirror build macro. `scripts/android_installed_consumer.py` builds
and signs its APK, and fails if the app needs a library that neither the SDK nor
Android supplies.

It needs an Android SDK with build-tools and a platform, plus the NDK and a JDK.
Nothing is downloaded, and nothing is run on a device or an emulator.

```sh
python3 scripts/android_installed_consumer.py \
  --archive "$SDK_ARCHIVE" --sha256 "$SDK_SHA256" --work-directory "$NEW_DIRECTORY" \
  --android-sdk "$ANDROID_HOME" --ndk "$ANDROID_NDK_HOME" --java-home "$JAVA_HOME"
```

What an app must do, as this one does:

- Register the Dawn bootstrap before any Vellum GPU call, including
  `VellumGpuSurface.nativeCreate`. There is no Java call for it.
- Ship `share/vellum/fonts` as assets, copy them to a directory, and pass it as
  `font_directory`. The SDK cannot read fonts inside an APK.
- Supply the three Java classes. The SDK ships native code only.
- Draw a `View` with an emoji to an image and place that in the scene. Scene text uses
  the packaged fonts, which have no emoji.
