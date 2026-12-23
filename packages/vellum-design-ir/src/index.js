export {
    AUTHORED_OVERLAY_SCHEMA,
    AUTHORED_OVERLAY_VERSION,
    COMPILER_NAME,
    COMPILER_VERSION,
    BLEND_MODES,
    BLEND_MODES_TIER_1,
    BLEND_MODES_TIER_2,
    DESIGN_IR_COMPOSITING_VERSION,
    DESIGN_IR_PLOTS_VERSION,
    DESIGN_IR_SCHEMA,
    DESIGN_IR_LATEST_VERSION,
    DESIGN_IR_MATERIALS_VERSION,
    DESIGN_IR_TRACKS_VERSION,
    DESIGN_IR_VECTOR_ASSET_VERSION,
    DESIGN_IR_VERSION,
    DESIGN_IR_VERSIONS,
    DISPOSITIONS,
    MASK_MODES,
    REIMPORT_REPORT_SCHEMA,
    REIMPORT_REPORT_VERSION,
    SEVERITIES,
    SUPPORTED_DESIGN_IR_VERSIONS,
    blendModeTier,
} from './constants.js';
export { buildLossReport, normalizeDiagnostic } from './diagnostics.js';
export { DesignIRConflictError, DesignIRValidationError } from './errors.js';
export {
    assertSourceKey,
    encodeIdentitySegment,
    identitySetFingerprint,
    indexTree,
    namespacedIdentity,
} from './identity.js';
export { assertNoDuplicateIdentities, normalizeImport } from './normalize.js';
export {
    decodeFigmaPluginExport,
    FIGMA_PLUGIN_COMPAT_SCHEMA_VERSION,
    FIGMA_PLUGIN_FORMAT,
    FIGMA_PLUGIN_PARSER_VERSION,
} from './figma-plugin.js';
export { decodeAssetDataUrl, localizeAssetDataUrl, normalizeSha256ContentHash } from './assets.js';
export { decodeFigFile, FIG_FILE_COMPAT_SCHEMA_VERSION, FIG_FILE_PARSER_VERSION } from './fig-file/import.js';
export { AUDIO_CONTROL_MAP_SCHEMA, AUDIO_CONTROL_MAP_VERSION, validateAudioControlMap } from './audio-control-map.js';
export {
    BROWSER_CAPTURE_ENVELOPE_SCHEMA,
    lowerBrowserCaptureToDesignIR,
    validateBrowserCaptureEnvelope,
    collectBrowserInteractionCoverage,
} from './browser-capture.js';
export { applyAuthoredOverlay, emptyAuthoredOverlay, resolveReference } from './overlay.js';
export { reimportDesign } from './reimport.js';
export { generateBakedCpp, generateCpp, generatePulpCpp } from './generate-cpp.js';
export { designIRVersionProblem, findVectorAssetField, requiredDesignIRVersion } from './versions.js';
export {
    DEFAULT_SVG_NODE_BUDGET,
    DEFAULT_SVG_PATH_DATA_BUDGET,
    importSvgAsset,
    SVG_ASSET_LIMITS,
    svgAssetToDesignIR,
    SvgAssetRefusal,
} from './svg-asset.js';
export { canonicalize, deepClone, fnv1a32, jsonEqual, stableStringify } from './stable-json.js';
export { diffTokens, normalizeTokens, resolveTokenLayers } from './tokens.js';
export { adaptPulpV1, pulpV1ToDesignIR } from './pulp-v1.js';
export { classifyTokenTweak, lockTokenInDesignMd } from './token-lock.js';
export {
    parseAuthoredOverlay,
    parseDesignIR,
    parseReimportReport,
    validateAuthoredOverlay,
    validateDesignIR,
    validateReimportReport,
} from './validate.js';

import { indexTree } from './identity.js';

export function summarizeDesignIR(document) {
    const { index } = indexTree(document.root);
    const identityStrategies = {};
    const kinds = {};
    for (const { node } of index.values()) {
        identityStrategies[node.identity.strategy] =
            (identityStrategies[node.identity.strategy] ?? 0) + 1;
        kinds[node.kind] = (kinds[node.kind] ?? 0) + 1;
    }
    return {
        assets: document.assets.length,
        diagnostics: document.diagnostics.length,
        identityStrategies,
        kinds,
        losses: document.lossReport.lossCount,
        nodes: index.size,
        revision: document.source.revision,
        schemaVersion: document.schemaVersion,
        sourceKey: document.source.key,
        tokens: Object.keys(document.tokens).length,
    };
}
