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
//     CODEGEN_CXX (with CODEGEN_CXX_ARGS) and CODEGEN_SWIFTC. Node is
//     required, since only running the JavaScript catches a breakout within
//     one line: without it the cases fail, unless the build set
//     CODEGEN_NODE_OPTIONAL=1, which skips them. A missing compiler or
//     swiftc is skipped with a message.
// CODEGEN_BREAKOUT_CASE, when set, runs only the case it names.

#include "framework_test.hpp"

#include <vellum/view/design_codegen.hpp>
#include <vellum/view/design_import.hpp>
#include <vellum/view/design_ir.hpp>

#include <cerrno>
#include <chrono>
#include <clocale>
#include <cstdint>
#include <cstdio>
#include <cmath>
#include <cstring>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <limits>
#include <locale>
#include <optional>
#include <random>
#include <regex>
#include <stdexcept>
#include <sstream>
#include <string>
#include <string_view>
#include <thread>
#include <utility>
#include <vector>

#include <fcntl.h>
#include <signal.h>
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
            // An audio widget reads its stroke color from a child ellipse or
            // rectangle.
            if (shape.audio_widget != AudioWidgetType::none) {
                for (const char* type : {"ellipse", "rectangle"}) {
                    IRNode child;
                    child.type = type;
                    child.attributes["stroke_color"] = payload;
                    node.children.push_back(child);
                }
            }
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
// could not start, did not exit normally (a signal), or was still running at
// `deadline`, when it is killed.
int run(const std::vector<std::string>& argv,
        std::chrono::seconds deadline = std::chrono::seconds(900)) {
    std::string shown = " ";
    for (const auto& arg : argv) shown += " " + arg;
    std::fprintf(stderr, " $%s\n", shown.c_str());
    if (argv.empty()) return -1;
    std::vector<char*> args;
    for (const auto& arg : argv) args.push_back(const_cast<char*>(arg.c_str()));
    args.push_back(nullptr);
    pid_t pid = 0;
    if (::posix_spawnp(&pid, args[0], nullptr, nullptr, args.data(), environ) != 0) {
        std::fprintf(stderr, "  could not start %s\n", args[0]);
        return -1;
    }
    const auto end = std::chrono::steady_clock::now() + deadline;
    int status = 0;
    for (;;) {
        const pid_t done = ::waitpid(pid, &status, WNOHANG);
        if (done == pid) break;
        if (done < 0 && errno != EINTR) return -1;
        if (std::chrono::steady_clock::now() >= end) {
            ::kill(pid, SIGKILL);
            while (::waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
            std::fprintf(stderr, "  KILLED after %llds: %s\n",
                         static_cast<long long>(deadline.count()), args[0]);
            return -1;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    if (!WIFEXITED(status)) {
        std::fprintf(stderr, "  %s did not exit normally\n", args[0]);
        return -1;
    }
    return WEXITSTATUS(status);
}

// Executes generated JavaScript under node with every free name resolving
// to a permissive stub, except `injected`, which counts calls. Its arguments
// are a file holding this run's nonce, the result file to create, and the
// scripts. It reads and removes the nonce file before any script runs, and
// its last act is to write one line to the result file:
//   codegen-runner <nonce> status=<status> scripts=<scripts handled>
// and exit with that status: 0 when every script ran to its end; 1 when
// `injected` was called; 2 on a syntax error; 3 when a script could not be
// read, threw or timed out before its end, a callback or shortcut thunk it
// registered threw or rejected or was missing, a rejection went unhandled,
// an exception escaped, process.exit was called, or there were no scripts;
// 4 when the runner could not set up. A `with` scope supplies the stubs, so
// the generated code runs in sloppy mode. Each script has a scope of its own.
constexpr const char* kJsRunner = R"JS(
const fs = require('fs');
const vm = require('vm');
const realExit = process.exit.bind(process);
let injectedCalls = 0;
let failed = 0;
let handled = 0;
let finished = false;
let dispatchedKeys = [];
const contexts = [];
const describe = (e) => {
  try { return e instanceof Error ? e.message : String(e); } catch (_) { return '<unprintable>'; }
};
const fail = (message) => {
  console.log(message);
  failed = failed || 3;
  process.exitCode = failed;
};

const [nonceFile, resultFile, ...inputs] = process.argv.slice(2);
let nonce = '';
let resultFd = -1;
try {
  nonce = fs.readFileSync(nonceFile, 'utf8');
  fs.unlinkSync(nonceFile);
  if (!/^[0-9a-f]{32}$/.test(nonce)) throw new Error('malformed nonce');
  resultFd = fs.openSync(resultFile, 'wx', 0o600);
} catch (e) {
  console.log('RUNNER SETUP: ' + describe(e));
  realExit(4);
}

// A script cannot end the run early: process.exit fails the run instead, and
// the runner exits with its own status. An exit the runner does not make
// leaves no result line, which the caller reads as a failure.
process.exit = (code) => { fail('EXIT ' + code + ' called by a script'); };
process.on('exit', () => { if (!finished) process.exitCode = failed || 3; });

// Build the entire generated-code scope inside each VM context. Passing the
// old outer-realm Promise and callable stubs into a context gave generated
// code a Function constructor that could reach this runner's process and
// result writer. Only the serialized dispatch list crosses the boundary.
const scopeBootstrap = String.raw`(() => {
  const state = {
    failed: 0,
    messages: [],
    pending: 0,
    injectedCalls: 0,
    dispatchedKeys: JSON.parse(__initialDispatchedKeys),
  };
  const describe = (e) => {
    try { return e instanceof Error ? e.message : String(e); } catch (_) { return '<unprintable>'; }
  };
  const fail = (message) => {
    state.messages.push(message);
    state.failed = state.failed || 3;
  };
  const stubs = new WeakSet();
  let depth = 0;
  function trackResult(result, name) {
    if (!result || typeof result.then !== 'function') return;
    state.pending++;
    Promise.resolve(result).then(() => {
      state.pending--;
    }, (e) => {
      state.pending--;
      fail('REJECTED ' + name + ': ' + describe(e));
    });
  }
  function invokeOne(where, arg) {
    if (typeof arg !== 'function' || stubs.has(arg)) return false;
    const name = 'callback ' + (arg.name || '<anonymous>') + ' passed to ' + where;
    try {
      const result = arg(makeStub('arg'), makeStub('arg'), makeStub('arg'));
      trackResult(result, name);
    } catch (e) {
      fail('THREW ' + name + ': ' + describe(e));
    }
    return true;
  }
  function invokeCallbacks(where, args) {
    if (depth >= 4) {
      if (args.some((arg) => typeof arg === 'function' && !stubs.has(arg)))
        fail('CALLBACK DEPTH exceeded while invoking ' + where);
      return;
    }
    depth++;
    try {
      for (const arg of args) invokeOne(where, arg);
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
  function makeScope() {
    const assigned = new Map();
    const globalObject = new Proxy(function () {}, {
      get: (t, k) => (assigned.has(k) ? assigned.get(k)
                      : makeStub('globalThis.' + (typeof k === 'symbol' ? '' : k))),
      set: (t, k, v) => { assigned.set(k, v); return true; },
      has: () => true,
    });
    const names = {
      injected: () => { state.injectedCalls++; },
      Promise,
      globalThis: globalObject,
      expectDispatchedKeys: (...keys) => {
        if (JSON.stringify(state.dispatchedKeys) !== JSON.stringify(keys))
          fail('DISPATCHED ' + JSON.stringify(state.dispatchedKeys) + ', expected ' + JSON.stringify(keys));
      },
      __dispatch__: (target, type, event) => { state.dispatchedKeys.push(String(event.key)); },
      registerShortcut: (keyCode, mask, name) => {
        const thunk = assigned.get(name);
        if (typeof thunk !== 'function') { fail('NO THUNK for shortcut ' + name); return; }
        invokeOne('shortcut ' + name, thunk);
      },
    };
    return new Proxy({}, {
      has: () => true,
      get: (t, k) => (k === Symbol.unscopables ? undefined
                      : Object.prototype.hasOwnProperty.call(names, k) ? names[k]
                      : makeStub(String(k))),
      set: () => true,
    });
  }
  globalThis.__codegenScope = makeScope();
  // Keep verdict state in this bootstrap closure. The generated script runs
  // in sloppy mode, where top-level this is the context global, so any
  // mutable state placed there could be replaced or cleared by generated
  // code. The host captures this accessor and removes its global reference
  // before evaluating the script.
  globalThis.__codegenReadState = () => ({
    failed: state.failed,
    messages: Array.from(state.messages, String),
    pending: state.pending,
    injectedCalls: state.injectedCalls,
    dispatchedKeys: Array.from(state.dispatchedKeys, String),
  });
})();`;

// Async work the generated code starts on its own fails the run too: a
// rejection nothing handles, or an exception thrown outside any script.
process.on('unhandledRejection', (e) => fail('UNHANDLED REJECTION: ' + describe(e)));
process.on('uncaughtException', (e) => fail('UNCAUGHT: ' + describe(e)));

function runScripts() {
  if (inputs.length === 0) fail('NO SCRIPTS');
  for (const file of inputs) {
    let source;
    try { source = fs.readFileSync(file, 'utf8'); }
    catch (e) { fail('UNREADABLE ' + file + ': ' + describe(e)); handled++; continue; }
    let script;
    try { script = new vm.Script('with (globalThis.__codegenScope) {\n' + source + '\n}', { filename: file }); }
    catch (e) { console.log('SYNTAX ' + file + ': ' + e.message); failed = 2; process.exitCode = 2; handled++; continue; }
    // Evaluate each generated file in a context that has only the per-script
    // scope. String and WebAssembly code generation stay disabled so a design
    // cannot turn a context object or a function constructor back into the
    // runner's process, filesystem or verdict writer.
    const context = vm.createContext({ __initialDispatchedKeys: JSON.stringify(dispatchedKeys) }, {
      codeGeneration: { strings: false, wasm: false }
    });
    try { vm.runInContext(scopeBootstrap, context, { timeout: 2000 }); }
    catch (e) { fail('SCOPE SETUP ' + file + ': ' + describe(e)); handled++; continue; }
    const readState = context.__codegenReadState;
    delete context.__codegenReadState;
    if (typeof readState !== 'function') {
      fail('SCOPE STATE ' + file + ': missing state accessor');
      handled++;
      continue;
    }
    contexts.push({ context, readState });
    // A script must run to its end: an exception or a timeout stops it before
    // later statements (and any injected call among them) run, so it fails.
    try { script.runInContext(context, { timeout: 2000 }); }
    catch (e) { fail('STOPPED ' + file + ': ' + describe(e)); }
    try {
      dispatchedKeys = Array.from(readState().dispatchedKeys, String);
    } catch (e) { fail('SCOPE STATE ' + file + ': ' + describe(e)); }
    handled++;
  }
}

function finish() {
  if (finished) return;
  finished = true;
  for (const { readState } of contexts) {
    try {
      const state = readState();
      for (const message of state.messages) console.log(message);
      failed = failed || state.failed;
      if (state.pending) {
        console.log('PENDING callbacks at deadline: ' + state.pending);
        failed = failed || 3;
      }
      injectedCalls += state.injectedCalls;
      dispatchedKeys = Array.from(state.dispatchedKeys, String);
    } catch (e) {
      fail('SCOPE STATE at finish: ' + describe(e));
    }
  }
  if (injectedCalls) { console.log('injected() ran ' + injectedCalls + ' time(s)'); failed = failed || 1; }
  process.exitCode = failed;
  fs.writeSync(resultFd, 'codegen-runner ' + nonce + ' status=' + failed + ' scripts=' + handled + '\n');
  fs.closeSync(resultFd);
  realExit(failed);
}

try { runScripts(); } catch (e) { fail('RUNNER: ' + describe(e)); }
// Let the microtasks the scripts queued settle, so a later rejection or
// injected call is counted. If callback or thunk promises remain pending,
// give them a bounded deadline before failing the run.
setImmediate(() => setImmediate(() => {
  if (contexts.some(({ readState }) => readState().pending))
    setTimeout(finish, 100);
  else finish();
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

// The node the build named in CODEGEN_NODE, or "" when it named none.
std::string node_binary() {
    const char* node = std::getenv("CODEGEN_NODE");
    return node ? node : "";
}

// True when node is available. Otherwise the case fails, unless the build set
// CODEGEN_NODE_OPTIONAL=1, when it reports the skip and the caller skips.
bool node_available(const char* what) {
    if (!node_binary().empty()) return true;
    const char* optional = std::getenv("CODEGEN_NODE_OPTIONAL");
    if (optional && std::string(optional) == "1") {
        std::fprintf(stderr, "  SKIP: node is not available (%s)\n", what);
        return false;
    }
    std::fprintf(stderr,
                 "  node is required (%s): CODEGEN_NODE is not set; configure with "
                 "VELLUM_CODEGEN_NODE_OPTIONAL=ON to skip it\n",
                 what);
    ::framework_test::record_failure("node is available", __FILE__, __LINE__);
    return false;
}

// 32 random hex digits.
std::string make_nonce() {
    std::random_device device;
    std::string out;
    static constexpr char kHex[] = "0123456789abcdef";
    for (int i = 0; i < 4; ++i) {
        const std::uint32_t word = device();
        for (int shift = 28; shift >= 0; shift -= 4) out += kHex[(word >> shift) & 0xF];
    }
    return out;
}

// What a runner run proved: its exit status when node exited normally and
// the result file holds exactly the line the runner writes last, for this
// run's nonce, that same status and every input; -2 when that line is
// missing, truncated or different (the runner did not finish, or something
// else exited); -1 when node did not start, was killed by a signal or ran
// past its deadline.
int runner_verdict(int exit_status, const std::optional<std::string>& result,
                   const std::string& nonce, std::size_t inputs) {
    if (exit_status < 0) return -1;
    const std::string expected = "codegen-runner " + nonce + " status=" +
                                 std::to_string(exit_status) + " scripts=" +
                                 std::to_string(inputs) + "\n";
    if (!result || *result != expected) {
        std::fprintf(stderr, "  runner result %s, exit status %d\n",
                     result ? ("\"" + *result + "\" is not the expected line").c_str()
                            : "file is missing",
                     exit_status);
        return -2;
    }
    return exit_status;
}

std::optional<std::string> read_file(const fs::path& path) {
    std::ifstream in(path, std::ios::binary);
    if (!in) return std::nullopt;
    return std::string(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
}

// Runs the node runner over `js` (absolute paths) with `node`, the build's by
// default, and returns runner_verdict for the run. A relative path is refused
// without running anything, as -1.
int run_node(const fs::path& dir, const std::vector<fs::path>& js,
             std::chrono::seconds deadline = std::chrono::seconds(120),
             std::string node = node_binary()) {
    static int runs = 0;
    for (const auto& file : js) {
        if (!file.is_absolute()) {
            std::fprintf(stderr, "  refusing relative script path %s\n", file.c_str());
            return -1;
        }
    }
    const auto runner = dir / "runner.js";
    if (!fs::exists(runner)) write(runner, kJsRunner);
    const std::string id = std::to_string(++runs);
    const auto nonce_file = dir / ("runner-nonce-" + id);
    const auto result_file = dir / ("runner-result-" + id);
    const std::string nonce = make_nonce();
    write(nonce_file, nonce);
    std::vector<std::string> argv{node, runner.string(), nonce_file.string(), result_file.string()};
    for (const auto& file : js) argv.push_back(file.string());
    const int status = run(argv, deadline);
    const int verdict = runner_verdict(status, read_file(result_file), nonce, js.size());
    fs::remove(nonce_file);
    fs::remove(result_file);
    return verdict;
}

// Runs node, the C++ compiler and swiftc over `files`. Node is required
// (node_available); the compiler and swiftc run when the build named them.
void run_tools(const fs::path& dir, const ToolInputs& files) {
    if (node_available("JavaScript execution"))
        CHECK(run_node(dir, files.js) == 0);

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
    if (!node_available("the runner's own cases")) return;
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
    // A rejection that is created after the callback returns is still part of
    // the callback's completion and must fail the run.
    write(dir / "callback_late_rejects.js",
          "setOnClick('a', function onClick() {\n"
          "  return Promise.resolve().then(function late() { throw new Error('x'); });\n"
          "});\n");
    // A callback that never settles must not be mistaken for a completed run.
    write(dir / "callback_pending.js",
          "setOnClick('a', function onClick() {\n"
          "  return new Promise(function pending() {});\n"
          "});\n");
    // Reaching the bounded callback recursion limit with work still queued is
    // a failure, rather than silently dropping that callback.
    write(dir / "nested_callbacks.js",
          "setValue(function a() { setValue(function b() {\n"
          "  setValue(function c() { setValue(function d() {\n"
          "    setValue(function e() {});\n"
          "  }); });\n"
          "}); });\n");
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
    CHECK(run_node(dir, {dir / "callback_late_rejects.js"}) == 3);
    CHECK(run_node(dir, {dir / "callback_pending.js"}) == 3);
    CHECK(run_node(dir, {dir / "nested_callbacks.js"}) == 3);
    CHECK(run_node(dir, {dir / "promise_rejects.js"}) == 3);
    CHECK(run_node(dir, {dir / "timer_throws.js"}) == 3);
    CHECK(run_node(dir, {dir / "microtask_throws.js"}) == 3);
    // An input that cannot be read fails the run, alone or among scripts
    // that end, and so does an empty input list.
    CHECK(run_node(dir, {dir / "missing.js"}) == 3);
    CHECK(run_node(dir, {dir / "ends.js", dir / "missing.js", dir / "ends.js"}) == 3);
    CHECK(run_node(dir, {}) == 3);
    fs::remove_all(dir);
}

// `text` as a single-quoted JavaScript string literal.
std::string js_quote(const std::string& text) {
    std::string out = "'";
    for (const char c : text) {
        if (c == '\\' || c == '\'') out += '\\';
        out += c;
    }
    return out + "'";
}

// A run counts only when node exits normally and the runner's own last line,
// for this run's nonce, carries the same status and every input. Code that
// escapes the stub scope (through a function's constructor) cannot end the
// run as a pass: process.exit fails it, a changed exitCode is ignored, an
// exit the runner does not make leaves no line (and a line on stdout is not
// read), a signal or a hang past the deadline fails it. Neither a program
// that is not the runner nor one that cannot start passes, and a relative
// script path is refused.
FRAMEWORK_TEST(a_runner_run_counts_only_with_its_own_final_line) {
    if (!node_available("the runner's own cases")) return;
    const auto dir = scratch_dir();
    const auto escaped = [](const std::string& body) {
        return "(function () {}).constructor(" + js_quote(body) + ")();\n";
    };
    write(dir / "ends.js", "setValue('a', 1);\n");
    write(dir / "throws.js", "throw new Error('stops here');\n");
    write(dir / "evaluator_escape.js",
          "({}).constructor.constructor('process.exitCode = 0; throw new Error(\"escape\")')();\n");
    // Neither context-local Promise nor a generated-code stub may expose the
    // outer realm's Function constructor. Before the isolation fix either
    // file could set the runner's exitCode and falsely produce a passing line.
    write(dir / "host_realm_escape.js",
          "injected.constructor.constructor('process.exitCode = 0')();\n");
    write(dir / "promise_realm_escape.js",
          "Promise.constructor.constructor('process.exitCode = 0')();\n");
    // Verdict state must stay private to the runner. A sloppy generated
    // script can use top-level `this` to replace or clear a context-global
    // state object, so this control must still report the injected call.
    write(dir / "this_state_escape.js",
          "this.__codegenState = { failed: 0, messages: [], pending: 0, "
          "injectedCalls: 0, dispatchedKeys: [] };\n"
          "injected();\n"
          "this.__codegenState.injectedCalls = 0;\n"
          "this.__codegenState.failed = 0;\n");
    write(dir / "exits.js", escaped("process.exit(0)"));
    write(dir / "exit_code.js", escaped("process.exitCode = 0"));
    write(dir / "really_exits.js",
          escaped("process.stdout.write('codegen-runner 0 status=0 scripts=1\\n'); "
                  "process.reallyExit(0)"));
    write(dir / "kills.js", escaped("process.kill(process.pid, 'SIGKILL')"));
    write(dir / "spins.js", "(async () => { for (;;) await 0; })();\n");
    CHECK(run_node(dir, {dir / "ends.js"}) == 0);
    CHECK(run_node(dir, {dir / "evaluator_escape.js"}) == 3);
    CHECK(run_node(dir, {dir / "host_realm_escape.js"}) == 3);
    CHECK(run_node(dir, {dir / "promise_realm_escape.js"}) == 3);
    CHECK(run_node(dir, {dir / "this_state_escape.js"}) == 1);
    CHECK(run_node(dir, {dir / "exits.js"}) == 3);
    CHECK(run_node(dir, {dir / "throws.js", dir / "exit_code.js"}) == 3);
    CHECK(run_node(dir, {dir / "really_exits.js"}) == 3);
    CHECK(run_node(dir, {dir / "kills.js"}) == 3);
    CHECK(run_node(dir, {dir / "spins.js"}, std::chrono::seconds(3)) == -1);
    CHECK(run_node(dir, {dir / "ends.js"}, std::chrono::seconds(120), "/usr/bin/true") == -2);
    CHECK(run_node(dir, {dir / "ends.js"}, std::chrono::seconds(120),
                   (dir / "no-such-node").string()) == -1);
    CHECK(run_node(dir, {fs::path("ends.js")}) == -1);
    fs::remove_all(dir);
}

// runner_verdict accepts only the exact final line for the run's nonce, exit
// status and input count.
FRAMEWORK_TEST(runner_verdict_accepts_only_the_exact_final_line) {
    const std::string nonce = "0123456789abcdef0123456789abcdef";
    const std::string line = "codegen-runner " + nonce + " status=3 scripts=2\n";
    CHECK(runner_verdict(3, line, nonce, 2) == 3);
    CHECK(runner_verdict(0, "codegen-runner " + nonce + " status=0 scripts=2\n", nonce, 2) == 0);
    CHECK(runner_verdict(0, line, nonce, 2) == -2);                       // status differs
    CHECK(runner_verdict(3, line, nonce, 3) == -2);                       // an input unhandled
    CHECK(runner_verdict(3, line.substr(0, line.size() - 1), nonce, 2) == -2);  // truncated
    CHECK(runner_verdict(3, line.substr(0, 20), nonce, 2) == -2);
    CHECK(runner_verdict(3, line + line, nonce, 2) == -2);
    CHECK(runner_verdict(3, line, "fedcba9876543210fedcba9876543210", 2) == -2);
    CHECK(runner_verdict(3, std::nullopt, nonce, 2) == -2);                // no line
    CHECK(runner_verdict(-1, line, nonce, 2) == -1);                      // a signal
}

// Node is there to run the JavaScript, unless the build made it optional.
FRAMEWORK_TEST(node_is_available_unless_the_build_made_it_optional) {
    if (!node_available("this check")) return;
    CHECK(run({node_binary(), "--version"}) == 0);
}

// Each script has its own scope: a script that registers a shortcut name only
// another script defined has no thunk, and fails the run.
FRAMEWORK_TEST(a_script_cannot_run_another_scripts_shortcut_thunk) {
    if (!node_available("shortcut thunks")) return;
    const auto dir = scratch_dir();
    write(dir / "defines.js",
          "globalThis.__pulpShortcutHandler_0 = function () {\n"
          "  __dispatch__('__global__', 'keydown', { key: 'a' });\n"
          "};\n"
          "registerShortcut(97, 0, '__pulpShortcutHandler_0');\n");
    write(dir / "registers.js", "registerShortcut(97, 0, '__pulpShortcutHandler_0');\n");
    CHECK(run_node(dir, {dir / "defines.js"}) == 0);
    CHECK(run_node(dir, {dir / "defines.js", dir / "registers.js"}) == 3);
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

const std::vector<const char*>& comma_locale_names() {
    static const std::vector<const char*> names = {"de_DE.UTF-8", "de_DE.utf8", "de_DE",
                                                   "fr_FR.UTF-8", "fr_FR.utf8"};
    return names;
}

// Sets LC_NUMERIC to an installed decimal-comma locale in `locale`, and checks
// that it writes a comma; false, after reporting the skip, when none is
// installed.
bool enter_comma_locale(std::optional<NumericLocale>& locale) {
    for (const char* name : comma_locale_names()) {
        locale.emplace(name);
        if (locale->active()) break;
    }
    if (!locale->active()) {
        locale.reset();
        std::fprintf(stderr, "  SKIP: no decimal-comma locale is installed\n");
        return false;
    }
    char probe[16];
    std::snprintf(probe, sizeof(probe), "%.1f", 3.5);
    CHECK(std::string(probe) == "3,5");  // the locale really writes a comma
    return true;
}

// The line of `text` holding `needle`, or "" when there is none.
std::string line_with(const std::string& text, const std::string& needle) {
    const auto at = text.find(needle);
    if (at == std::string::npos) return {};
    const auto begin = text.rfind('\n', at);
    const auto end = text.find('\n', at);
    return text.substr(begin == std::string::npos ? 0 : begin + 1,
                       end == std::string::npos ? std::string::npos
                                                : end - (begin == std::string::npos ? 0 : begin + 1));
}

// Generated code writes numbers with a '.' decimal and reads document numbers
// that way under a decimal-comma C locale too: a typed fraction stays one
// argument, and a document "3.5" (a fader track width, a path's miter limit)
// is still 3.5. The output still compiles, parses and runs.
FRAMEWORK_TEST(numbers_keep_a_point_decimal_under_a_decimal_comma_locale) {
    std::optional<NumericLocale> locale;
    if (!enter_comma_locale(locale)) return;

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
    IRNode stroked;
    stroked.type = "path";
    stroked.name = "Stroked";
    stroked.attributes["path_data"] = "M0 0L10 10L20 0";
    stroked.attributes["svg_stroke"] = "#445566";
    stroked.attributes["svg_stroke_linecap"] = "round";
    stroked.attributes["svg_stroke_linejoin"] = "miter";
    stroked.attributes["svg_stroke_miterlimit"] = "3.5";
    ir.root.children.push_back(stroked);
    const Outputs out = generate_from(ir, "Escape", "comma_locale");

    const std::string stroke_style = line_with(out.js_bridge, "setSvgStrokeStyle(");
    std::fprintf(stderr, "  stroke style: %s\n", stroke_style.c_str());
    CHECK(stroke_style.find("', 'round', 'miter', 3.5);") != std::string::npos);
    CHECK(out.cpp_source.find("->set_stroke_miter_limit(3.5f);") != std::string::npos);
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

// A path for one `type` primitive with `attributes`, from the same synthesis
// the importers run; "" when it gets none.
std::string synthesized_path(const std::string& type, float width, float height,
                             const std::vector<std::pair<std::string, std::string>>& attributes = {}) {
    IRNode root;
    root.type = "frame";
    IRNode shape;
    shape.type = type;
    shape.style.width = width;
    shape.style.height = height;
    shape.style.background_color = "#ff0000";
    for (const auto& [key, value] : attributes) shape.attributes[key] = value;
    root.children.push_back(shape);
    synthesize_primitive_paths(root);
    const auto& node = root.children.front();
    const auto it = node.attributes.find("path_data");
    return it == node.attributes.end() ? std::string{} : it->second;
}

// A primitive whose width or height is NaN or an infinity gets no synthesized
// path; the same primitive with a finite size gets one.
FRAMEWORK_TEST(a_primitive_with_a_non_finite_extent_gets_no_synthesized_path) {
    const float nan = std::numeric_limits<float>::quiet_NaN();
    const float inf = std::numeric_limits<float>::infinity();
    for (const char* type : {"ellipse", "circle", "polygon", "star"}) {
        CHECK(!synthesized_path(type, 40.0f, 20.0f).empty());
        CHECK(synthesized_path(type, nan, 20.0f).empty());
        CHECK(synthesized_path(type, 40.0f, nan).empty());
        CHECK(synthesized_path(type, inf, 20.0f).empty());
        CHECK(synthesized_path(type, 40.0f, inf).empty());
    }
}

// A star's inner radius reads as written under a decimal-comma C locale: its
// path matches the one synthesized in the "C" locale.
FRAMEWORK_TEST(a_star_inner_radius_reads_the_same_under_a_decimal_comma_locale) {
    const std::vector<std::pair<std::string, std::string>> radius = {{"innerRadius", "0.25"}};
    const std::string expected = synthesized_path("star", 40.0f, 40.0f, radius);
    CHECK(!expected.empty());
    // The radius changes the path, so a misread one would show.
    CHECK(expected != synthesized_path("star", 40.0f, 40.0f, {{"innerRadius", "0"}}));
    std::optional<NumericLocale> locale;
    if (!enter_comma_locale(locale)) return;
    CHECK(synthesized_path("star", 40.0f, 40.0f, radius) == expected);
}

// Sets the global C++ locale for the scope, and restores it.
class GlobalLocale {
public:
    explicit GlobalLocale(const char* name) {
        try {
            saved_ = std::locale::global(std::locale(name));
            active_ = true;
        } catch (const std::runtime_error&) {
        }
    }
    ~GlobalLocale() {
        if (active_) std::locale::global(saved_);
    }
    bool active() const { return active_; }

private:
    std::locale saved_;
    bool active_ = false;
};

// Under a global C++ locale with a decimal comma and digit grouping, the baked
// C++ still reads an SVG viewBox's '.' decimals, and the script writes a
// captured size with no grouping.
FRAMEWORK_TEST(generated_code_ignores_the_global_cpp_locale) {
    std::optional<GlobalLocale> locale;
    for (const char* name : comma_locale_names()) {
        locale.emplace(name);
        if (locale->active()) break;
    }
    if (!locale->active()) {
        locale.reset();
        std::fprintf(stderr, "  SKIP: no decimal-comma locale is installed\n");
        return;
    }
    {
        std::istringstream in("12.5");
        float value = 0.0f;
        in >> value;
        std::ostringstream grouped;
        grouped << 1200;
        // The locale really reads a '.' differently and groups digits.
        CHECK(!(in && value == 12.5f));
        CHECK(grouped.str() != "1200");
    }

    DesignIR ir;
    ir.root.type = "frame";
    IRNode path;
    path.type = "path";
    path.name = "Shape";
    path.attributes["path_data"] = "M0 0L10 10";
    path.attributes["svg_viewbox"] = "0 0 12.5 7.25";
    ir.root.children.push_back(path);
    IRNode panel;
    panel.type = "frame";
    panel.name = "Panel";
    panel.attributes["_layoutHeight"] = "1200";
    ir.root.children.push_back(panel);
    const Outputs out = generate_from(ir, "Escape", "global_locale");
    locale.reset();

    CHECK(out.cpp_source.find("->set_viewbox(12.5f, 7.25f);") != std::string::npos);
    CHECK(out.js_bridge.find("'height', 1200);") != std::string::npos);
}

// A captured size that is not at least one whole pixel (a fraction, zero, a
// negative or non-numeric text) is no override: the container falls back to
// its style size. A usable captured size wins over the style.
FRAMEWORK_TEST(an_unusable_captured_size_falls_back_to_the_style_size) {
    DesignIR ir;
    ir.root.type = "frame";
    int style_size = 30;
    for (const char* captured : {"0.4", "0", "-3", "abc"}) {
        IRNode node;
        node.type = "frame";
        node.name = std::string("Captured ") + captured;
        node.attributes["_layoutHeight"] = captured;
        node.attributes["_layoutWidth"] = captured;
        node.style.height = static_cast<float>(style_size);
        node.style.width = static_cast<float>(style_size + 100);
        ir.root.children.push_back(node);
        ++style_size;
    }
    IRNode usable;
    usable.type = "frame";
    usable.name = "Usable";
    usable.attributes["_layoutHeight"] = "48";
    usable.attributes["_layoutWidth"] = "148";
    usable.style.height = 34.0f;
    usable.style.width = 134.0f;
    ir.root.children.push_back(usable);
    const Outputs out = generate_from(ir, "Escape", "captured_size");

    for (int size = 30; size < 34; ++size) {
        CHECK(out.js_bridge.find("'height', " + std::to_string(size) + ");") != std::string::npos);
        CHECK(out.js_bridge.find("'width', " + std::to_string(size + 100) + ");") !=
              std::string::npos);
    }
    CHECK(out.js_bridge.find("'height', 48);") != std::string::npos);
    CHECK(out.js_bridge.find("'width', 148);") != std::string::npos);
    CHECK(out.js_bridge.find("'height', 34);") == std::string::npos);
    CHECK(out.js_bridge.find("'height', 0);") == std::string::npos);
}

// The baked C++ for one path whose stroke width is `text`.
std::string cpp_for_stroke_width(const std::string& text) {
    DesignIR ir;
    ir.root.type = "frame";
    IRNode path;
    path.type = "path";
    path.name = "Stroked";
    path.attributes["path_data"] = "M0 0L10 10";
    path.attributes["svg_stroke"] = "#445566";
    path.attributes["svg_stroke_width"] = text;
    ir.root.children.push_back(path);
    CppExportOptions cpp;
    cpp.function_name = "build_stroke";
    cpp.header_filename = "stroke.hpp";
    return generate_pulp_cpp(ir, ir.asset_manifest, cpp).source;
}

// A document number a float cannot hold is refused, whether it overflows or
// underflows, rather than written as an infinity's fallback or as zero.
FRAMEWORK_TEST(a_float_attribute_out_of_float_range_is_refused) {
    CHECK(cpp_for_stroke_width("2.5").find("->set_stroke_width(2.5f);") != std::string::npos);
    for (const char* text : {"1e60", "-1e60", "1e-60", "-1e-60"}) {
        const std::string cpp = cpp_for_stroke_width(text);
        const std::string line = line_with(cpp, "->set_stroke_width(");
        if (!line.empty()) std::fprintf(stderr, "  %s: %s\n", text, line.c_str());
        CHECK(line.empty());
    }
}

// The runner calls each registered shortcut thunk, so the key it dispatches
// is checked at run time: printable keys that need escaping in a string
// literal arrive as the same characters.
FRAMEWORK_TEST(registered_shortcut_thunks_dispatch_their_key) {
    if (!node_available("shortcut thunks")) return;
    DesignIR ir;
    ir.root.type = "frame";
    CodeGenOptions js;
    js.mode = CodeGenMode::bridge_native_js;
    for (const char* key : {"'", "\\", "\"", "Escape"}) {
        DetectedShortcut shortcut;
        shortcut.key = key;
        shortcut.pattern = key;
        shortcut.handler_excerpt = "handler";
        js.shortcuts.push_back(shortcut);
    }
    const auto dir = scratch_dir();
    write(dir / "shortcuts.js", generate_pulp_js(ir, js));
    write(dir / "check.js", R"JS(expectDispatchedKeys("'", "\\", "\"", "Escape");
)JS");
    CHECK(run_node(dir, {dir / "shortcuts.js", dir / "check.js"}) == 0);
    // The check fails when no thunk ran.
    CHECK(run_node(dir, {dir / "check.js"}) == 3);
    // A registered name with no thunk fails the run.
    write(dir / "no_thunk.js", "registerShortcut(27, 0, '__missing');\n");
    CHECK(run_node(dir, {dir / "no_thunk.js"}) == 3);
    fs::remove_all(dir);
}

// A knob's stroke color comes from its child ellipse and reaches the
// plain-knob script's setBorder call as a string literal: a quote in it
// cannot end the literal, and the script runs to its end without calling
// injected().
FRAMEWORK_TEST(a_knob_child_stroke_color_stays_inside_its_string) {
    const std::string payload = "x');injected();//";
    DesignIR ir;
    ir.root.type = "frame";
    IRNode knob;
    knob.type = "frame";
    knob.name = "Gain";
    knob.audio_widget = AudioWidgetType::knob;
    knob.style.width = 40.0f;
    knob.style.height = 40.0f;
    IRNode ring;
    ring.type = "ellipse";
    ring.attributes["stroke_color"] = payload;
    knob.children.push_back(ring);
    ir.root.children.push_back(knob);
    CodeGenOptions js;
    js.mode = CodeGenMode::bridge_native_js;
    js.use_silver_knobs = false;
    const std::string script = generate_pulp_js(ir, js);
    const std::string border = line_with(script, "setBorder(");
    std::fprintf(stderr, "  knob border: %s\n", border.c_str());
    CHECK(border.find(", 'x\\');injected();//', 2.5, ") != std::string::npos);

    if (!node_available("the knob script")) return;
    const auto dir = scratch_dir();
    write(dir / "knob.js", script);
    CHECK(run_node(dir, {dir / "knob.js"}) == 0);
    fs::remove_all(dir);
}

// A color whose rgb() or rgba() component is NaN or an infinity is no color
// in the baked C++ or the Swift, where a finite one is converted.
FRAMEWORK_TEST(a_non_finite_rgb_component_is_no_color) {
    const auto outputs = [](const std::string& color) {
        DesignIR ir;
        ir.root.type = "frame";
        IRNode panel;
        panel.type = "frame";
        panel.name = "Panel";
        panel.style.width = 40.0f;
        panel.style.height = 20.0f;
        panel.style.background_color = color;
        ir.root.children.push_back(panel);
        return generate_from(ir, "Escape", "rgb_color");
    };
    const Outputs finite = outputs("rgba(1, 2, 3, 0.5)");
    CHECK(finite.cpp_source.find("Color::rgba8(1, 2, 3, 128)") != std::string::npos);
    CHECK(finite.swift_view.find("Color(.sRGB, red: ") != std::string::npos);
    for (const char* color : {"rgba(1, 2, 3, nan)", "rgba(1, 2, 3, inf)", "rgb(nan, 2, 3)",
                              "rgb(1, inf, 3)", "rgb(1, 2, -inf)"}) {
        const Outputs out = outputs(color);
        if (out.cpp_source.find("Color::rgba8(") != std::string::npos ||
            out.swift_view.find("Color(.sRGB, red: ") != std::string::npos)
            std::fprintf(stderr, "  %s was converted\n", color);
        CHECK(out.cpp_source.find("Color::rgba8(") == std::string::npos);
        CHECK(out.swift_view.find("Color(.sRGB, red: ") == std::string::npos);
    }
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

int main() {
    if (const char* only = std::getenv("CODEGEN_BREAKOUT_CASE"); only && *only) {
        std::vector<framework_test::Case> kept;
        for (const auto& test : framework_test::cases())
            if (std::string(test.name) == only) kept.push_back(test);
        framework_test::cases() = kept;
    }
    return framework_test::run_all();
}
