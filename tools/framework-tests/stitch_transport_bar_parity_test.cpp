// Parity gate for the Stitch transport-bar fixture: the synthetic
// fixtures/runtime-import/stitch/transport-bar.tsx is parsed by
// parse_stitch_react, mounted through the runtime-import bridge on a fixed
// clock, laid out at a fixed viewport, and compared with the committed
// references under fixtures/runtime-import/stitch/parity/. Both references
// were produced by this same pipeline, so a drift in the parser, the bridge, layout or the raster backend
// shows up as a difference rather than being absorbed.
//
//   normalized IR  the laid-out view tree as dump_layout_tree JSON (node kind,
//                  id, visibility, z-order, overflow, bounds), compared with
//                  layout_tree_snapshots_equivalent at kBoundsTolerancePx.
//   screenshot     a headless Skia raster at scale 1, compared pixel-wise with
//                  the reference PNG. The render must reach kMinSimilarity at
//                  a per-channel tolerance of kChannelTolerance, which absorbs
//                  glyph anti-aliasing across hosts and nothing structural.
//
// The controls prove the gate can fail: a removed fixture is refused, a
// structurally altered fixture changes the IR and falls below the screenshot
// threshold, and a retitled fixture changes the measured text boxes. A blank reference is refused as vacuous.

#include "framework_test.hpp"

#include <vellum/state/store.hpp>
#include <vellum/view/design_sources.hpp>
#include <vellum/view/js_engine.hpp>
#include <vellum/view/layout_snapshot.hpp>
#include <vellum/view/screenshot.hpp>
#include <vellum/view/screenshot_compare.hpp>
#include <vellum/view/script_engine.hpp>
#include <vellum/view/widget_bridge.hpp>

#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

using namespace vellum::view;
using vellum::state::StateStore;

namespace {

constexpr uint32_t kViewportWidth = 480;
constexpr uint32_t kViewportHeight = 340;
constexpr float kBoundsTolerancePx = 1.0f;
constexpr uint8_t kChannelTolerance = 8;
constexpr float kMinSimilarity = 0.998f;

#define require(expression) \
    do { \
        if (!(expression)) throw std::runtime_error("Required: " #expression); \
    } while (false)

std::string read_file(const std::string& path) {
    std::ifstream in(path, std::ios::binary);
    if (!in.good()) throw std::runtime_error("cannot read " + path);
    std::ostringstream ss;
    ss << in.rdbuf();
    return ss.str();
}

std::string fixture_path(const std::string& repo_root = VELLUM_REPO_ROOT) {
    return repo_root + "/fixtures/runtime-import/stitch/transport-bar.tsx";
}

std::string reference_dir() {
    return std::string(VELLUM_REPO_ROOT) + "/fixtures/runtime-import/stitch/parity/";
}

std::string replace_once(std::string text, const std::string& from, const std::string& to) {
    const auto at = text.find(from);
    if (at == std::string::npos) throw std::runtime_error("control anchor missing: " + from);
    return text.replace(at, from.size(), to);
}

const char* minimal_host_react_dom_shim() {
    return R"JS(
(function(){
  function flatten(input, out) {
    if (input == null || input === false || input === true) return;
    if (Array.isArray(input)) {
      for (var i = 0; i < input.length; i++) flatten(input[i], out);
      return;
    }
    out.push(input);
  }

  function createElement(type, props) {
    var children = [];
    for (var i = 2; i < arguments.length; i++) flatten(arguments[i], children);
    return { type: type, props: props || {}, children: children };
  }

  function cssValue(key, value) {
    if (value == null) return "";
    if (typeof value === "number") {
      if (key === "flexGrow" || key === "flexShrink" || key === "opacity" ||
          key === "zIndex" || key === "lineHeight") {
        return String(value);
      }
      return String(value) + "px";
    }
    return String(value);
  }

  function applyProps(el, props) {
    props = props || {};
    for (var key in props) {
      if (key === "children" || key === "key") continue;
      var value = props[key];
      if (key === "style" && value) {
        for (var styleKey in value) el.style[styleKey] = cssValue(styleKey, value[styleKey]);
      } else if (key === "ref" && value) {
        value.current = el;
      } else if (key === "className") {
        el.setAttribute("class", String(value));
      } else if (key.slice(0, 2) === "on") {
        el["__" + key] = value;
      } else if (value === true) {
        el.setAttribute(key, "");
      } else if (value !== false && value != null) {
        el.setAttribute(key, String(value));
      }
    }
  }

  function renderNode(node) {
    if (node == null || node === false || node === true) return null;
    if (typeof node === "string" || typeof node === "number") {
      return document.createTextNode(String(node));
    }
    if (typeof node.type === "function") {
      var props = Object.assign({}, node.props || {});
      props.children = node.children;
      return renderNode(node.type(props));
    }
    var el = document.createElement(node.type === globalThis.React.Fragment ? "span" : node.type);
    applyProps(el, node.props);
    for (var i = 0; i < node.children.length; i++) {
      var child = renderNode(node.children[i]);
      if (child) el.appendChild(child);
    }
    return el;
  }

  var effects = [];
  globalThis.React = {
    Fragment: "__fragment",
    createElement: createElement,
    useCallback: function(fn) { return fn; },
    useEffect: function(fn) { effects.push(fn); },
    useMemo: function(fn) { return fn(); },
    useRef: function(value) { return { current: value == null ? null : value }; },
    useState: function(initial) {
      var value = initial;
      return [value, function(next) { value = (typeof next === "function") ? next(value) : next; }];
    }
  };
  globalThis.ReactDOM = {
    createRoot: function(mount) {
      return {
        render: function(element) {
          var node = renderNode(element);
          if (node) mount.appendChild(node);
          for (var i = 0; i < effects.length; i++) effects[i]();
        }
      };
    },
    flushSync: function(fn) { return fn(); }
  };
})();
)JS";
}

struct Observation {
    std::string layout_json;
    std::vector<uint8_t> png;
};

// Mounts `tsx` through parse_stitch_react on a fixed clock and observes it.
Observation observe(const std::string& tsx, bool render) {
    auto bundle = parse_stitch_react(tsx);
    require(bundle.has_value());
    const std::string runtime_js(bundle->assets.front().data.begin(), bundle->assets.front().data.end());

    ScriptEngine engine(JsEngineType::quickjs);
    View root;
    StateStore store;
    WidgetBridge bridge(engine, root, store);
    // The fixture animates from performance.now(); a fixed clock makes the
    // meter bars, and so the pixels, a function of the fixture alone.
    engine.evaluate("globalThis.performance = { now: function() { return 1000; } };");
    bridge.load_script(minimal_host_react_dom_shim());
    bridge.load_script(runtime_js);
    bridge.service_frame_callbacks();
    require(root.child_count() > 0);

    root.set_bounds({0, 0, static_cast<float>(kViewportWidth), static_cast<float>(kViewportHeight)});
    root.layout_children();

    Observation out;
    out.layout_json = dump_layout_tree(root, {.surface = "stitch-runtime-import",
                                              .fixture = "transport-bar",
                                              .viewport_width = static_cast<float>(kViewportWidth),
                                              .viewport_height = static_cast<float>(kViewportHeight)});
    if (render) {
        out.png = render_to_png(root, kViewportWidth, kViewportHeight, 1.0f, ScreenshotBackend::skia);
    }
    return out;
}

bool layout_matches(const std::string& actual, const std::string& expected, LayoutTreeDiff* diff = nullptr) {
    return layout_tree_snapshots_equivalent(actual, expected,
                                            {.numeric_bounds_px = kBoundsTolerancePx}, diff);
}

// This verifier never writes references. A generation override left in the
// environment of a CI run would otherwise let a mismatched or invalid reference
// pass unchecked, so its presence fails both verdicts below.
constexpr const char* kGenerationOverride = "VELLUM_STITCH_PARITY_WRITE_DIR";

bool generation_override_set() {
    const char* value = std::getenv(kGenerationOverride);
    if (!value || !*value) return false;
    std::fprintf(stderr, "  %s is set; the parity verifier does not generate references and fails closed\n",
                 kGenerationOverride);
    return true;
}

std::vector<uint8_t> read_png(const std::string& path) {
    const std::string bytes = read_file(path);
    return std::vector<uint8_t>(bytes.begin(), bytes.end());
}

// The normalized-IR verdict: true only when the laid-out tree matches the
// committed reference and is not a vacuous snapshot.
bool ir_verdict(const Observation& obs) {
    if (generation_override_set()) return false;
    const std::string expected = read_file(reference_dir() + "transport-bar.normalized-ir.json");
    LayoutTreeDiff diff;
    const bool same = layout_matches(obs.layout_json, expected, &diff);
    for (const auto& message : diff.messages) std::fprintf(stderr, "  ir: %s\n", message.c_str());
    // A snapshot of an empty or one-node tree would pass vacuously.
    std::size_t nodes = 0;
    for (auto at = obs.layout_json.find("\"kind\""); at != std::string::npos;
         at = obs.layout_json.find("\"kind\"", at + 1)) ++nodes;
    return same && nodes >= 10;
}

// The screenshot verdict: both frames show content and the render is within
// threshold of the reference.
bool screenshot_verdict(const Observation& obs) {
    if (generation_override_set()) return false;
    if (obs.png.empty()) return false;
    const auto reference = read_png(reference_dir() + "transport-bar.reference.png");
    // The reference must show something: a blank frame matches a blank frame.
    const auto stats = analyze_screenshot_content(reference);
    if (!stats.valid || !stats.passes_content_floor()) return false;
    if (!analyze_screenshot_content(obs.png).passes_content_floor()) return false;
    const auto cmp = compare_screenshots(reference, obs.png, kChannelTolerance);
    if (!cmp.valid) return false;
    std::fprintf(stderr, "  screenshot similarity %.5f (%u of %u pixels differ)\n",
                 static_cast<double>(cmp.similarity), cmp.diff_pixels, cmp.total_pixels);
    return cmp.similarity >= kMinSimilarity;
}

} // namespace

FRAMEWORK_TEST(stitch_transport_bar_normalized_ir_matches_the_reference) {
    const auto obs = observe(read_file(fixture_path()), true);
    CHECK(ir_verdict(obs));
}

FRAMEWORK_TEST(stitch_transport_bar_screenshot_matches_the_reference) {
    const auto obs = observe(read_file(fixture_path()), true);
    require(!obs.png.empty());
    CHECK(screenshot_verdict(obs));

    // The same pipeline twice on the same fixture is byte-stable.
    const auto again = observe(read_file(fixture_path()), true);
    CHECK(again.png == obs.png);
}

FRAMEWORK_TEST(stitch_transport_bar_gate_fails_closed_on_a_generation_override) {
    const auto obs = observe(read_file(fixture_path()), true);
    const char* previous = std::getenv(kGenerationOverride);
    const std::string saved = previous ? previous : "";
    unsetenv(kGenerationOverride);
    // Without the override the same observation passes both verdicts ...
    CHECK(ir_verdict(obs));
    CHECK(screenshot_verdict(obs));
    // ... and with it set, both fail and nothing is written.
    const auto scratch = std::filesystem::temp_directory_path() / "vellum-stitch-parity-override-control";
    std::filesystem::remove_all(scratch);
    setenv(kGenerationOverride, scratch.c_str(), 1);
    CHECK(!ir_verdict(obs));
    CHECK(!screenshot_verdict(obs));
    CHECK(!std::filesystem::exists(scratch));
    if (previous) setenv(kGenerationOverride, saved.c_str(), 1);
    else unsetenv(kGenerationOverride);
}

FRAMEWORK_TEST(stitch_transport_bar_gate_rejects_a_removed_or_altered_fixture) {
    const std::string tsx = read_file(fixture_path());
    const std::string expected_ir = read_file(reference_dir() + "transport-bar.normalized-ir.json");
    const auto reference = read_png(reference_dir() + "transport-bar.reference.png");

    // Removed: fixture_path() on a checkout without the fixture is refused,
    // the same read the gate performs, so a removed fixture cannot pass.
    bool refused = false;
    try {
        (void)read_file(fixture_path(std::string(VELLUM_REPO_ROOT) + "/no-such-checkout"));
    } catch (const std::runtime_error&) {
        refused = true;
    }
    CHECK(refused);
    CHECK(!parse_stitch_react("").has_value());

    // Structurally altered (both slider controls removed): the IR differs and
    // the render falls below the screenshot threshold.
    auto slider = [](const char* name, const char* setter) {
        return std::string("<input\n            type=\"range\"\n            min={0}\n            max={1}\n"
                           "            step={0.01}\n            value={") + name +
               "}\n            onChange={(event) => " + setter +
               "(Number(event.currentTarget.value))}\n          />";
    };
    const std::string altered =
        replace_once(replace_once(tsx, slider("gain", "setGain"), ""), slider("position", "setPosition"), "");
    const auto structural = observe(altered, true);
    CHECK(!layout_matches(structural.layout_json, expected_ir));
    require(!structural.png.empty());
    const auto cmp = compare_screenshots(reference, structural.png, kChannelTolerance);
    require(cmp.valid);
    std::fprintf(stderr, "  altered-fixture similarity %.5f\n", static_cast<double>(cmp.similarity));
    CHECK(cmp.similarity < kMinSimilarity);

    // Retitled (one label changed): same controls, the measured text boxes differ.
    const auto retitled = observe(replace_once(tsx, ">Transport</h2>", ">Tempo and transport</h2>"), false);
    CHECK(!layout_matches(retitled.layout_json, expected_ir));

    // Unaltered still agrees, so the controls above fail for the alteration and not the harness.
    CHECK(layout_matches(observe(tsx, false).layout_json, expected_ir));
}

int main() { return framework_test::run_all(); }
