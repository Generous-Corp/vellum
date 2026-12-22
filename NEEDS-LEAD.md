# Chromium capture validation

## Host browser check

Once the capture imports and font fixture are available, run on a host with Chrome for Testing. Set `CHROME_FOR_TESTING` to the absolute path to its executable.

    test -x "$CHROME_FOR_TESTING" && VELLUM_CHROME_PATH="$CHROME_FOR_TESTING" node --test authoring/chromium/capture.integration.test.mjs

The GPU macOS workflow exports `VELLUM_CHROME_PATH`. Add the proof to that workflow when its inputs are available. The capture integration proof currently has no CI invocation.

## Capture dependencies

The capture implementation has 22 unresolved imports at this head. They include `authoring/chromium/security.mjs`, `authoring/chromium/browser_process.mjs`, and `authoring/jsx-runtime/materialized_binding_contract.mjs`. The pre-mount document test also needs a Vellum-owned WOFF2 fixture. These inputs are outside the two-file capture port.
