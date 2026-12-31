# iOS runtime test

`scripts/ios_installed_runtime.py` builds this app against an extracted iOS simulator SDK
and runs `ui_tests.m` on it in a new, headless simulator:

```sh
python3 scripts/ios_installed_runtime.py --prefix "$SIMULATOR_SDK" --work-directory "$NEW_DIRECTORY"
```

`.github/workflows/ios-installed-runtime.yml` does this on an iPhone simulator when a pull
request changes the iOS hosts or these tests.

After the tests, the script runs three of them once more with a broken app. It draws one corner
in a wrong colour for `testWindowDrawsAndAnimates`, and its taps lose no GPU for
`testWindowReplacesALostGpu` and `testEditorReplacesALostGpu`. The run is an error unless each
test fails at exactly that point.

The tests judge the app only by screenshots. Vellum's own frame counters can report a
frame that never reached the screen.

| Test | What it shows |
| --- | --- |
| `testWindowDrawsAndAnimates` | four corner colours, a colour emoji, and a strip that keeps changing |
| `testTouchReachesTheViewUnderTheFinger` | a tap and a drag each reach only their own view |
| `testRecognizerTakesOverAHeldTouch` | a gesture recognizer claims a held touch, the view under it is told, and the press ends when the finger lifts |
| `testCancelledTouch` | a touch UIKit cancels is not a click, and the next tap still works |
| `testDropdownCoversTheViewUnderIt` | a tap on an open dropdown's row does not press the button behind it; a tap outside closes it without choosing |
| `testPopoverCoversTheViewUnderIt` | an open popover gets the press, not the button behind it or its gesture recognizer; a tap outside closes it |
| `testDragHandlerClosesTheWindow` | a drag handler can close the window and destroy its views |
| `testCpuWindowTouches`, `testCpuEditorTouches`, `testCpuDropdownCoversTheViewUnderIt` | the same touch and dropdown checks in the hosts that draw with the CPU |
| `testCpuEditorRunsItsIdleCallback` | the editor that draws with the CPU keeps calling its idle callback, which runs scripts and timers |
| `testStillWindowRedrawsWhenActive` | a window that asks for no frames is redrawn when the app returns |
| `testStillEditorRedrawsWhenItsHostIsActive` | an editor does the same when the app that hosts its extension becomes active. The notification is posted by hand |
| `testWindowDrawsAfterAFailedGpuStart` | a window whose first GPU start fails draws after a later one. Control: it stays blank when every start fails. The app refuses Dawn its Metal queue; the SDK has no setting for it |
| `testWindowReplacesALostGpu`, `testEditorReplacesALostGpu` | after a forced loss of the GPU the host gets a new one, which the app marks, and the next change is drawn, three times in a row. When every new GPU is lost too, the host gives up and the next change is not drawn |
| `testRotation` | correct corners and touches in landscape, and after turning back |
| `testBackgroundAndForeground` | three trips to the home screen, each followed by a touch and new frames |
| `testDesignViewportMapsTouches` | a letterboxed page, with touches mapped into it |
| `testEditorDrawsAndTakesTouches` | the plug-in editor host, inside a plain app rather than an AUv3 host. The app registers no Dawn bootstrap, so the editor must |
| `testEditorAnimatesWithoutAnIdleCallback`, `testCpuEditorAnimatesWithoutAnIdleCallback` | an editor's frame clock runs although the app set no idle callback. Control: nothing moves without a subscriber |
| `testEditorDefersItsPresentation`, `testCpuEditorDefersItsPresentation` | until the app resumes the presentation only the editor's background colour shows |
| `testEditorFollowsAResizeFromOutside`, `testCpuEditorFollowsAResizeFromOutside` | the page and the host's size follow a view that UIKit resizes. Control: a view that is not resized fails the corner check |
| `testClosingFreesTheWindow`, `testClosingFreesTheCpuWindow`, `testClosingFreesTheEditor`, `testClosingFreesTheCpuEditor` | the native window and view are freed after a close. Control: a view the app keeps is reported |
| `testFrameCallbackClosesTheWindow`, `testFrameCallbackClosesTheEditor`, `testFrameCallbackClosesTheCpuEditor` | a frame clock callback can close the window or editor and destroy its views; the native view is freed. The app overwrites what is deleted from then on, so a host that still uses it is likely to crash |
| `testLayoutClosesTheWindow`, `testLayoutClosesTheCpuWindow`, `testLayoutClosesTheEditor`, `testLayoutClosesTheCpuEditor` | the same from a view's layout, which runs while the host draws. The views are destroyed afterwards |
| `testHeldTouchClosesTheCpuWindow` | the same from a gesture recognizer during a held touch |
| `testSceneSurface` | a scene drawn on `SkiaDawnSurface` without the window host |
| `testScreenshotOfUIKitCorners` | control: the same check passes on plain UIKit views |
| `testWrongColourIsRejected` | control: the check fails when one corner has the wrong colour |

Each device's directory holds the screenshots, `tests.log`, `broken-app.log` and the app's own `app.log`.
`app.log` names every touch the app got, so a tap that never arrived can be told from one the host lost.
The simulator draws with the Mac's GPU, so this does not show that a physical device works.
