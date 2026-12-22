export const DESIGN_IR_SCHEMA: 'https://vellum.dev/schemas/design-ir/v1';
export const AUTHORED_OVERLAY_SCHEMA: 'https://vellum.dev/schemas/design-ir/authored-overlay/v1';
export const REIMPORT_REPORT_SCHEMA: 'https://vellum.dev/schemas/design-ir/reimport-report/v1';
export const DESIGN_IR_VERSION: 1;
export const DESIGN_IR_COMPOSITING_VERSION: 2;
export const DESIGN_IR_MATERIALS_VERSION: 3;
/** The DesignIR version that adds animation tracks on nodes. */
export const DESIGN_IR_TRACKS_VERSION: 4;
export const DESIGN_IR_PLOTS_VERSION: 5;
export const DESIGN_IR_VECTOR_ASSET_VERSION: 6;
export const DESIGN_IR_LATEST_VERSION: 6;
/** Every version this build reads. */
export const DESIGN_IR_VERSIONS: readonly [1, 2, 3, 4, 5, 6];
export const SUPPORTED_DESIGN_IR_VERSIONS: typeof DESIGN_IR_VERSIONS;
export function findVectorAssetField(root: unknown, path?: string): { path: string; field: string } | null;
export function requiredDesignIRVersion(root: unknown): 1 | 2 | 3 | 4 | 5 | 6;
export function designIRVersionProblem(document: { schemaVersion: unknown; root: unknown }): string | null;
export const AUTHORED_OVERLAY_VERSION: 1;
export const REIMPORT_REPORT_VERSION: 1;
export const COMPILER_NAME: '@vellum/design-ir';
export const COMPILER_VERSION: string;
export const FIGMA_PLUGIN_FORMAT: '2026.05-figma-plugin-v1';
export const FIGMA_PLUGIN_PARSER_VERSION: '0.1.0';
export const FIGMA_PLUGIN_COMPAT_SCHEMA_VERSION: '0.3';
export function normalizeSha256ContentHash(value: string, path?: string): string;
export const SVG_ASSET_LIMITS: Readonly<{
    maxBytes: number;
    maxDepth: number;
    maxElements: number;
    maxAttributes: number;
    maxExpandedNodes: number;
    maxExpandedGeometry: number;
    maxNumber: number;
    maxPathDataBytes: number;
    maxPathCommands: number;
    maxPathValues: number;
    maxCompiledOps: number;
    maxCompiledDepth: number;
    maxMatrixEntry: number;
    maxExpandedDepth: number;
    maxTotalPathDataBytes: number;
    maxSubtreeDepth: number;
    maxDashes: number;
    maxDashSegments: number;
    maxGradientStops: number;
    maxSourceIdBytes: number;
    maxNodeBudget: number;
}>;
export const DEFAULT_SVG_NODE_BUDGET: number;
export const DEFAULT_SVG_PATH_DATA_BUDGET: number;
export class SvgAssetRefusal extends TypeError {
    readonly reason: string;
}
export interface SvgAssetOptions {
    /** The source identity of the asset's root; nodes take identities under it. */
    sourceId?: string;
    /** The DesignIR source key, which a mask reference needs; `svgAssetToDesignIR` supplies it. */
    sourceKey?: string;
    /** Nodes the canonical subtree may hold before the asset is compiled. */
    nodeBudget?: number;
    /** Bytes of path data the subtree may hold before the asset is compiled. */
    pathDataBudget?: number;
    width?: number;
    height?: number;
    /** Opaque `#rrggbb` colours to bind to design tokens in the subtree. */
    colorTokens?: Record<string, string>;
}
export interface SvgAssetImport {
    mode: 'subtree' | 'compiled';
    root: SourceNode;
    diagnostics: DesignDiagnostic[];
    /** Always empty: the importer does not rasterize. */
    assets: [];
}
export function importSvgAsset(svg: string, options?: SvgAssetOptions): SvgAssetImport;
export function svgAssetToDesignIR(
    svg: string,
    options: SvgAssetOptions & { source: ImportSourceModel['source']; tokens?: ImportSourceModel['tokens'] },
): { mode: SvgAssetImport['mode']; document: DesignIR };

export type JsonPrimitive = null | boolean | number | string;
export type JsonValue = JsonPrimitive | JsonValue[] | { [key: string]: JsonValue };
export type ConversionDisposition =
    | 'portable'
    | 'lowered'
    | 'rasterized'
    | 'web-only'
    | 'extension'
    | 'unsupported';
export type DiagnosticSeverity = 'info' | 'warning' | 'error';
export type IdentityStrategy = 'provider' | 'semantic' | 'structural';

export interface DesignDiagnostic {
    code: string;
    disposition: ConversionDisposition;
    message: string;
    path: string;
    severity: DiagnosticSeverity;
    property?: string;
    remediation?: JsonValue;
    sourceLocation?: JsonValue;
    detail?: JsonValue;
}

export interface DesignIdentity {
    strategy: IdentityStrategy;
    sourceId?: string;
    semanticId?: string;
    fingerprint?: string;
    ordinal?: number;
}

export type BlendModeTier1 =
    | 'normal'
    | 'multiply'
    | 'screen'
    | 'overlay'
    | 'darken'
    | 'lighten'
    | 'difference'
    | 'exclusion'
    | 'source_over'
    | 'destination_in'
    | 'destination_out';
export type BlendModeTier2 =
    | 'hue'
    | 'saturation'
    | 'color'
    | 'luminosity'
    | 'color_dodge'
    | 'color_burn'
    | 'hard_light'
    | 'soft_light'
    | 'clear'
    | 'source'
    | 'destination'
    | 'source_in'
    | 'source_out'
    | 'source_atop'
    | 'destination_over'
    | 'destination_atop'
    | 'xor'
    | 'plus';
export type BlendMode = BlendModeTier1 | BlendModeTier2;
export type MaskMode = 'alpha' | 'luminance';

export const BLEND_MODES_TIER_1: readonly BlendModeTier1[];
export const BLEND_MODES_TIER_2: readonly BlendModeTier2[];
export const BLEND_MODES: readonly BlendMode[];
export const MASK_MODES: readonly MaskMode[];
export function blendModeTier(mode: string): 0 | 1 | 2;

/** Mirrors the renderer's scene node: opacity, blend mode, isolation and masking. */
export interface NodeCompositing {
    /** From 0 to 1; absent means 1. */
    opacity?: number;
    /** Absent means `normal`. */
    blendMode?: BlendMode;
    isolate?: boolean;
    /** Makes the node a mask for its siblings. */
    mask?: MaskMode;
    /** The identity of the sibling mask node that applies to this node. */
    maskRef?: string;
}

export interface DesignNode {
    id: string;
    identity: DesignIdentity;
    kind: string;
    name?: string;
    role?: string;
    text?: string;
    properties: Record<string, JsonValue>;
    extensions?: Record<string, JsonValue>;
    /** Present only in a version 4 or later document. */
    tracks?: AnimationTrack[];
    /** Present in version 2 or later, and only for non-default values. */
    compositing?: NodeCompositing;
    material?: MaterialReference;
    /** Present only in a version 5 or later document. */
    plot?: PlotBinding;
    children: DesignNode[];
}

/**
 * A plot of a value-feed channel: the channel and how to draw it. Samples
 * arrive at run time, so a document carries none. Colours are `#RRGGBB` or
 * `#RRGGBBAA`.
 */
export interface PlotBinding {
    style: 'line' | 'area' | 'bar' | 'meter';
    channel: string;
    source?: 'scalar' | 'meter' | 'vector';
    slots?: number;
    history?: 'scroll' | 'sweep';
    orientation?: 'vertical' | 'horizontal';
    audioChannel?: number;
    min?: number;
    max?: number;
    baseline?: number;
    lineWidth?: number;
    barGap?: number;
    peakWidth?: number;
    lineColor?: string;
    fillColor?: string;
    peakColor?: string;
}

/** A property an animation track can drive. */
export type AnimatedProperty =
    | 'opacity' | 'translateX' | 'translateY' | 'scaleX' | 'scaleY' | 'rotation'
    | 'fill' | 'strokeColor' | 'shadowColor' | 'gradientStopColor' | 'textRunColor';

export type Easing =
    | 'linear' | 'ease' | 'ease-in' | 'ease-out' | 'ease-in-out'
    | { type: 'cubicBezier'; x1: number; y1: number; x2: number; y2: number }
    | { type: 'steps'; steps: number; position?: 'start' | 'end' | 'none' | 'both' }
    | { type: 'spring'; stiffness?: number; damping?: number; mass?: number; velocity?: number };

/** One keyframe: seconds of the host clock, a number or a #rrggbb[aa] colour. */
export interface AnimationKeyframe {
    time: number;
    value: number | string;
    easing?: Easing;
}

/**
 * A keyframed animation of one property of its node. `index` names the
 * shadow, gradient or text run and `stop` the gradient stop it addresses.
 */
export interface AnimationTrack {
    property: AnimatedProperty;
    index?: number;
    stop?: number;
    keyframes: AnimationKeyframe[];
}

/** A material value: a number, two numbers, or a straight RGBA colour. */
export type MaterialValue =
    | number
    | [number, number]
    | { red: number; green: number; blue: number; alpha: number };

/**
 * A registered material named by id with values for its uniforms. The
 * uniforms' types, ranges and defaults belong to the material's registration.
 */
export interface MaterialReference {
    id: string;
    values: Record<string, MaterialValue>;
}

export interface DesignSource {
    key: string;
    namespace: string;
    adapter: string;
    adapterVersion: string;
    formatVersion: string;
    revision: string;
    snapshotHash?: string;
    sourceUri?: string;
    providerFileKey?: string;
    providerNodeId?: string;
    provenance?: JsonValue;
}

export interface DesignToken {
    $type: string;
    $value: JsonValue;
    $description?: string;
    sourcePath: string;
}

export interface DesignIR {
    $schema: typeof DESIGN_IR_SCHEMA;
    /**
     * The oldest version carrying every field the document uses: 6 when a
     * node uses vector asset fields, 5 when a node carries `plot`, 4 when a
     * node carries animation tracks, 3 when a node carries `material`, 2
     * when a node carries `compositing`, otherwise 1.
     */
    schemaVersion: 1 | 2 | 3 | 4 | 5 | 6;
    compiler: { name: string; version: string };
    source: DesignSource;
    root: DesignNode;
    tokens: Record<string, DesignToken>;
    assets: Array<{
        id: string;
        contentHash?: string;
        mimeType?: string;
        uri?: string;
        height?: number;
        width?: number;
        provenance?: JsonValue;
    }>;
    diagnostics: DesignDiagnostic[];
    lossReport: {
        byDisposition: Record<ConversionDisposition, number>;
        bySeverity: Record<DiagnosticSeverity, number>;
        lossCount: number;
        losses: DesignDiagnostic[];
        totalDiagnostics: number;
    };
}

export interface SourceNode {
    kind?: string;
    sourceId?: string;
    semanticId?: string;
    name?: string;
    role?: string;
    text?: string;
    properties?: Record<string, JsonValue>;
    extensions?: Record<string, JsonValue>;
    tracks?: AnimationTrack[];
    compositing?: NodeCompositing;
    material?: MaterialReference;
    losses?: Array<Partial<DesignDiagnostic> & Pick<DesignDiagnostic, 'code' | 'message'>>;
    children?: SourceNode[];
    [adapterField: string]: unknown;
}

export interface ImportSourceModel {
    source: DesignSource;
    root: SourceNode;
    tokens?: Record<string, unknown>;
    assets?: DesignIR['assets'];
    diagnostics?: DesignDiagnostic[];
}

export interface AuthoredBinding {
    nodeId: string;
    event: string;
    action: string;
    [developerMetadata: string]: JsonValue;
}

export interface AuthoredOverride {
    nodeId: string;
    path: `properties.${string}`;
    value: JsonValue;
}

export interface AuthoredOverlay {
    $schema: typeof AUTHORED_OVERLAY_SCHEMA;
    schemaVersion: 1;
    sourceKey: string;
    aliases: Record<string, string>;
    bindings: AuthoredBinding[];
    overrides: AuthoredOverride[];
    semanticTokens: Record<string, JsonValue>;
    themeOverrides: Record<string, JsonValue>;
}

export interface ReimportConflict {
    code: string;
    kind: string;
    message: string;
    nodeId?: string;
    path?: string;
    [detail: string]: unknown;
}

export interface ReimportReport {
    $schema: typeof REIMPORT_REPORT_SCHEMA;
    schemaVersion: 1;
    accepted: boolean;
    sourceKey: string;
    previousRevision: string;
    nextRevision: string;
    authoredOverlay: {
        canonicalFingerprint: string;
        preservedByteForByte: true;
    };
    changes: Record<string, unknown>;
    aliasesApplied: unknown[];
    conflicts: ReimportConflict[];
    heuristicCandidates: unknown[];
    summary: Record<string, number>;
}

export interface OverlayApplication {
    aliasesApplied: unknown[];
    appliedOverrides: unknown[];
    conflicts: ReimportConflict[];
    materialized: DesignIR;
    resolvedBindings: Array<AuthoredBinding & {
        originalNodeId: string;
        resolvedNodeId: string;
    }>;
    tokenLayers: TokenLayers;
}

export interface TokenLayers {
    diagnostics: DesignDiagnostic[];
    primitive: Record<string, JsonValue>;
    semantic: Record<string, JsonValue>;
    theme: Record<string, JsonValue>;
}

export const DISPOSITIONS: readonly ConversionDisposition[];
export const SEVERITIES: readonly DiagnosticSeverity[];
export function canonicalize<T>(value: T): T;
export function stableStringify(value: unknown, options?: { space?: number; newline?: boolean }): string;
export function fnv1a32(value: unknown): string;
export function jsonEqual(left: unknown, right: unknown): boolean;
export function deepClone<T>(value: T): T;
export function assertSourceKey(value: string, field?: string): string;
export function encodeIdentitySegment(value: unknown): string;
export function namespacedIdentity(sourceKey: string, localIdentity: unknown): string;
export function identitySetFingerprint(root: DesignNode): string;
export function indexTree(root: DesignNode): {
    index: Map<string, { node: DesignNode; parentId: string | null; childIndex: number; path: string }>;
    duplicateIds: string[];
};
export function normalizeDiagnostic(value: unknown, fallbackPath?: string): DesignDiagnostic;
export function buildLossReport(diagnostics: DesignDiagnostic[]): DesignIR['lossReport'];
export function normalizeTokens(rawTokens: unknown, sourceKey: string): Record<string, DesignToken>;
export function resolveTokenLayers(document: DesignIR, overlay?: Partial<AuthoredOverlay>): TokenLayers;
export function diffTokens(previous: DesignIR['tokens'], next: DesignIR['tokens']): unknown[];
export function pulpV1ToDesignIR(value: unknown, options?: { sourceKey?: string; compilerVersion?: string; schemaVersion?: 1 | 2 | 3 | 4 | 5 | 6 }): DesignIR;
export const adaptPulpV1: typeof pulpV1ToDesignIR;
export function classifyTokenTweak(anchorId: string, propertyPath: string): { group: string; name: string; field: string } | null;
export function lockTokenInDesignMd(
    markdown: string,
    targetOrAnchor: string | { group: string; name: string; field?: string },
    propertyPathOrValue: string,
    maybeValue?: string,
): { ok: boolean; error: string; updatedMarkdown: string; previousValue: string; line: number };
export function normalizeImport(
    input: ImportSourceModel,
    options?: { compilerVersion?: string; schemaVersion?: 1 | 2 | 3 | 4 | 5 | 6 },
): DesignIR;
export function decodeFigmaPluginExport(
    input: unknown,
    options: { sourceKey: string; sourceHash: string; revision?: string },
): ImportSourceModel;
export function assertNoDuplicateIdentities(document: DesignIR): void;
export function emptyAuthoredOverlay(sourceKey: string): AuthoredOverlay;
export function applyAuthoredOverlay(document: DesignIR, overlay: AuthoredOverlay): OverlayApplication;
export function resolveReference(
    nodeId: string,
    index: Map<string, unknown>,
    aliases: Record<string, string>,
): { ok: boolean; nodeId?: string; aliasPath: Array<{ from: string; to: string }>; reason?: string };
export function reimportDesign(
    previous: DesignIR,
    next: DesignIR,
    overlay: AuthoredOverlay,
    options?: { requireNoNewLosses?: boolean },
): {
    accepted: boolean;
    materialized: DesignIR;
    report: ReimportReport;
    resolvedBindings: OverlayApplication['resolvedBindings'];
    tokenLayers: TokenLayers;
};
export function validateDesignIR(value: unknown, options?: { throwOnError?: boolean }): ValidationResult;
export function validateAuthoredOverlay(value: unknown, options?: { throwOnError?: boolean }): ValidationResult;
export function validateReimportReport(value: unknown, options?: { throwOnError?: boolean }): ValidationResult;
export function parseDesignIR(value: string | DesignIR): DesignIR;
export function parseAuthoredOverlay(value: string | AuthoredOverlay): AuthoredOverlay;
export function parseReimportReport(value: string | ReimportReport): ReimportReport;
export function summarizeDesignIR(document: DesignIR): Record<string, unknown>;

export interface ValidationResult {
    valid: boolean;
    issues: Array<{ code: string; message: string; path: string }>;
}

export class DesignIRValidationError extends Error {
    issues: ValidationResult['issues'];
}
export class DesignIRConflictError extends Error {
    conflicts: ReimportConflict[];
}

export const AUDIO_CONTROL_MAP_SCHEMA: 'https://vellum.dev/schemas/audio-control-map/v1';
export const AUDIO_CONTROL_MAP_VERSION: 1;
export type AudioControlRole = 'knob' | 'button' | 'toggle' | 'meter' | 'picker';
export type AudioInputKind = 'main' | 'sidechain' | 'physical-input' | 'project-track' | 'project-bus';
export interface AudioControlRange { min: number; max: number; step: number; }
export interface AudioControlLfo { rateMin: number; rateMax: number; depthMin: number; depthMax: number; }
export interface AudioControl {
  id: string;
  role: AudioControlRole;
  parameterId?: string;
  range?: AudioControlRange;
  lfo?: AudioControlLfo;
}
export interface AudioInput { id: string; label: string; kind: AudioInputKind; channels?: number; }
export interface AudioControlMap {
  $schema: typeof AUDIO_CONTROL_MAP_SCHEMA;
  schemaVersion: typeof AUDIO_CONTROL_MAP_VERSION;
  controls: AudioControl[];
  audioInputs: AudioInput[];
}
/** Validate an audio control map strictly; returns a copy of only the validated fields, or throws a TypeError. */
export function validateAudioControlMap(value: unknown): AudioControlMap;
