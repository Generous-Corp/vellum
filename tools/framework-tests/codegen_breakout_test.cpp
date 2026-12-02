// Document text cannot break out of generated code.
//
// Names, IDs, text, colors, paths, numbers-as-text and token names all come
// from the design document. Every emitter (baked C++, SwiftUI, and both
// JavaScript modes) writes them into comments, string literals and numeric
// operands. This test fills every string a design can carry with hostile
// payloads (newline, carriage return and U+2028 line breaks, a block-comment
// close, a trailing backslash, and quote and numeric breakouts that call
// `injected()`) and checks the generated code three ways:
//   - no generated line starts with injected code;
//   - the comments that carry document text hold it encoded;
//   - each output still parses, and the injected call never runs: the
//     JavaScript is executed by node in a sandbox that records any call to
//     `injected`, the C++ is compiled with -fsyntax-only (an injected
//     `injected()` is an undeclared name), and the Swift is parsed by
//     `swiftc -parse`. The build names each tool in CODEGEN_NODE,
//     CODEGEN_CXX (with CODEGEN_CXX_ARGS) and CODEGEN_SWIFTC; a tool it
//     could not find is skipped with a message.

#include "framework_test.hpp"

#include <vellum/view/design_codegen.hpp>
#include <vellum/view/design_ir.hpp>

#include <cerrno>
#include <clocale>
#include <cstdio>
#include <cmath>
#include <cstring>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <limits>
#include <optional>
#include <regex>
#include <stdexcept>
#include <sstream>
#include <string>
#include <string_view>
#include <vector>

#include <fcntl.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>

extern char** environ;

namespace {

using namespace vellum::view;
namespace fs = std::filesystem;

const std::vector<std::string>& payloads() {
    static const std::vector<std::string> list = {
        "x\nint injected = 1;//",
        "x\rint injected = 1;//",
        "x\xE2\x80\xA8int injected = 1;//",
        "x\xE2\x80\xA9int injected = 1;//",
        "x*/\nint injected = 1;/*",
        "x\\",
        "x');injected();//",
        "x\");injected();//",
        "1);injected();//",
    };
    return list;
}

// A small valid SVG, inline, so faithful frames resolve and their comments
// are written.
std::string svg_data_uri() {
    return "data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22"
           "%20width%3D%2210%22%20height%3D%2210%22%3E%3Crect%20width%3D%2210%22"
           "%20height%3D%2210%22%2F%3E%3C%2Fsvg%3E";
}

// Attribute keys that move a node onto a different emitter branch (an SVG
// path, an image, a designed body, a sprite strip, a value readout). Each is
// set on a node of its own, so the branch it opens does not hide the others.
const std::vector<const char*>& branch_keys() {
    static const std::vector<const char*> keys = {"path_data", "asset_path", "designed_body",
                                                  "sprite_strip_frame_count", "control_value_of"};
    return keys;
}

// Every other attribute an emitter reads.
const std::vector<const char*>& attribute_keys() {
    static const std::vector<const char*> keys = {
        "label", "placeholder", "value", "title", "id", "class", "href", "src", "asset_ref",
        "binding", "param", "pulpParam", "pulpBind", "aria-label", "role", "data-param",
        "_layoutHeight", "_layoutWidth", "art_core_h", "art_core_w", "art_core_x", "art_core_y",
        "asset_bleed", "column_end", "row_end", "design_accent", "design_indicator",
        "design_track", "fader_body_includes_static_track", "fader_body_natural_h",
        "fader_ind_color", "fader_indicator_natural_h", "knob_ind_color",
        "knob_ind_outline_color", "margin_bottom", "margin_left", "margin_right", "margin_top",
        "png_natural_h", "png_natural_w", "pulpChoices", "pulpGridTemplateColumns",
        "pulpGridTemplateRows", "pulpHitTestable", "pulpRouteId", "shape_height", "shape_width",
        "skin_fill_color", "skin_fill_level", "skin_meter_background", "skin_meter_bar_ratio",
        "skin_meter_gradient", "skin_thumb_border_color", "skin_thumb_color",
        "skin_thumb_position", "skin_track_border_color", "skin_track_color", "skin_track_width",
        "stroke_color", "svg_fill_gradient", "svg_fill_rule", "svg_fill",
        "svg_preserve_aspect_ratio", "svg_stroke_gradient", "svg_stroke_width", "svg_stroke",
        "svg_viewbox", "units"};
    return keys;
}

// How much of a node is hostile: every field, or only the common paint and
// text fields (so a branch that one of the rarer fields opens does not hide
// the common sinks).
enum class Coverage { every_field, common_fields };

IRNode hostile_node(const std::string& type, const std::string& payload,
                    Coverage coverage = Coverage::every_field, const char* branch_key = nullptr) {
    static int anchors = 0;
    IRNode node;
    node.type = type;
    node.name = payload;
    node.stable_anchor_id = payload + std::to_string(++anchors);
    node.text_content = payload;
    node.audio_label = payload;
    node.has_audio_range = true;
    auto& s = node.style;
    s.border_width = 1.0f;
    s.width = 40.0f;
    s.height = 20.0f;
    if (coverage == Coverage::common_fields) {
        for (auto* field : {&s.background_color, &s.color, &s.border_color, &s.border_style,
                            &s.font_family, &s.text_align})
            *field = payload;
        for (const char* key : {"label", "binding", "param", "design_track", "design_accent",
                                "stroke_color", "skin_track_width", "skin_meter_bar_ratio",
                                "svg_stroke_width"})
            node.attributes[key] = payload;
    } else {
        for (auto* field : {&s.background_color, &s.background_gradient, &s.background_image,
                            &s.background_repeat, &s.background_position, &s.background_size,
                            &s.background_origin, &s.object_fit, &s.color, &s.mix_blend_mode,
                            &s.border, &s.border_color, &s.border_style, &s.border_top_color,
                            &s.border_right_color, &s.border_bottom_color, &s.border_left_color,
                            &s.filter, &s.backdrop_filter, &s.clip_path, &s.mask, &s.mask_image,
                            &s.mask_size, &s.font_family, &s.font_style, &s.text_align,
                            &s.vertical_align, &s.text_transform, &s.text_decoration,
                            &s.white_space, &s.text_overflow, &s.overflow, &s.cursor,
                            &s.pointer_events, &s.position, &s.transform})
            *field = payload;
        auto& l = node.layout;
        for (auto* field : {&l.display, &l.align_self, &l.align_content, &l.flex_basis,
                            &l.overflow_x, &l.overflow_y, &l.h_constraint, &l.v_constraint,
                            &l.grid_template_columns, &l.grid_template_rows, &l.grid_auto_flow,
                            &l.grid_column, &l.grid_row})
            *field = payload;
        for (const char* key : attribute_keys()) node.attributes[key] = payload;
    }
    if (branch_key) node.attributes[branch_key] = payload;
    return node;
}

DesignIR hostile_ir(const std::string& payload) {
    DesignIR ir;
    ir.source_file = payload;
    ir.root.type = "frame";
    ir.root.name = payload;
    ir.root.stable_anchor_id = payload;
    ir.tokens.colors[payload] = payload;
    ir.tokens.strings[payload] = payload;
    ir.tokens.dimensions[payload] = 4.0f;

    IRAssetRef image;
    image.asset_id = payload;
    image.original_uri = payload;
    image.local_path = payload;
    image.mime = "image/png";
    ir.asset_manifest.assets.push_back(image);
    IRAssetRef font;
    font.asset_id = payload + "-font";
    font.original_uri = payload;
    font.local_path = payload;
    font.font_family = payload;
    font.mime = "font/ttf";
    ir.asset_manifest.assets.push_back(font);
    IRAssetRef svg;
    svg.asset_id = "svg-frame";
    svg.original_uri = svg_data_uri();
    svg.mime = "image/svg+xml";
    ir.asset_manifest.assets.push_back(svg);

    std::vector<IRNode> shapes;
    for (const char* type :
         {"frame", "text", "label", "image", "button", "input", "slider", "canvas", "vector",
          "path", "rect", "rectangle", "line", "ellipse", "circle", "polygon", "star"}) {
        IRNode node;
        node.type = type;
        shapes.push_back(node);
    }
    for (AudioWidgetType widget :
         {AudioWidgetType::knob, AudioWidgetType::fader, AudioWidgetType::meter,
          AudioWidgetType::toggle, AudioWidgetType::selector, AudioWidgetType::xy_pad,
          AudioWidgetType::waveform, AudioWidgetType::spectrum}) {
        IRNode node;
        node.type = "frame";
        node.audio_widget = widget;
        shapes.push_back(node);
    }
    for (const IRNode& shape : shapes) {
        const auto add = [&](Coverage coverage, const char* branch_key) {
            IRNode node = hostile_node(shape.type, payload, coverage, branch_key);
            node.audio_widget = shape.audio_widget;
            ir.root.children.push_back(std::move(node));
        };
        add(Coverage::every_field, nullptr);
        add(Coverage::common_fields, nullptr);
        for (const char* key : branch_keys()) add(Coverage::common_fields, key);
    }

    // A faithful frame that resolves, so its own comment and its alternate
    // frame's comment (which carries the alternate's name) are both written,
    // and one whose SVG is refused, which writes the refusal comment.
    IRNode faithful = hostile_node("frame", payload);
    faithful.render_mode = NodeRenderMode::faithful_svg;
    faithful.svg_asset_id = "svg-frame";
    IRNode alternate = hostile_node("frame", payload);
    alternate.svg_asset_id = "svg-frame";
    faithful.alternate_frames.push_back(alternate);
    ir.root.children.push_back(faithful);
    IRNode refused = hostile_node("frame", payload);
    refused.render_mode = NodeRenderMode::faithful_svg;
    refused.svg_asset_id = payload;
    ir.root.children.push_back(refused);
    return ir;
}

// Where generated text ends a line: Swift and the JSON manifests at `\n`;
// C++ there too, and a C++ comment also splices the next line on a trailing
// backslash; JavaScript also at `\r`, U+2028 and U+2029, which end a line in
// engines before ES2019 even inside a string literal.
enum class Lines { newline, cpp, js };

// Lines of generated `text` that start injected code; for C++ also line
// comments that end in a backslash, which would splice the next line into
// the comment.
std::vector<std::string> broken_lines(std::string text, Lines lines) {
    if (lines == Lines::js) {
        for (const char* terminator : {"\r", "\xE2\x80\xA8", "\xE2\x80\xA9"}) {
            for (std::size_t at = 0; (at = text.find(terminator, at)) != std::string::npos;)
                text.replace(at, std::strlen(terminator), "\n");
        }
    }
    std::vector<std::string> broken;
    std::istringstream in(text);
    std::string line;
    while (std::getline(in, line)) {
        const auto first = line.find_first_not_of(" \t");
        const std::string_view body =
            first == std::string::npos ? std::string_view{} : std::string_view(line).substr(first);
        if (body.rfind("int injected", 0) == 0 || body.rfind("injected()", 0) == 0 ||
            (lines == Lines::cpp && body.rfind("//", 0) == 0 && body.back() == '\\'))
            broken.push_back(line);
    }
    return broken;
}

bool check_lines(const std::string& text, const char* what, Lines lines) {
    const auto broken = broken_lines(text, lines);
    for (const auto& line : broken) std::fprintf(stderr, "  %s: %s\n", what, line.c_str());
    return broken.empty();
}

struct Outputs {
    std::string cpp_header, cpp_source, cpp_manifest, swift_view, swift_theme, swift_manifest;
    std::string js_bridge, js_bridge_plain_knobs, js_web;
};

// Every output for `ir`. `shortcut_text` fills an unmapped and a mapped
// shortcut; `stem` names the C++ function and header.
Outputs generate_from(const DesignIR& ir, const std::string& shortcut_text,
                      const std::string& stem) {
    Outputs out;
    CppExportOptions cpp;
    cpp.function_name = "build_" + stem;
    cpp.header_filename = stem + ".hpp";
    const auto c = generate_pulp_cpp(ir, ir.asset_manifest, cpp);
    out.cpp_header = c.header;
    out.cpp_source = c.source;
    out.cpp_manifest = c.binding_manifest;
    const auto swift = generate_pulp_swift(ir, ir.asset_manifest, {});
    out.swift_view = swift.view_source;
    out.swift_theme = swift.theme_source;
    out.swift_manifest = swift.binding_manifest;
    CodeGenOptions js;
    DetectedShortcut unmapped;  // written as a skipped-shortcut comment
    unmapped.key = shortcut_text;
    unmapped.pattern = shortcut_text;
    unmapped.handler_excerpt = shortcut_text;
    js.shortcuts.push_back(unmapped);
    DetectedShortcut mapped = unmapped;  // registered, with its source text alongside
    mapped.key = "Escape";
    js.shortcuts.push_back(mapped);
    js.mode = CodeGenMode::bridge_native_js;
    out.js_bridge = generate_pulp_js(ir, js);
    js.use_silver_knobs = false;  // the knob drawn from the document's own colors
    out.js_bridge_plain_knobs = generate_pulp_js(ir, js);
    js.use_silver_knobs = true;
    js.mode = CodeGenMode::web_compat;
    out.js_web = generate_pulp_js(ir, js);
    return out;
}

Outputs generate(const std::string& payload, std::size_t index) {
    return generate_from(hostile_ir(payload), payload, "hostile_" + std::to_string(index));
}

// A private scratch directory, created atomically.
fs::path scratch_dir() {
    std::string pattern = (fs::temp_directory_path() / "vellum-codegen-breakout-XXXXXX").string();
    if (::mkdtemp(pattern.data()) == nullptr)
        throw std::runtime_error("mkdtemp failed: " + std::string(std::strerror(errno)));
    return pattern;
}

// Writes `text` to a new file at `path`; an existing entry or any I/O error
// fails the case.
void write(const fs::path& path, const std::string& text) {
    const int fd = ::open(path.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd < 0)
        throw std::runtime_error("cannot create " + path.string() + ": " + std::strerror(errno));
    std::size_t written = 0;
    while (written < text.size()) {
        const auto n = ::write(fd, text.data() + written, text.size() - written);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) {
            ::close(fd);
            throw std::runtime_error("cannot write " + path.string());
        }
        written += static_cast<std::size_t>(n);
    }
    if (::close(fd) != 0) throw std::runtime_error("cannot close " + path.string());
}

// Runs `argv` (no shell), echoing it, and returns its exit status; -1 when it
// could not start or did not exit normally (a signal).
int run(const std::vector<std::string>& argv) {
    std::string shown = " ";
    for (const auto& arg : argv) shown += " " + arg;
    std::fprintf(stderr, " $%s\n", shown.c_str());
    std::vector<char*> args;
    for (const auto& arg : argv) args.push_back(const_cast<char*>(arg.c_str()));
    args.push_back(nullptr);
    pid_t pid = 0;
    if (::posix_spawnp(&pid, args[0], nullptr, nullptr, args.data(), environ) != 0) return -1;
    int status = 0;
    while (::waitpid(pid, &status, 0) < 0)
        if (errno != EINTR) return -1;
    return WIFEXITED(status) ? WEXITSTATUS(status) : -1;
}

// Executes generated JavaScript under node with every free name resolving
// to a permissive stub, except `injected`, which counts calls. Exits 2 on a
// syntax error; 3 when a script throws or times out before its end, a
// callback it registered throws or rejects, or a rejection goes unhandled;
// and 1 when `injected` was called. A `with` scope supplies the
// stubs, so the generated code runs in sloppy mode.
constexpr const char* kJsRunner = R"JS(
const fs = require('fs');
const vm = require('vm');
let injectedCalls = 0;
let failed = 0;
const describe = (e) => {
  try { return e instanceof Error ? e.message : String(e); } catch (_) { return '<unprintable>'; }
};
const fail = (message) => { console.log(message); failed = failed || 3; };

// Every free name resolves to a stub, named by the path that reached it. A
// call or `new` on a stub calls each function it was handed, once, so the
// handlers, thunks and timer callbacks the generated code registers run too
// (a stub timer runs its callback at once). A callback that throws, or
// returns a promise that rejects, fails the run.
const stubs = new WeakSet();
let depth = 0;
function invokeCallbacks(where, args) {
  if (depth >= 4) return;
  depth++;
  try {
    for (const arg of args) {
      if (typeof arg !== 'function' || stubs.has(arg)) continue;
      const name = 'callback ' + (arg.name || '<anonymous>') + ' passed to ' + where;
      try {
        const result = arg(makeStub('arg'), makeStub('arg'), makeStub('arg'));
        if (result instanceof Promise)
          result.then(undefined, (e) => fail('REJECTED ' + name + ': ' + describe(e)));
      } catch (e) {
        fail('THREW ' + name + ': ' + describe(e));
      }
    }
  } finally {
    depth--;
  }
}
function makeStub(path) {
  const stub = new Proxy(function () {}, {
    get: (t, k) => (k === Symbol.toPrimitive ? () => 0
                    : k === Symbol.iterator ? function* () {}
                    : k === 'then' ? undefined
                    : makeStub(typeof k === 'symbol' ? path : (path + '.' + k).slice(-120))),
    apply: (t, self, args) => { invokeCallbacks(path, args); return makeStub(path + '()'); },
    construct: (t, args) => { invokeCallbacks('new ' + path, args); return makeStub('new ' + path); },
    set: () => true, has: () => true,
  });
  stubs.add(stub);
  return stub;
}
const scope = new Proxy({}, {
  has: () => true,
  get: (t, k) => (k === 'injected' ? () => { injectedCalls++; }
                  : k === Symbol.unscopables ? undefined : makeStub(String(k))),
  set: () => true,
});
globalThis.__codegenScope = scope;

// Async work the generated code starts on its own fails the run too: a
// rejection nothing handles, or an exception thrown outside any script.
process.on('unhandledRejection', (e) => fail('UNHANDLED REJECTION: ' + describe(e)));
process.on('uncaughtException', (e) => fail('UNCAUGHT: ' + describe(e)));

for (const file of process.argv.slice(2)) {
  const source = fs.readFileSync(file, 'utf8');
  let script;
  try { script = new vm.Script('with (globalThis.__codegenScope) {\n' + source + '\n}', { filename: file }); }
  catch (e) { console.log('SYNTAX ' + file + ': ' + e.message); failed = 2; continue; }
  // A script must run to its end: an exception or a timeout stops it before
  // later statements (and any injected call among them) run, so it fails.
  try { script.runInThisContext({ timeout: 2000 }); }
  catch (e) { fail('STOPPED ' + file + ': ' + describe(e)); }
}
// Let the microtasks the scripts queued settle, so a later rejection or
// injected call is counted, then exit.
setImmediate(() => setImmediate(() => {
  if (injectedCalls) { console.log('injected() ran ' + injectedCalls + ' time(s)'); failed = failed || 1; }
  process.exit(failed);
}));
)JS";

// Generated files the tools check.
struct ToolInputs {
    std::vector<fs::path> js, cpp, swift;

    // Writes `out` into `dir` under `stem` and records each file.
    void add(const fs::path& dir, const std::string& stem, const Outputs& out) {
        write(dir / (stem + ".hpp"), out.cpp_header);
        write(dir / (stem + ".cpp"), out.cpp_source);
        write(dir / (stem + ".swift"), out.swift_view);
        write(dir / (stem + "_theme.swift"), out.swift_theme);
        write(dir / (stem + "_bridge.js"), out.js_bridge);
        write(dir / (stem + "_plain_knobs.js"), out.js_bridge_plain_knobs);
        write(dir / (stem + "_web.js"), out.js_web);
        cpp.push_back(dir / (stem + ".cpp"));
        swift.push_back(dir / (stem + ".swift"));
        swift.push_back(dir / (stem + "_theme.swift"));
        js.push_back(dir / (stem + "_bridge.js"));
        js.push_back(dir / (stem + "_plain_knobs.js"));
        js.push_back(dir / (stem + "_web.js"));
    }
};

// Runs node, the C++ compiler and swiftc over `files`, each when the build
// named it.
// The compiler arguments the build passes in CODEGEN_CXX_ARGS (include paths,
// defines, sysroot), `|`-separated.
std::vector<std::string> cxx_arguments() {
    std::vector<std::string> out;
    if (const char* args = std::getenv("CODEGEN_CXX_ARGS")) {
        const std::string list = args;
        for (std::size_t at = 0; at <= list.size();) {
            const auto bar = list.find('|', at);
            const auto item = list.substr(at, bar == std::string::npos ? std::string::npos : bar - at);
            if (!item.empty()) out.push_back(item);
            if (bar == std::string::npos) break;
            at = bar + 1;
        }
    }
    return out;
}

// Runs the node runner over `js`; its exit status, or nullopt when the build
// named no node.
std::optional<int> run_node(const fs::path& dir, const std::vector<fs::path>& js) {
    const char* node = std::getenv("CODEGEN_NODE");
    if (!node || !*node) return std::nullopt;
    const auto runner = dir / "runner.js";
    if (!fs::exists(runner)) write(runner, kJsRunner);
    std::vector<std::string> argv{node, runner.string()};
    for (const auto& file : js) argv.push_back(file.string());
    return run(argv);
}

// Runs node, the C++ compiler and swiftc over `files`, each when the build
// named it.
void run_tools(const fs::path& dir, const ToolInputs& files) {
    if (const auto status = run_node(dir, files.js))
        CHECK(*status == 0);
    else
        std::fprintf(stderr, "  SKIP JavaScript execution: CODEGEN_NODE is not set\n");

    if (const char* cxx = std::getenv("CODEGEN_CXX"); cxx && *cxx) {
        std::vector<std::string> argv{cxx, "-std=c++20", "-fsyntax-only", "-I" + dir.string()};
        for (auto& arg : cxx_arguments()) argv.push_back(std::move(arg));
        for (const auto& file : files.cpp) argv.push_back(file.string());
        CHECK(run(argv) == 0);
    } else {
        std::fprintf(stderr, "  SKIP C++ compile: CODEGEN_CXX is not set\n");
    }

    if (const char* swiftc = std::getenv("CODEGEN_SWIFTC"); swiftc && *swiftc) {
        std::vector<std::string> argv{swiftc, "-parse"};
        for (const auto& file : files.swift) argv.push_back(file.string());
        CHECK(run(argv) == 0);
    } else {
        std::fprintf(stderr, "  SKIP Swift parse: CODEGEN_SWIFTC is not set\n");
    }
}

FRAMEWORK_TEST(document_text_cannot_break_out_of_generated_code) {
    const auto dir = scratch_dir();
    ToolInputs files;
    for (std::size_t i = 0; i < payloads().size(); ++i) {
        const auto& payload = payloads()[i];
        const Outputs out = generate(payload, i);
        CHECK(check_lines(out.cpp_header, "cpp header", Lines::cpp));
        CHECK(check_lines(out.cpp_source, "cpp source", Lines::cpp));
        CHECK(check_lines(out.cpp_manifest, "cpp binding manifest", Lines::newline));
        CHECK(check_lines(out.swift_view, "swift view", Lines::newline));
        CHECK(check_lines(out.swift_manifest, "swift binding manifest", Lines::newline));
        CHECK(check_lines(out.swift_theme, "swift theme", Lines::newline));
        CHECK(check_lines(out.js_bridge, "js bridge-native", Lines::js));
        CHECK(check_lines(out.js_bridge_plain_knobs, "js bridge-native, plain knobs", Lines::js));
        CHECK(check_lines(out.js_web, "js web-compat", Lines::js));

        files.add(dir, "hostile_" + std::to_string(i), out);
    }
    run_tools(dir, files);
    fs::remove_all(dir);
}

// The comments that carry a document name keep it, encoded: an escape that
// silently stopped running would leave the raw text, and this would see it.
FRAMEWORK_TEST(comments_carry_document_text_encoded) {
    const std::string payload = "x\nint injected = 1;//";
    const std::string encoded = "x\\x0Aint injected = 1;//";
    const Outputs out = generate(payload, 99);
    CHECK(out.cpp_source.find("// frame 1: " + encoded) != std::string::npos);
    CHECK(out.cpp_source.find("// anchor: " + encoded) != std::string::npos);
    CHECK(out.js_bridge.find("skipped: unmapped key \"" + encoded) != std::string::npos);
    CHECK(out.js_bridge.find("(handler: " + encoded + ")") != std::string::npos);
}

// The value passed to the one `call(` line in `js`, or "" when the call is
// absent. Fails the case when the call appears more than once.
std::string single_call_argument(const std::string& js, const std::string& call) {
    const auto at = js.find(call + "(");
    if (at == std::string::npos) return {};
    CHECK(js.find(call + "(", at + 1) == std::string::npos);
    const auto comma = js.find(", ", at);
    const auto close = js.find(");\n", at);
    if (comma == std::string::npos || close == std::string::npos || close < comma) return "?";
    return js.substr(comma + 2, close - comma - 2);
}

// A design holding one fader, one meter and one vector path, each carrying
// `text` in its numeric skin attribute.
std::string js_for_numeric_attributes(const std::string& text) {
    DesignIR ir;
    ir.root.type = "frame";
    IRNode fader;
    fader.type = "frame";
    fader.audio_widget = AudioWidgetType::fader;
    fader.attributes["skin_track_color"] = "#112233";
    fader.attributes["skin_track_width"] = text;
    ir.root.children.push_back(fader);
    IRNode meter;
    meter.type = "frame";
    meter.audio_widget = AudioWidgetType::meter;
    meter.attributes["skin_meter_gradient"] = "#00ff00,#ff0000";
    meter.attributes["skin_meter_bar_ratio"] = text;
    ir.root.children.push_back(meter);
    IRNode path;
    path.type = "path";
    path.attributes["path_data"] = "M0 0L10 10";
    path.attributes["svg_stroke_width"] = text;
    path.style.border_color = "#445566";
    path.style.border_width = 1.5f;
    ir.root.children.push_back(path);
    return generate_pulp_js(ir, {});
}

// The three numeric skin attributes reach the generated script as numbers.
// Text that is not entirely one finite number omits the fader and meter
// calls and lets the path fall back to its border width.
FRAMEWORK_TEST(numeric_skin_attributes_are_written_as_parsed_numbers) {
    const std::string valid = js_for_numeric_attributes(" 3.5 ");
    CHECK(single_call_argument(valid, "setFaderTrackWidth") == "3.5");
    CHECK(single_call_argument(valid, "setMeterBarRatio") == "3.5");
    CHECK(single_call_argument(valid, "setSvgStrokeWidth") == "3.5");

    for (const std::string text :
         {std::string("1);injected();//"), std::string("x');injected();//"), std::string("nan"),
          std::string("inf"), std::string("1e999"), std::string("3px"), std::string("")}) {
        const std::string js = js_for_numeric_attributes(text);
        CHECK(single_call_argument(js, "setFaderTrackWidth").empty());
        CHECK(single_call_argument(js, "setMeterBarRatio").empty());
        CHECK(single_call_argument(js, "setSvgStrokeWidth") == "1.5");
        CHECK(js.find("injected") == std::string::npos);
    }
}

// Every float a node can carry set to `value`, on a node of `type`.
IRNode node_with_floats(const std::string& type, float value) {
    static int anchors = 0;
    IRNode node;
    node.type = type;
    node.name = "n";
    node.stable_anchor_id = "float-node-" + std::to_string(++anchors);
    node.text_content = "abc";
    node.audio_label = "Gain";
    node.has_audio_range = true;
    node.audio_min = node.audio_max = node.audio_default = value;
    auto& s = node.style;
    for (auto* field :
         {&s.opacity, &s.border_radius, &s.border_width, &s.border_top_width,
          &s.border_right_width, &s.border_bottom_width, &s.border_left_width,
          &s.border_top_left_radius, &s.border_top_right_radius, &s.border_bottom_right_radius,
          &s.border_bottom_left_radius, &s.font_size, &s.letter_spacing, &s.line_height, &s.top,
          &s.left, &s.right, &s.bottom, &s.width, &s.height, &s.min_width, &s.min_height,
          &s.max_width, &s.max_height})
        *field = value;
    s.color = "#ffffff";
    s.background_color = "#101010";
    s.border_color = "#202020";
    s.border_style = "solid";
    s.position = "absolute";
    // Text the emitters parse into numbers: a rotation, a scale, an offset
    // and a blur that overflow a float.
    s.transform = "rotate(1e999deg) scale(1e40) translate(1e999px, 1e999px)";
    s.filter = "blur(1e999px)";
    IRBoxShadow shadow;
    shadow.offset_x = shadow.offset_y = shadow.blur = shadow.spread = value;
    shadow.color = "#000000";
    s.box_shadow.push_back(shadow);
    IRStyle::ClipRect clip;
    clip.x = clip.y = clip.width = clip.height = value;
    clip.radius_tl = clip.radius_tr = clip.radius_br = clip.radius_bl = value;
    s.clip_rect = clip;
    auto& l = node.layout;
    l.gap = l.padding_top = l.padding_right = l.padding_bottom = l.padding_left = value;
    for (auto* field : {&l.row_gap, &l.column_gap, &l.margin_top, &l.margin_right,
                        &l.margin_bottom, &l.margin_left, &l.flex_grow, &l.flex_shrink,
                        &l.aspect_ratio})
        *field = value;
    IRTextRun run;
    run.end = 3;
    run.font_size = value;
    run.letter_spacing = value;
    node.text_runs.push_back(run);
    return node;
}

DesignIR float_ir(float value) {
    DesignIR ir;
    ir.root = node_with_floats("frame", value);
    ir.tokens.dimensions["space"] = value;
    std::vector<IRNode> shapes;
    for (const char* type :
         {"frame", "text", "label", "image", "button", "input", "slider", "canvas", "vector",
          "path", "rect", "rectangle", "line", "ellipse", "circle", "polygon", "star"})
        shapes.push_back(node_with_floats(type, value));
    for (AudioWidgetType widget :
         {AudioWidgetType::knob, AudioWidgetType::fader, AudioWidgetType::meter,
          AudioWidgetType::toggle, AudioWidgetType::selector, AudioWidgetType::xy_pad,
          AudioWidgetType::waveform, AudioWidgetType::spectrum}) {
        IRNode node = node_with_floats("frame", value);
        node.audio_widget = widget;
        shapes.push_back(node);
    }
    for (IRNode& node : shapes) {
        ir.root.children.push_back(node);
        // The same node on the vector-path branch.
        node.attributes["path_data"] = "M0 0L10 10";
        ir.root.children.push_back(node);
    }
    // A row container, so children take the row layout paths.
    IRNode row = node_with_floats("frame", value);
    row.layout.direction = LayoutDirection::row;
    row.children.push_back(node_with_floats("text", value));
    ir.root.children.push_back(row);
    return ir;
}

// Lines of `text` holding a non-finite number as a token: `nan`, `inf`
// (either sign), `NaN` or `Infinity`.
std::vector<std::string> non_finite_lines(const std::string& text) {
    static const std::regex token(R"((^|[^A-Za-z0-9_$.])-?(nan|inf|NaN|Infinity)([^A-Za-z0-9_$]|$))");
    std::vector<std::string> found;
    std::istringstream in(text);
    std::string line;
    while (std::getline(in, line))
        if (std::regex_search(line, token)) found.push_back(line);
    return found;
}

bool check_finite(const std::string& text, const char* what) {
    const auto found = non_finite_lines(text);
    for (const auto& line : found) std::fprintf(stderr, "  %s: %s\n", what, line.c_str());
    return found.empty();
}

// A non-finite or overflowing number in the document never reaches generated
// code as `nan` or `inf`, which no target reads as a number: every float sink
// checks it is finite first, including the values computed from document
// floats. The output still compiles, parses and runs.
FRAMEWORK_TEST(non_finite_document_numbers_never_reach_generated_code) {
    const auto dir = scratch_dir();
    ToolInputs files;
    const float values[] = {std::numeric_limits<float>::quiet_NaN(),
                            std::numeric_limits<float>::infinity(),
                            -std::numeric_limits<float>::infinity(),
                            std::numeric_limits<float>::max()};
    for (std::size_t i = 0; i < std::size(values); ++i) {
        const auto stem = "floats_" + std::to_string(i);
        const Outputs out = generate_from(float_ir(values[i]), "Escape", stem);
        // A non-finite typed float reaches the baked C++ as format_float's
        // 0.0f fallback. (FLT_MAX matches the dimension token and is written
        // as its name.)
        if (!std::isfinite(values[i]))
            CHECK(out.cpp_source.find("->set_opacity(0.0f);") != std::string::npos);
        CHECK(check_finite(out.cpp_header, "cpp header"));
        CHECK(check_finite(out.cpp_source, "cpp source"));
        CHECK(check_finite(out.cpp_manifest, "cpp binding manifest"));
        CHECK(check_finite(out.swift_view, "swift view"));
        CHECK(check_finite(out.swift_theme, "swift theme"));
        CHECK(check_finite(out.swift_manifest, "swift binding manifest"));
        CHECK(check_finite(out.js_bridge, "js bridge-native"));
        CHECK(check_finite(out.js_bridge_plain_knobs, "js bridge-native, plain knobs"));
        CHECK(check_finite(out.js_web, "js web-compat"));
        files.add(dir, stem, out);
    }
    run_tools(dir, files);
    fs::remove_all(dir);
}

// The node runner fails a script that does not run to its end (one that
// throws, one the 2 s timeout stops) and any callback or promise it starts
// that throws or rejects: a registered callback, an async callback, a promise
// of its own, a timer callback and a microtask. Scripts and callbacks that
// end pass.
FRAMEWORK_TEST(node_runner_fails_a_script_or_callback_that_stops_early) {
    if (!std::getenv("CODEGEN_NODE") || !*std::getenv("CODEGEN_NODE")) {
        std::fprintf(stderr, "  SKIP: CODEGEN_NODE is not set\n");
        return;
    }
    const auto dir = scratch_dir();
    write(dir / "ends.js", "setValue('a', 1);\n");
    write(dir / "throws.js", "setValue('a', 1);\nthrow new Error('stops here');\ninjected();\n");
    write(dir / "loops.js", "for (;;) {}\ninjected();\n");
    // A registered callback that throws before its end.
    write(dir / "callback_throws.js",
          "setOnClick('a', function onClick() { throw new Error('x'); injected(); });\n");
    // An async callback whose promise rejects.
    write(dir / "callback_rejects.js",
          "setOnClick('a', async function onClick() { await 0; throw new Error('x'); });\n");
    // A promise the script starts itself that rejects with nothing handling it.
    write(dir / "promise_rejects.js", "(async function load() { throw new Error('x'); })();\n");
    // A timer callback (run at once by the stub timer) that throws.
    write(dir / "timer_throws.js", "setTimeout(function later() { throw new Error('x'); }, 0);\n");
    // A real microtask that throws after the script has ended.
    write(dir / "microtask_throws.js",
          "(async () => {})().then(function after() { throw new Error('x'); });\n");
    // Callbacks that return normally, sync and async, pass.
    write(dir / "callbacks_end.js",
          "setOnClick('a', function onClick() { setValue('a', 1); });\n"
          "setOnClick('b', async function onClick() { await 0; setValue('b', 1); });\n"
          "setTimeout(function later() {}, 0);\n");
    CHECK(run_node(dir, {dir / "ends.js"}) == 0);
    CHECK(run_node(dir, {dir / "callbacks_end.js"}) == 0);
    CHECK(run_node(dir, {dir / "throws.js"}) == 3);
    CHECK(run_node(dir, {dir / "loops.js"}) == 3);
    CHECK(run_node(dir, {dir / "ends.js", dir / "throws.js"}) == 3);
    CHECK(run_node(dir, {dir / "callback_throws.js"}) == 3);
    CHECK(run_node(dir, {dir / "callback_rejects.js"}) == 3);
    CHECK(run_node(dir, {dir / "promise_rejects.js"}) == 3);
    CHECK(run_node(dir, {dir / "timer_throws.js"}) == 3);
    CHECK(run_node(dir, {dir / "microtask_throws.js"}) == 3);
    fs::remove_all(dir);
}

// Sets LC_NUMERIC for the scope, and restores it.
class NumericLocale {
public:
    explicit NumericLocale(const char* name) {
        if (const char* current = std::setlocale(LC_NUMERIC, nullptr)) saved_ = current;
        active_ = std::setlocale(LC_NUMERIC, name) != nullptr;
    }
    ~NumericLocale() { std::setlocale(LC_NUMERIC, saved_.c_str()); }
    bool active() const { return active_; }

private:
    std::string saved_ = "C";
    bool active_ = false;
};

// Generated code writes numbers with a '.' decimal and reads document numbers
// that way under a decimal-comma C locale too: a typed fraction stays one
// argument and a document "3.5" is still 3.5. The output still compiles,
// parses and runs.
FRAMEWORK_TEST(numbers_keep_a_point_decimal_under_a_decimal_comma_locale) {
    std::optional<NumericLocale> locale;
    for (const char* name : {"de_DE.UTF-8", "de_DE.utf8", "de_DE", "fr_FR.UTF-8", "fr_FR.utf8"}) {
        locale.emplace(name);
        if (locale->active()) break;
    }
    if (!locale->active()) {
        locale.reset();
        std::fprintf(stderr, "  SKIP: no decimal-comma locale is installed\n");
        return;
    }
    char probe[16];
    std::snprintf(probe, sizeof(probe), "%.1f", 3.5);
    CHECK(std::string(probe) == "3,5");  // the locale really writes a comma

    DesignIR ir;
    ir.root.type = "frame";
    IRNode fader;
    fader.type = "frame";
    fader.name = "Level";
    fader.audio_widget = AudioWidgetType::fader;
    fader.style.opacity = 0.5f;
    fader.style.width = 12.25f;
    fader.style.height = 80.0f;
    fader.attributes["skin_track_color"] = "#112233";
    fader.attributes["skin_track_width"] = "3.5";
    ir.root.children.push_back(fader);
    IRNode panel;
    panel.type = "frame";
    panel.name = "Panel";
    panel.style.opacity = 0.5f;
    panel.style.width = 40.0f;
    panel.style.height = 20.0f;
    ir.root.children.push_back(panel);
    const Outputs out = generate_from(ir, "Escape", "comma_locale");

    CHECK(single_call_argument(out.js_bridge, "setFaderTrackWidth") == "3.5");
    CHECK(out.js_bridge.find(", 0.5);") != std::string::npos);
    CHECK(out.js_bridge.find("0,5") == std::string::npos);
    CHECK(out.cpp_source.find("->set_opacity(0.5f);") != std::string::npos);
    CHECK(out.swift_view.find(".opacity(0.5)") != std::string::npos);

    const auto dir = scratch_dir();
    ToolInputs files;
    files.add(dir, "comma_locale", out);
    locale.reset();  // the tools run as their own processes either way
    run_tools(dir, files);
    fs::remove_all(dir);
}

// An alternate frame whose SVG does not resolve, on a frame that does, keeps
// its frame slot (so swap targets keep their indices) and is added as the
// empty string, with no zero-length kParts array, which is not valid C++.
FRAMEWORK_TEST(an_unresolved_alternate_frame_keeps_its_slot_without_svg_parts) {
    DesignIR ir;
    ir.root.type = "frame";
    IRAssetRef svg;
    svg.asset_id = "svg-frame";
    svg.original_uri = svg_data_uri();
    svg.mime = "image/svg+xml";
    ir.asset_manifest.assets.push_back(svg);
    IRNode faithful;
    faithful.type = "frame";
    faithful.name = "Switch";
    faithful.render_mode = NodeRenderMode::faithful_svg;
    faithful.svg_asset_id = "svg-frame";
    IRNode missing = faithful;
    missing.name = "Missing";
    missing.svg_asset_id = "not-in-the-manifest";
    IRNode resolved = faithful;
    resolved.name = "On";
    faithful.alternate_frames = {missing, resolved};
    ir.root.children.push_back(faithful);

    const Outputs out = generate_from(ir, "Escape", "blank_alternate");
    const std::string& cpp = out.cpp_source;
    const auto count = [&](const std::string& needle) {
        std::size_t n = 0;
        for (auto at = cpp.find(needle); at != std::string::npos; at = cpp.find(needle, at + 1)) ++n;
        return n;
    };
    CHECK(cpp.find("// frame 1 SVG unresolved at codegen time") != std::string::npos);
    CHECK(cpp.find("// frame 2: On") != std::string::npos);
    CHECK(count("->add_frame(") == 2);                            // both alternates keep a slot
    CHECK(count("static const char* const kParts[] = {") == 2);  // frame 0 and frame 2 only
    // The blank frame's string is declared and then used, with nothing between.
    const auto blank = cpp.find("_svg_f1;");
    CHECK(blank != std::string::npos);
    if (blank != std::string::npos) {
        const auto next = cpp.find_first_not_of(" \n", blank + std::strlen("_svg_f1;"));
        CHECK(next != std::string::npos && cpp.compare(next, 1, "{") != 0);
    }

    const auto dir = scratch_dir();
    ToolInputs files;
    files.add(dir, "blank_alternate", out);
    run_tools(dir, files);
    fs::remove_all(dir);
}

} // namespace

int main() { return framework_test::run_all(); }
