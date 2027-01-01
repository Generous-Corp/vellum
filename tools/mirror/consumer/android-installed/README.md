# Installed Android consumer

An app built from a packed Android SDK archive and run on a headless emulator. The
hosted check runs the `android-x86_64` SDK. The `android-arm64-v8a` SDK is built and
linked, but not run. The app compiles no Vellum source and sets no mirror build macro.
`scripts/android_installed_consumer.py` checks:

- every library loads straight from the APK, and nothing it needs is missing;
- the app's own `JNI_OnLoad` runs and registers its methods;
- the SDK's JNI names bind and work: `com.vellum.VellumFileProvider`,
  `com.vellum.VellumPermissions` and `com.vellum.render.VellumGpuSurface`;
- `SkiaDawnSurface` presents to the window through Vulkan, judged by a screenshot of
  the composited display;
- `RenderLoop` delivers one Choreographer callback for each request, none when idle
  and none while paused;
- a tap changes only what it hits, and a swipe reports its moves;
- pause, resume and rotation keep the process alive and redraw the right pixels;
- an emoji and two Thai letters come from the system fonts, while an unassigned code
  point draws the missing-glyph box;
- no GPU time is reported, because Vellum measures it on Metal only;
- `WindowHost` draws a `View` tree into the app's surface: a surface that arrives before
  the tree, one destroyed while the tree is being painted, a replaced host, pause while
  animating, and rotation all end in the right pixels, on screen and read back;
- the window host starts a lost GPU again by itself, stops after three tries when the GPU
  is lost each time, also when it is lost only after showing a frame, and tries again once
  shown;
- a tap, a swipe and two fingers reach the tree at the right place inside a letterboxed
  design size, and leaving the app cancels the touch that is still down;
- `MainThreadDispatcher` runs work from another thread on the main thread, at once and
  after a delay;
- without the installed window host, and for a plug-in editor, creation is refused with
  an error in logcat under the tag `Vellum`;
- the same pixel check refuses a scene with one wrong colour.

An emulator proves none of this for a phone's own GPU driver.

It needs an Android SDK with platform-tools, build-tools, a platform, the emulator and
`system-images;android-34;google_apis;arm64-v8a`, plus the NDK and a JDK. Nothing is
downloaded. The run has its own virtual device, keys and adb server in the work
directory, opens no window, and stops the emulator it started.

```sh
python3 scripts/android_installed_consumer.py \
  --archive "$SDK_ARCHIVE" --sha256 "$SDK_SHA256" --work-directory "$NEW_DIRECTORY" \
  --android-sdk "$ANDROID_HOME" --ndk "$ANDROID_NDK_HOME" --java-home "$JAVA_HOME"
```

`result.json` records what was observed, next to the screenshots and logs. Add
`--build-only` to stop after the APK, or `--gpu swiftshader_indirect` for a software GPU.

What an app must do, as this one does:

- To draw a `View` tree, call `install_android_window_host()` once and follow
  `<vellum/view/android_window_host.hpp>`, as `HostActivity` does.
- To draw with the lower-level GPU API instead, register the Dawn bootstrap before any Vellum GPU call, including
  `VellumGpuSurface.nativeCreate`. There is no Java call for it.
- Ship `share/vellum/fonts` as assets, copy them to a directory, and pass it as
  `font_directory`. The SDK cannot read fonts inside an APK.
- Supply the three Java classes. The SDK ships native code only.
- Draw a `View` with an emoji to an image and place that in the scene. Scene text uses
  the packaged fonts, which have no emoji.
