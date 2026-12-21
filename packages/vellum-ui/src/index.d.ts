export type VellumScalar = string | number | boolean;
export type JsonValue = null | VellumScalar | JsonValue[] | { [key: string]: JsonValue };
export type CapabilityDeclaration =
    | 'denied'
    | 'unsupported'
    | 'v1'
    | 'user-selected-text-v1'
    | 'text-v1'
    | 'external-v1'
    | 'state-v1';
export type BlendMode =
    | 'normal'
    | 'multiply'
    | 'screen'
    | 'overlay'
    | 'darken'
    | 'lighten'
    | 'difference'
    | 'exclusion'
    | 'source_over'
    | 'source-over'
    | 'destination_in'
    | 'destination-in'
    | 'destination_out'
    | 'destination-out'
    | 'hue'
    | 'saturation'
    | 'color'
    | 'luminosity'
    | 'color_dodge'
    | 'color-dodge'
    | 'color_burn'
    | 'color-burn'
    | 'hard_light'
    | 'hard-light'
    | 'soft_light'
    | 'soft-light'
    | 'clear'
    | 'source'
    | 'destination'
    | 'source_in'
    | 'source-in'
    | 'source_out'
    | 'source-out'
    | 'source_atop'
    | 'source-atop'
    | 'destination_over'
    | 'destination-over'
    | 'destination_atop'
    | 'destination-atop'
    | 'xor'
    | 'plus';

export interface ServiceCapabilities {
    commands?: 'v1' | 'denied' | 'unsupported';
    files?: 'user-selected-text-v1' | 'denied' | 'unsupported';
    clipboard?: 'text-v1' | 'denied' | 'unsupported';
    open_url?: 'external-v1' | 'denied' | 'unsupported';
    persistence?: 'state-v1' | 'denied' | 'unsupported';
}
export interface ServiceRequest {
    protocol: 'vellum.services.v1';
    kind: 'request';
    id: string;
    service: 'commands' | 'files' | 'clipboard' | 'open_url' | 'persistence';
    operation: string;
    arguments: Record<string, JsonValue>;
}
export type ServiceResponse =
    | { protocol: 'vellum.services.v1'; kind: 'response'; id: string; ok: true; value: JsonValue }
    | { protocol: 'vellum.services.v1'; kind: 'response'; id: string; ok: false;
        error: { code: string; message: string } };
export type ServiceProvider = (
    request: ServiceRequest,
) => ServiceResponse | Promise<ServiceResponse>;
export interface Services {
    commands: { execute(command: string, arguments_?: Record<string, JsonValue>): Promise<JsonValue> };
    files: { selectText(options?: Record<string, JsonValue>): Promise<JsonValue> };
    clipboard: { readText(): Promise<JsonValue>; writeText(text: string): Promise<JsonValue> };
    openUrl(url: string): Promise<JsonValue>;
    persistence: { loadState(): Promise<JsonValue>; saveState(state: JsonValue): Promise<JsonValue> };
}
export declare function createServices(
    provider: ServiceProvider,
    capabilities?: ServiceCapabilities,
): Services;
export declare const serviceCapabilities: Readonly<{
    commands: 'v1';
    files: 'user-selected-text-v1';
    clipboard: 'text-v1';
    open_url: 'external-v1';
    persistence: 'state-v1';
}>;
export declare function installServiceHost(
    provider: ServiceProvider,
    capabilities?: ServiceCapabilities,
): () => void;
export declare const services: Readonly<{
    commands: Readonly<{
        define(definitions: readonly {
            id: string;
            title: string;
            shortcut?: string;
        }[]): void;
        execute(command: string, arguments_?: Record<string, JsonValue>): Promise<JsonValue>;
        has(command: string): boolean;
        definitions(): readonly {
            id: string;
            title: string;
            shortcut?: string;
        }[];
    }>;
    files: Readonly<{
        openText(options?: Record<string, JsonValue>): Promise<JsonValue>;
        selectText(options?: Record<string, JsonValue>): Promise<JsonValue>;
    }>;
    clipboard: Readonly<{
        readText(): Promise<JsonValue>;
        writeText(text: string): Promise<JsonValue>;
    }>;
    urls: Readonly<{ openExternal(url: string): Promise<JsonValue> }>;
    persistence: Readonly<{
        loadState(): Promise<JsonValue>;
        saveState(state: JsonValue): Promise<JsonValue>;
    }>;
}>;

/**
 * A gradient paint. Positions and radii are fractions of the painted box.
 * Linear and conic angles follow CSS: 0 points up and angles run clockwise.
 * `radiusX` and `radiusY` shape a radial ellipse (0 means half the box);
 * `startRadius` and `endRadius` size the two-circle form's circles as
 * fractions of the box's shorter side (0 means 0), centred on the focal point
 * and the centre. `colorSpace` is the space the stops are written in and
 * `interpolation` the space they blend in. `repeatLength` applies to linear
 * gradients only, `angle` to linear and conic ones, `centerX`/`centerY` to
 * every kind but linear, and `focalX`/`focalY` to two-circle-radial ones; a
 * field set on a kind it does not apply to is refused.
 */
export interface LinearGradientStyle {
    kind?: 'linear' | 'radial' | 'two-circle-radial' | 'conic';
    angle?: number;
    repeating?: boolean;
    repeatLength?: number;
    spread?: 'pad' | 'repeat' | 'reflect';
    interpolation?: 'srgb' | 'linear-srgb' | 'oklab';
    colorSpace?: 'srgb' | 'linear-srgb' | 'display-p3';
    centerX?: number;
    centerY?: number;
    radiusX?: number;
    radiusY?: number;
    focalX?: number;
    focalY?: number;
    startRadius?: number;
    endRadius?: number;
    stops: Array<{ position: number; color: string }>;
}
export interface BoxShadowStyle {
    inset?: boolean;
    offsetX?: number;
    offsetY?: number;
    blurRadius?: number;
    spreadRadius?: number;
    color: string;
}
export interface DropShadowStyle {
    color: string;
    offsetX?: number;
    offsetY?: number;
    sigma?: number;
}
export interface Style {
    [property: string]: VellumScalar | LinearGradientStyle | readonly LinearGradientStyle[] | BoxShadowStyle | DropShadowStyle | undefined;
    x?: number;
    y?: number;
    width?: number;
    height?: number;
    padding?: number;
    gap?: number;
    borderRadius?: number;
    borderTopWidth?: number;
    borderRightWidth?: number;
    borderBottomWidth?: number;
    borderLeftWidth?: number;
    borderTopColor?: string;
    borderRightColor?: string;
    borderBottomColor?: string;
    borderLeftColor?: string;
    borderTopLeftRadius?: number;
    borderTopRightRadius?: number;
    borderBottomRightRadius?: number;
    borderBottomLeftRadius?: number;
    /** Group opacity in [0, 1]; values outside are clamped. */
    opacity?: number;
    /** CSS transform functions, pivoting about the box centre. */
    transform?: string;
    /**
     * Anything but `visible` clips the subtree to the border box and its radii;
     * the node's own background and shadow stay whole. Nothing scrolls.
     */
    overflow?: 'visible' | 'hidden' | 'clip' | 'auto' | 'scroll';
    /** SVG path data in the box's coordinates; clips the node and subtree, replacing `overflow`. */
    clipPath?: string;
    /**
     * Makes the node a mask for its siblings instead of drawing it. It still takes
     * its place in the parent's layout, so position it over the content it masks.
     */
    maskMode?: 'alpha' | 'luminance';
    /** `isolate` composites the node and its subtree as one group. */
    isolation?: 'auto' | 'isolate';
    /**
     * Blends the node and its subtree with what lies beneath it. The CSS spelling
     * (`color-dodge`) and the underscore spelling are the same mode. Tier 2 modes
     * may be drawn as `normal` with a warning on a renderer that lacks them.
     */
    mixBlendMode?: BlendMode;
    backgroundColor?: string;
    color?: string;
    direction?: 'horizontal' | 'vertical';
    fontFamily?: string;
    fontWeight?: number;
    fontSize?: number;
    letterSpacing?: number;
    textDecoration?: string;
    backgroundLinearGradient?: LinearGradientStyle;
    /** Background gradient layers in paint order, from back to front. */
    backgroundGradients?: readonly LinearGradientStyle[];
    backgroundGradient?: LinearGradientStyle;
    boxShadow?: BoxShadowStyle;
    dropShadow?: DropShadowStyle;
}

export type EventPayload = JsonValue;
export interface KeyboardEventPayload {
    key: string;
    source: 'keyboard';
    repeat: boolean;
}
export interface PointerEventPayload {
    pointerType: 'mouse';
    x: number;
    y: number;
    startX: number;
    startY: number;
    deltaX: number;
    deltaY: number;
    over: boolean;
    shift: boolean;
    control: boolean;
    alt: boolean;
    meta: boolean;
}
export type EventHandler = string | ((payload: EventPayload) => void);
export type KeyboardEventHandler = string | ((payload: KeyboardEventPayload) => void);
export type PointerEventHandler = string | ((payload: PointerEventPayload) => void);

export interface TokenReceipt {
    path: string;
    layer: string;
    value: string;
}
export interface TokenRefs {
    backgroundColor?: TokenReceipt | undefined;
    color?: TokenReceipt | undefined;
    boxShadow?: TokenReceipt | undefined;
    fill?: TokenReceipt | undefined;
    stroke?: TokenReceipt | undefined;
    [stop: `backgroundLinearGradient.stops.${number}` | `fill.stops.${number}`]:
        TokenReceipt | undefined;
}
export interface TokenLayers {
    semantic?: Record<string, string> | undefined;
    theme?: Record<string, string> | undefined;
}
export interface ElementProps {
    id?: string | undefined;
    style?: Style | undefined;
    tokenRefs?: TokenRefs | undefined;
    text?: string | undefined;
    source?: string | undefined;
    accessibilityLabel?: string | undefined;
    /** Identity in the source design, such as `figma:<node id>`. */
    anchor?: string | undefined;
    sourceLocation?: { file: string; line?: number | undefined; column?: number | undefined } | undefined;
    accessibilityValue?: string | undefined;
    accessibilityRole?: 'button' | 'group' | 'image' | 'list' | 'text' | 'text-field' | undefined;
    accessibilityState?: {
        disabled?: boolean | undefined;
        selected?: boolean | undefined;
        checked?: boolean | 'mixed' | undefined;
        expanded?: boolean | undefined;
    } | undefined;
    scroll?: 'horizontal' | 'vertical' | undefined;
    onPress?: PointerEventHandler | undefined;
    onChange?: EventHandler | undefined;
    onSubmit?: EventHandler | undefined;
    onKeyDown?: KeyboardEventHandler | undefined;
    onKeyUp?: KeyboardEventHandler | undefined;
    onDrag?: PointerEventHandler | undefined;
    onRelease?: PointerEventHandler | undefined;
    onCancel?: PointerEventHandler | undefined;
    onSelectionChange?: EventHandler | undefined;
    onCompositionStart?: EventHandler | undefined;
    onCompositionUpdate?: EventHandler | undefined;
    onCompositionEnd?: EventHandler | undefined;
    children?: unknown | undefined;
    key?: string | number | undefined;
}

export interface TextInputProps extends Omit<ElementProps, 'children' | 'text' | 'source'> {
    id: string;
    value: string;
    placeholder?: string | undefined;
    /** Ordered offsets in UTF-16 code units, matching JS String and platform text APIs. */
    selection?: { start: number; end: number } | undefined;
    onChange: EventHandler;
    children?: never | undefined;
}

export interface VellumElement<Props = ElementProps> {
    readonly type: string | symbol | Component<Props>;
    readonly props: Readonly<Props>;
}

export type Component<Props = ElementProps> = ((properties: Props) => VellumElement) & {
    displayName?: string;
    vellumId?: string;
};

export declare const Fragment: Component<{ children?: unknown }>;
export declare function jsx<Props>(
    type: Component<Props>,
    properties?: Props,
    key?: string | number,
): VellumElement;
export declare function jsx(
    type: string | symbol,
    properties?: ElementProps,
    key?: string | number,
): VellumElement;
export declare const jsxs: typeof jsx;

export declare const View: Component;
export declare const Stack: Component;
export declare const Text: Component;
export type TextRunStyle = Style & { dropShadow?: never };
export interface TextRunProps {
    style?: TextRunStyle | undefined;
    tokenRefs?: Pick<TokenRefs, 'color'> | undefined;
    text?: string | undefined;
    children?: string | number | readonly (string | number)[] | undefined;
    key?: string | number | undefined;
}
export declare const TextRun: Component<TextRunProps>;
export declare const TextInput: Component<TextInputProps>;
export declare const Button: Component;
/**
 * An image. A `source` that is a SHA-256 content hash (64 hex digits,
 * optionally prefixed `sha256:`) names an asset the host supplies; any other
 * source keeps only the box and reports the loss.
 */
export interface ImageProps extends ElementProps {
    fit?: 'fill' | 'contain' | 'cover' | 'none';
    sampling?: 'nearest' | 'linear';
    /** The part of the image to draw, in image pixels. */
    sourceRect?: { x: number; y: number; width: number; height: number };
}
export declare const Image: Component<ImageProps>;
export declare const Canvas: Component;

/** A retained vector path. Paint follows SVG: fill defaults to black, stroke to none. */
export interface PathProps extends Omit<ElementProps, 'children' | 'text' | 'source'> {
    /** SVG path data, parsed once when the tree is materialized. */
    d: string;
    fillRule?: 'nonzero' | 'evenodd';
    fill?: string | LinearGradientStyle;
    stroke?: string | LinearGradientStyle;
    strokeWidth?: number;
    strokeLineJoin?: 'miter' | 'round' | 'bevel';
    strokeLineCap?: 'butt' | 'round' | 'square';
    strokeMiterLimit?: number;
    strokeDasharray?: readonly number[];
    strokeDashoffset?: number;
    children?: never;
}
export declare const Path: Component<PathProps>;

/** A paint of a compiled vector asset: a hex colour, none, or a gradient in its own space. */
export type VectorPaint = string | {
    gradient: LinearGradientStyle;
    /** Maps the gradient's unit box into the operation's coordinates. */
    transform?: readonly [number, number, number, number, number, number];
};
export type VectorOp =
    | {
        op: 'group';
        transform?: readonly [number, number, number, number, number, number];
        opacity?: number;
        clip?: { d: string; rule?: 'nonzero' | 'evenodd' };
    }
    | { op: 'end' }
    | {
        op: 'path';
        d: string;
        fillRule?: 'nonzero' | 'evenodd';
        transform?: readonly [number, number, number, number, number, number];
        fill?: VectorPaint;
        stroke?: VectorPaint;
        strokeWidth?: number;
        strokeLineJoin?: 'miter' | 'round' | 'bevel';
        strokeLineCap?: 'butt' | 'round' | 'square';
        strokeMiterLimit?: number;
        strokeDasharray?: readonly number[];
        strokeDashoffset?: number;
    };
/** A compiled vector asset, drawn by one node with its view box stretched onto the box. */
export interface VectorAsset {
    contentHash: string;
    viewBox: readonly [number, number, number, number];
    ops: readonly VectorOp[];
}
export interface VectorProps extends Omit<ElementProps, 'children' | 'text' | 'source'> {
    asset: VectorAsset;
    children?: never;
}
export declare const Vector: Component<VectorProps>;
/**
 * A plot of a value-feed channel. The host feeds its samples at run time;
 * colours are hex strings and the box's backgroundColor paints behind it.
 */
export interface PlotProps extends Omit<ElementProps, 'children' | 'text' | 'source'> {
    plot: 'line' | 'area' | 'bar' | 'meter';
    /** The verbatim name of the channel. */
    channel: string;
    source?: 'scalar' | 'meter' | 'vector';
    /** Slots across the box; required unless the plot is a meter. */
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
    children?: never;
}
export declare const Plot: Component<PlotProps>;

export interface CustomComponentProps extends ElementProps {
    component: string;
    properties?: Record<string, JsonValue>;
    fallback?: unknown;
}
export declare function CustomComponent(properties: CustomComponentProps): VellumElement;

export interface DesignNode {
    id: string;
    kind: string;
    name?: string;
    text?: string;
    properties: Record<string, JsonValue>;
    children: DesignNode[];
}
export interface DesignDocument {
    source?: { key?: string; namespace?: string; revision?: string };
    root: DesignNode;
    tokens?: Record<string, { $value?: JsonValue }>;
}
export interface DesignBinding {
    action: string;
    event: 'press' | 'drag' | 'release' | 'cancel' | 'change' | 'submit' | 'keyDown' | 'keyUp';
    resolvedNodeId: string;
}
export interface DesignBindingsDocument {
    schema: 'vellum.generated-bindings.v1';
    bindings: DesignBinding[];
    revision: string;
    sourceKey: string;
}
export interface DesignProps {
    document: DesignDocument;
    actions?: Record<string, EventHandler>;
    bindings?: DesignBindingsDocument | null;
    viewport?: MaterializeDesignOptions['viewport'];
    tokenLayers?: TokenLayers | undefined;
}
export declare function Design(properties: DesignProps): VellumElement;

export interface AppOptions<Model extends JsonValue = JsonValue> {
    id?: string;
    stateVersion?: string;
    initialState?: Model;
    actions?: Record<string, (model: Model, payload: EventPayload) => Model | void>;
    render(model: Model): VellumElement;
}

declare const vellumAppBrand: unique symbol;
export interface VellumApp<Model extends JsonValue = JsonValue> {
    readonly [vellumAppBrand]: Model;
}
export declare function createApp<Model extends JsonValue = JsonValue>(
    options: AppOptions<Model> | (() => VellumElement),
): VellumApp<Model>;
export interface VellumBridge {
    readonly protocol: 'vellum.authoring-host.v1';
    readonly hostProtocol: 'vellum.authoring-host.v2';
    renderJSON(): string;
    dispatchJSON(requestJSON: string): string;
    snapshotStateJSON(): string;
    snapshotModelJSON(): string;
    restoreStateJSON(snapshotJSON: string): string;
    pumpJSON(): string;
    isDirty(): boolean;
    hasCommand(command: string): boolean;
    /**
     * Runs the handler a mounted component bound to a defined command with
     * `useCommand`, and renders. Returns the JSON envelope
     * `{protocol, command, invocations, changed, tree}`, where `changed` says
     * whether the rendered tree differs from the one before; throws when the command is
     * not defined or has no handler.
     */
    invokeCommand(command: string, arguments_?: Record<string, JsonValue>): string;
}
export type WidenScalar<Value> = Value extends string ? string
    : Value extends number ? number
        : Value extends boolean ? boolean
            : Value;
export declare function mount(
    application: VellumApp | AppOptions | (() => VellumElement),
): VellumBridge;
export declare function useState<Value extends JsonValue>(
    initialValue: Value | (() => Value),
): [
    WidenScalar<Value>,
    (next: WidenScalar<Value> | ((previous: WidenScalar<Value>) => WidenScalar<Value>)) => void,
];
/**
 * Binds the handler a command defined with `services.commands.define` runs
 * while this component is mounted. The host invokes it inside a dispatch, so
 * state the handler sets is rendered.
 */
export declare function useCommand(
    command: string,
    handler: (arguments_: Record<string, JsonValue>) => void,
): void;
export declare function useMemo<Value>(
    factory: () => Value,
    dependencies: readonly unknown[],
): Value;
export declare function useEffect(
    effect: () => void | (() => void),
    dependencies?: readonly unknown[],
): void;

export interface MaterializedDesignNode {
    id: string;
    kind: 'view' | 'text' | 'text-run' | 'button' | 'image' | 'canvas' | 'path';
    name?: string;
    text?: string;
    properties?: Record<string, JsonValue>;
    children: MaterializedDesignNode[];
}
export interface MaterializedDesignDocument {
    root: MaterializedDesignNode;
    tokens?: Record<string, { $type?: string; $value: JsonValue }>;
}
export interface MaterializeDesignOptions {
    tokenLayers?: TokenLayers | undefined;
    viewport?: { width?: number; height?: number; padding?: number };
    actions?: Record<string, Partial<Record<
        DesignBinding['event'],
        EventHandler
    >>>;
}
export declare function materializeDesign(
    document: MaterializedDesignDocument,
    options?: MaterializeDesignOptions,
): VellumElement;

declare global {
    namespace JSX {
        interface Element extends VellumElement {}
        type ElementType = keyof IntrinsicElements | Component<any> | typeof Fragment;
        interface ElementChildrenAttribute {
            children: {};
        }
        interface IntrinsicAttributes {
            key?: string | number | undefined;
        }
        interface IntrinsicElements {
            view: ElementProps;
            stack: ElementProps;
            text: ElementProps;
            'text-input': TextInputProps & { primitiveVersion: 1 };
            button: ElementProps;
            image: ElementProps;
            canvas: ElementProps;
            custom: CustomComponentProps;
        }
    }
}
