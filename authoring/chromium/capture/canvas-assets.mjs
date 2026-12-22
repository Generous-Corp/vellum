// SPDX-License-Identifier: MIT
import { pngDimensions, sha256 } from "./bytes.mjs";

const MAX_CAPTURED_CANVASES = 32;
const MAX_CAPTURED_CANVAS_PIXELS = 64 * 1024 * 1024;

function capturedCanvasNodes(snapshot) {
  const document = snapshot.documents?.[0];
  const nodes = document?.nodes;
  const strings = snapshot.strings ?? [];
  if (!nodes) return [];

  const canvases = [];
  const seenBackendNodeIds = new Set();
  for (let index = 0; index < (nodes.nodeName?.length ?? 0); index++) {
    const tag = String(strings[nodes.nodeName[index]] ?? "").toLowerCase();
    if (tag !== "canvas") continue;
    const backendNodeId = nodes.backendNodeId?.[index];
    if (!Number.isInteger(backendNodeId) || backendNodeId <= 0) continue;
    if (seenBackendNodeIds.has(backendNodeId)) {
      throw new Error(
        `browser capture found duplicate canvas backend node ${backendNodeId}`);
    }
    seenBackendNodeIds.add(backendNodeId);
    let vellumId = '';
    const attributes = nodes.attributes?.[index] ?? [];
    for (let attr = 0; attr + 1 < attributes.length; attr += 2) {
      const name = String(strings[attributes[attr]] ?? '').toLowerCase();
      if (name !== 'data-pulp-id') continue;
      vellumId = String(strings[attributes[attr + 1]] ?? '');
      break;
    }
    canvases.push({ backendNodeId, vellumId });
  }
  if (canvases.length > MAX_CAPTURED_CANVASES) {
    throw new Error(
      `browser capture found ${canvases.length} canvases; maximum is ` +
      `${MAX_CAPTURED_CANVASES}`);
  }
  return canvases;
}

// Read a canvas's raster only when the backing-store dimensions are within the
// remaining capture budget. This is used around captureBeyondViewport: Chrome
// may dispatch a resize while producing that screenshot, and a page resize
// handler can clear a canvas after the accepted frame has already been chosen.
// Keeping the check outside the screenshot path makes that mutation fail closed
// instead of publishing a plausible but incomplete browser.png.
async function readCanvasRasterSignature(cdp, backendNodeId, pixelBudget) {
  const resolved = await cdp.call("DOM.resolveNode", { backendNodeId });
  const objectId = resolved.object?.objectId;
  if (!objectId) {
    throw new Error(`could not resolve canvas backend node ${backendNodeId}`);
  }
  try {
    const measured = await cdp.call("Runtime.callFunctionOn", {
      objectId,
      functionDeclaration: `function() {
        if (!(this instanceof HTMLCanvasElement))
          throw new Error('resolved node is not a canvas');
        return { width: this.width, height: this.height };
      }`,
      returnByValue: true,
    });
    const width = Number(measured.result?.value?.width);
    const height = Number(measured.result?.value?.height);
    const pixels = width * height;
    if (!Number.isInteger(width) || !Number.isInteger(height) ||
        width <= 0 || height <= 0 || !Number.isSafeInteger(pixels)) {
      throw new Error(`canvas backend node ${backendNodeId} has invalid size`);
    }
    if (pixels > pixelBudget) {
      throw new Error(
        `captured canvas pixels exceed ${MAX_CAPTURED_CANVAS_PIXELS}`);
    }
    const encoded = await cdp.call("Runtime.callFunctionOn", {
      objectId,
      functionDeclaration: `function() {
        if (!(this instanceof HTMLCanvasElement))
          throw new Error('resolved node is not a canvas');
        return this.toDataURL('image/png');
      }`,
      returnByValue: true,
    });
    const dataUrl = String(encoded.result?.value ?? "");
    const prefix = "data:image/png;base64,";
    if (!dataUrl.startsWith(prefix)) {
      throw new Error(`canvas backend node ${backendNodeId} did not produce PNG`);
    }
    const pixelsRead = await cdp.call("Runtime.callFunctionOn", {
      objectId,
      functionDeclaration: `function() {
        const context = this.getContext('2d');
        if (!context) return { nonzero: null };
        const data = context.getImageData(0, 0, this.width, this.height).data;
        let nonzero = 0;
        for (let index = 3; index < data.length; index += 4) {
          if (data[index] > 8) nonzero++;
        }
        return { nonzero };
      }`,
      returnByValue: true,
    });
    return {
      backendNodeId,
      width,
      height,
      pixels,
      sha256: sha256(Buffer.from(dataUrl.slice(prefix.length), "base64")),
      nonzero: Number.isSafeInteger(pixelsRead.result?.value?.nonzero)
        ? pixelsRead.result.value.nonzero : null,
    };
  } finally {
    await cdp.call("Runtime.releaseObject", { objectId }).catch(() => {});
  }
}

export async function captureCanvasRasterSignatures(cdp, snapshot) {
  const canvases = capturedCanvasNodes(snapshot);
  const signatures = [];
  let totalPixels = 0;
  for (const { backendNodeId } of canvases) {
    const signature = await readCanvasRasterSignature(
      cdp, backendNodeId, MAX_CAPTURED_CANVAS_PIXELS - totalPixels);
    totalPixels += signature.pixels;
    signatures.push(signature);
  }
  return signatures;
}

export async function verifyCanvasRasterSignatures(
  cdp, signatures, { allowDeterministicRepaint = false } = {}) {
  let totalPixels = 0;
  for (const expected of signatures) {
    let actual;
    try {
      actual = await readCanvasRasterSignature(
        cdp, expected.backendNodeId,
        MAX_CAPTURED_CANVAS_PIXELS - totalPixels);
    } catch (cause) {
      const error = new Error(
        `captureBeyondViewport could not verify canvas backend node ` +
        `${expected.backendNodeId} after capturing overflow content: ` +
        `${cause.message}; refusing to publish incomplete canvas evidence`);
      error.code = "capture-canvas-overflow-resize";
      throw error;
    }
    totalPixels += actual.pixels;
    if (actual.width === expected.width && actual.height === expected.height &&
        actual.sha256 === expected.sha256) continue;
    if (allowDeterministicRepaint && expected.nonzero > 0 && actual.nonzero > 0)
      continue;
    const error = new Error(
      `captureBeyondViewport changed canvas backend node ` +
      `${expected.backendNodeId} while capturing overflow content ` +
      `(before ${expected.width}x${expected.height}/${expected.sha256}, ` +
      `after ${actual.width}x${actual.height}/${actual.sha256}); ` +
      "refusing to publish incomplete canvas evidence");
    error.code = "capture-canvas-overflow-resize";
    throw error;
  }
}

export async function captureCanvasAssets(
  cdp, snapshot, screenshotOptions, presentationEncoding, captureStableScreenshot) {
  const canvases = capturedCanvasNodes(snapshot);

  const assets = [];
  let totalPixels = 0;
  for (const { backendNodeId, vellumId } of canvases) {
    const resolved = await cdp.call("DOM.resolveNode", { backendNodeId });
    const objectId = resolved.object?.objectId;
    if (!objectId) {
      throw new Error(`could not resolve canvas backend node ${backendNodeId}`);
    }
    try {
      // Inspect the backing-store dimensions before asking Chromium to encode
      // anything.  A malicious or accidental enormous canvas must fail before
      // toDataURL can allocate its unbounded intermediate PNG/base64 buffers.
      const measured = await cdp.call("Runtime.callFunctionOn", {
        objectId,
        functionDeclaration: `function() {
          if (!(this instanceof HTMLCanvasElement))
            throw new Error('resolved node is not a canvas');
          const r = this.getBoundingClientRect();
          return {
            width: this.width, height: this.height,
            bounds: {
              left: r.left + window.scrollX,
              top: r.top + window.scrollY,
              width: r.width,
              height: r.height
            }
          };
        }`,
        returnByValue: true,
      });
      const width = Number(measured.result?.value?.width);
      const height = Number(measured.result?.value?.height);
      const pixels = width * height;
      if (!Number.isInteger(width) || !Number.isInteger(height) ||
          width <= 0 || height <= 0 || !Number.isSafeInteger(pixels)) {
        throw new Error(`canvas backend node ${backendNodeId} has invalid size`);
      }
      totalPixels += pixels;
      if (!Number.isSafeInteger(totalPixels) ||
          totalPixels > MAX_CAPTURED_CANVAS_PIXELS) {
        throw new Error(
          `captured canvas pixels exceed ${MAX_CAPTURED_CANVAS_PIXELS}`);
      }

      // Capture the browser-composited canvas in final viewport coordinates,
      // rather than serializing its untransformed backing store. CSS may scale
      // or translate a high-DPI canvas (Spectr's fixed design viewport does
      // both); a raw toDataURL plane cannot be overlaid at 1:1 and therefore
      // cannot reconstruct the accepted Chromium frame.
      await cdp.call("Runtime.callFunctionOn", {
        objectId,
        functionDeclaration: `async function() {
          if (globalThis.__pulpCanvasIsolationRestore)
            throw new Error('canvas isolation is already active');
          const rect = this.getBoundingClientRect();
          const body = document.body;
          const root = document.documentElement;
          const roots = [document.documentElement, document.body].filter(Boolean);
          const backgrounds = roots.map(element => ({
            element,
            value: element.style.getPropertyValue('background'),
            priority: element.style.getPropertyPriority('background')
          }));
          const bodyVisibility = body ? {
            value: body.style.getPropertyValue('visibility'),
            priority: body.style.getPropertyPriority('visibility')
          } : null;
          if (body) body.style.setProperty('visibility', 'hidden', 'important');
          for (const item of backgrounds)
            item.element.style.setProperty('background', 'transparent', 'important');
          // Chromium draws a canvas bitmap into the element's CONTENT box;
          // the border and padding around it belong to the element's own box
          // paint. Placing the overlay on the border box would stretch the
          // bitmap across the border and shift every stroke inward.
          const computed = getComputedStyle(this);
          const px = name => parseFloat(computed.getPropertyValue(name)) || 0;
          const insetLeft = px('border-left-width') + px('padding-left');
          const insetTop = px('border-top-width') + px('padding-top');
          const insetRight = px('border-right-width') + px('padding-right');
          const insetBottom = px('border-bottom-width') + px('padding-bottom');
          const overlay = document.createElement('img');
          overlay.src = this.toDataURL('image/png');
          overlay.style.cssText = [
            'position:absolute', 'display:block', 'visibility:visible',
            'pointer-events:none', 'margin:0', 'padding:0', 'border:0',
            'max-width:none', 'max-height:none', 'object-fit:fill',
            'left:' + (rect.left + window.scrollX + insetLeft) + 'px',
            'top:' + (rect.top + window.scrollY + insetTop) + 'px',
            'width:' + Math.max(0, rect.width - insetLeft - insetRight) + 'px',
            'height:' + Math.max(0, rect.height - insetTop - insetBottom) + 'px'
          ].join(';');
          root.appendChild(overlay);
          globalThis.__pulpCanvasIsolationRestore = {
            overlay, body, bodyVisibility, backgrounds
          };
          if (typeof overlay.decode === 'function') await overlay.decode();
          return true;
        }`,
        awaitPromise: true,
        returnByValue: true,
      });
      await cdp.call("Emulation.setDefaultBackgroundColorOverride", {
        color: { r: 0, g: 0, b: 0, a: 0 },
      });
      const bytes = await captureStableScreenshot(cdp, {
        ...screenshotOptions,
      }, 6, 16, 2, presentationEncoding);
      if (!bytes) throw new Error(
        `canvas backend node ${backendNodeId} did not present a stable isolated frame`);
      const dimensions = pngDimensions(bytes);
      assets.push({
        id: `canvas:${backendNodeId}`,
        kind: "canvas-snapshot",
        mime_type: "image/png",
        path: `canvas-${backendNodeId}.png`,
        sha256: sha256(bytes),
        width_px: dimensions.width,
        height_px: dimensions.height,
        backend_node_id: backendNodeId,
        ...(vellumId ? { vellum_id: vellumId } : {}),
        bounds: {
          left: Number(measured.result?.value?.bounds?.left ?? 0),
          top: Number(measured.result?.value?.bounds?.top ?? 0),
          width: Number(measured.result?.value?.bounds?.width ?? 0),
          height: Number(measured.result?.value?.bounds?.height ?? 0),
        },
        bytes,
      });
    } finally {
      await cdp.call("Emulation.setDefaultBackgroundColorOverride", {})
        .catch(() => {});
      await cdp.call("Runtime.evaluate", {
        expression: `(() => {
          const restore = globalThis.__pulpCanvasIsolationRestore;
          if (!restore) return false;
          restore.overlay?.remove();
          if (restore.body && restore.bodyVisibility?.value)
            restore.body.style.setProperty('visibility',
              restore.bodyVisibility.value,
              restore.bodyVisibility.priority || '');
          else restore.body?.style.removeProperty('visibility');
          for (const item of restore.backgrounds) {
            if (item.value) item.element.style.setProperty(
              'background', item.value, item.priority || '');
            else item.element.style.removeProperty('background');
          }
          delete globalThis.__pulpCanvasIsolationRestore;
          return true;
        })()`,
        returnByValue: true,
      }).catch(() => {});
      await cdp.call("Runtime.releaseObject", { objectId }).catch(() => {});
    }
  }
  return assets;
}

export async function deriveCanvasCompositionEvidence(cdp, browserBytes, chromeBytes) {
  const browserUrl = `data:image/png;base64,${browserBytes.toString("base64")}`;
  const chromeUrl = `data:image/png;base64,${chromeBytes.toString("base64")}`;
  const result = await cdp.call("Runtime.evaluate", {
    expression: `(async () => {
      const load = async (url) => {
        const image = new Image();
        image.src = url;
        if (typeof image.decode === 'function') await image.decode();
        else await new Promise((resolve, reject) => {
          image.onload = resolve;
          image.onerror = reject;
        });
        return image;
      };
      const [browser, chrome] = await Promise.all([
        load(${JSON.stringify(browserUrl)}),
        load(${JSON.stringify(chromeUrl)})
      ]);
      if (browser.naturalWidth !== chrome.naturalWidth ||
          browser.naturalHeight !== chrome.naturalHeight)
        throw new Error('browser and chrome evidence extents differ');
      const width = browser.naturalWidth;
      const height = browser.naturalHeight;
      const read = (image) => {
        const canvas = document.createElement('canvas');
        canvas.width = width;
        canvas.height = height;
        const context = canvas.getContext('2d', {
          alpha: true, willReadFrequently: true
        });
        if (!context) throw new Error('could not create evidence canvas');
        context.drawImage(image, 0, 0);
        return context.getImageData(0, 0, width, height);
      };
      const accepted = read(browser);
      const withoutCanvases = read(chrome);
      const output = new ImageData(width, height);
      let changedPixels = 0;
      for (let pixel = 0; pixel < accepted.data.length; pixel += 4) {
        if (accepted.data[pixel] === withoutCanvases.data[pixel] &&
            accepted.data[pixel + 1] === withoutCanvases.data[pixel + 1] &&
            accepted.data[pixel + 2] === withoutCanvases.data[pixel + 2])
          continue;
        output.data[pixel] = accepted.data[pixel];
        output.data[pixel + 1] = accepted.data[pixel + 1];
        output.data[pixel + 2] = accepted.data[pixel + 2];
        output.data[pixel + 3] = 255;
        changedPixels++;
      }
      const canvas = document.createElement('canvas');
      canvas.width = width;
      canvas.height = height;
      const context = canvas.getContext('2d', { alpha: true });
      if (!context) throw new Error('could not encode evidence canvas');
      context.putImageData(output, 0, 0);
      return { dataUrl: canvas.toDataURL('image/png'), changedPixels };
    })()`,
    awaitPromise: true,
    returnByValue: true,
  });
  const value = result.result?.value;
  const prefix = "data:image/png;base64,";
  if (!value || !Number.isSafeInteger(value.changedPixels) ||
      value.changedPixels < 0 ||
      typeof value.dataUrl !== "string" ||
      !value.dataUrl.startsWith(prefix)) {
    throw new Error("browser did not produce valid canvas composition evidence");
  }
  return {
    bytes: Buffer.from(value.dataUrl.slice(prefix.length), "base64"),
    changedPixels: value.changedPixels,
  };
}
