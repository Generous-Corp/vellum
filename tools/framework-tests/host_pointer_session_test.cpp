// The press, motion and release routing the SDL window host runs, driven
// without a window. A button held down blocks the stationary-hover settle
// however its press was routed: one an open overlay consumes, and one that
// lands on no view, hold it exactly as a delivered press does, until the
// release. A release the platform never delivered is caught from a motion's
// own button state.

#include "framework_test.hpp"

#include <vellum/view/accessibility_provider.hpp>
#include <vellum/canvas/recording_canvas.hpp>
#include <vellum/view/callout_box.hpp>
#include <vellum/view/design_fit_view.hpp>
#include <vellum/view/gesture.hpp>
#include <vellum/view/midi_learn_menu.hpp>
#include <vellum/view/text_editor.hpp>
#include <vellum/view/ui_components.hpp>
#include <cmath>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/view.hpp>

#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <functional>
#include <memory>
#include <new>

#if defined(__has_feature)
#if __has_feature(address_sanitizer)
#define SESSION_TEST_ASAN 1
#endif
#endif
#if defined(__SANITIZE_ADDRESS__) && !defined(SESSION_TEST_ASAN)
#define SESSION_TEST_ASAN 1
#endif

namespace {

using namespace vellum::view;

class Cell : public View {
public:
    void on_mouse_enter() override { ++enters; }
    void on_mouse_down(Point) override { ++presses; }
    void on_mouse_up(Point) override { ++releases; }
    void on_mouse_cancel(Point) override {
        ++cancels;
        if (on_cancel) on_cancel();
    }
    std::function<void()> on_cancel;
    int enters = 0;
    int presses = 0;
    int releases = 0;
    int cancels = 0;
};

bool has_press_record(View& root) {
    return !root.tree_interaction().pressed_targets.empty();
}

// A root whose own area is not a hit target, so a press there reaches nothing.
class OpenRoot : public View {
public:
    View* hit_test(Point p) override {
        View* hit = View::hit_test(p);
        return hit == this ? nullptr : hit;
    }
};

template <typename T>
T* add(View& parent, Rect bounds) {
    auto owned = std::make_unique<T>();
    T* raw = owned.get();
    raw->set_bounds(bounds);
    parent.add_child(std::move(owned));
    return raw;
}

// Observe the deferred menu on the same root canvas the host uses.
struct PopupCanvas : vellum::canvas::RecordingCanvas {
    Rect menu{};
    void fill_rounded_rect(float x, float y, float w, float h, float) override {
        const auto t = current_transform();
        menu = {t.a * x + t.c * y + t.e, t.b * x + t.d * y + t.f, t.a * w, t.d * h};
    }
};

void check_combo(View& root, ComboBox& combo, Point origin, float scale,
                 bool above, bool host) {
    combo.set_items({"one", "two", "three"});
    root.simulate_click({origin.x + 80 * scale, origin.y + 16 * scale});
    CHECK(combo.is_open());
    if (!combo.is_open()) return;
    float x = 0, y = 0, w = 0, h = 0;
    CHECK(combo.dropdown_window_rect(x, y, w, h));
    CHECK(combo.flips_up() == above);
    CHECK(std::abs(x - origin.x) < 0.01f);
    CHECK(std::abs(y - (origin.y + (above ? -74 : 30) * scale)) < 0.01f);
    CHECK(std::abs(w - 160 * scale) < 0.01f);
    CHECK(std::abs(h - 72 * scale) < 0.01f);

    PopupCanvas canvas;
    combo.paint(canvas);
    canvas.menu = {};
    View::paint_overlays(canvas, &root);
    CHECK(std::abs(canvas.menu.x - x) < 0.01f);
    CHECK(std::abs(canvas.menu.y - y) < 0.01f);
    CHECK(std::abs(canvas.menu.width - w) < 0.01f);
    CHECK(std::abs(canvas.menu.height - h) < 0.01f);

    const Point second{x + w / 2, y + h / 2};
    deliver_hover_move(root, second);
    CHECK(combo.hovered_index() == 1);
    if (host) {
        HostPointerSession session(root);
        CHECK(session.press(second, MouseButton::left, 0, 1));
        session.release(second, MouseButton::left, 0);
    } else {
        root.simulate_click(second);
    }
    CHECK(combo.selected() == 1);
    CHECK(!combo.is_open());
}

FRAMEWORK_TEST(fitted_dropdown_picks_the_second_painted_row_at_both_scales) {
    for (float scale : {0.71f, 1.5f}) {
        View root;
        root.set_bounds({0, 0, 1500, 1200});
        auto* fit = add<DesignFitView>(root, {20, 30, 800 * scale + 40, 600 * scale});
        fit->set_design_size(800, 600);
        fit->set_allow_upscale(true);
        fit->set_content(std::make_unique<View>());
        fit->layout_children();
        auto* box = add<ComboBox>(*fit->child_at(0), {100, 370, 160, 32});
        check_combo(root, *box, {40 + 100 * scale, 30 + 370 * scale}, scale, false, false);
    }
}

FRAMEWORK_TEST(nested_scales_flip_the_dropdown_inside_the_scrolled_viewport) {
    View root;
    root.set_bounds({0, 0, 1500, 1200});
    auto* scroll = add<ScrollView>(root, {200, 240, 500, 300});
    scroll->set_scale(1.5f);
    scroll->set_transform_origin(0, 0);
    scroll->set_direction(ScrollView::Direction::both);
    scroll->set_content_size({900, 900});
    scroll->scroll_by(40, 100, false);
    auto* panel = add<View>(*scroll, {60, 100, 400, 400});
    panel->set_scale(0.71f);  // about its center
    auto* box = add<ComboBox>(*panel, {100, 280, 160, 32});
    check_combo(root, *box, {200 + 1.5f * (20 + 200 - 71),
                             240 + 1.5f * (200 + 80 * 0.71f)}, 1.5f * 0.71f, true, true);
}

FRAMEWORK_TEST(transformed_popup_outside_its_panel_wins_over_a_sibling) {
    View root;
    root.set_bounds({12, 13, 900, 700});
    auto* panel = add<View>(root, {40, 60, 400, 60});
    panel->set_transform_origin(0, 0);
    panel->set_transform_matrix(1.5f, 0, 0, 1.5f, 8, 10);
    panel->set_translate(10, 20);
    auto* box = add<ComboBox>(*panel, {40, 10, 160, 32});
    add<Cell>(root, {0, 170, 600, 100});
    check_combo(root, *box, {118, 105}, 1.5f, false, false);
}

FRAMEWORK_TEST(context_menus_follow_the_source_through_scroll_and_scale) {
    for (bool midi : {false, true}) {
        View root;
        root.set_bounds({0, 0, 1000, 800});
        auto* pane = add<View>(root, {30, 50, 400, 300});
        pane->set_overflow(View::Overflow::scroll);
        pane->set_scale(1.5f);
        pane->set_transform_origin(0, 0);
        auto* field = add<TextEditor>(*pane, {80, 150, 160, 32});
        field->read_only = true;
        add<View>(*pane, {0, 400, 100, 100});
        CHECK(pane->set_scroll_offset(0, 100));
        if (midi) {
            MidiLearnTarget target;
            target.available = [] { return true; };
            attach_midi_learn_menu(*field, &root, 1, target);
        }
        const Point press{30 + 1.5f * (80 + 20), 50 + 1.5f * (150 - 100 + 10)};
        CHECK(dispatch_context_menu(root, press));
        auto* menu = dynamic_cast<ContextMenu*>(root.child_at(root.child_count() - 1));
        CHECK(menu != nullptr);
        if (!menu) continue;
        const auto box = menu->layout().box;
        CHECK(std::abs(box.x - press.x) < 0.01f);
        CHECK(std::abs(box.y - press.y) < 0.01f);
    }
}

FRAMEWORK_TEST(a_scrolling_root_does_not_scroll_the_popup_anchor_twice) {
    ScrollView root;
    root.set_bounds({0, 0, 600, 500});
    root.set_content_size({900, 900});
    root.set_direction(ScrollView::Direction::both);
    root.scroll_by(50, 80, false);
    auto* field = add<TextEditor>(root, {100, 180, 160, 32});
    field->read_only = true;
    CHECK(dispatch_context_menu(root, {60, 110}));
    auto* menu = dynamic_cast<ContextMenu*>(root.child_at(root.child_count() - 1));
    CHECK(menu != nullptr);
    if (!menu) return;
    const auto box = menu->layout().box;
    const auto painted = menu->painted_bounds_in_root();
    CHECK(painted.x + box.x == 60);
    CHECK(painted.y + box.y == 110);
    auto* callout = AnchoredCallout::show(&root, {50, 100, 160, 32}, std::make_unique<View>());
    const auto frame = callout->painted_bounds_in_root();
    CHECK(frame.x == 0 && frame.y == 0);
}

FRAMEWORK_TEST(a_scaled_popover_accepts_its_visible_overflow_above_a_sibling) {
    View root;
    root.set_bounds({0, 0, 600, 500});
    auto* panel = add<View>(root, {50, 20, 100, 50});
    panel->set_transform_origin(0, 0);
    panel->set_scale(1.5f);
    panel->set_overflow(View::Overflow::visible);
    auto* row = add<Cell>(*panel, {10, 60, 80, 20});
    row->set_transform_origin(0, 0);
    row->set_scale(2);
    auto* sibling = add<Cell>(root, {0, 100, 400, 100});
    panel->claim_overlay();
    root.simulate_click({275, 155});
    CHECK(row->presses == 1);
    CHECK(sibling->presses == 0);
}

FRAMEWORK_TEST(translated_scroll_pane_paints_at_its_hit_position) {
    struct Probe final : Cell {
        Point origin{};
        void paint(vellum::canvas::Canvas& c) override {
            auto t = c.current_transform();
            origin = {t.e, t.f};
        }
    };
    View root;
    root.set_bounds({0, 0, 500, 400});
    auto* scroll = add<ScrollView>(root, {20, 10, 300, 300});
    scroll->set_translate(60, 0);
    scroll->set_transform_matrix(1, 0, 0, 1, 0, 25);
    auto* cell = add<Probe>(*scroll, {10, 10, 40, 30});
    vellum::canvas::RecordingCanvas canvas;
    scroll->paint_all(canvas);
    CHECK(cell->origin.x == 90);
    CHECK(cell->origin.y == 45);
    root.simulate_click({cell->origin.x + 20, cell->origin.y + 15});
    CHECK(cell->presses == 1);
}

ComboBox* rotated_combo(View& root, Point position) {
    root.set_bounds({0, 0, 500, 400});
    auto* combo = add<ComboBox>(root, {position.x, position.y, 160, 28});
    combo->set_transform_origin(0, 0);
    combo->set_rotation(45);
    combo->set_items({"one", "two", "three"});
    combo->restore_open_state();
    return combo;
}

FRAMEWORK_TEST(empty_corner_of_a_rotated_menu_passes_through_to_the_sibling) {
    View root;
    auto* combo = rotated_combo(root, {100, 100});
    auto* sibling = add<Cell>(root, {175, 115, 20, 20});
    const Point corner{185, 125};
    float x, y, w, h;
    CHECK(combo->dropdown_window_rect(x, y, w, h));
    CHECK((Rect{x, y, w, h}.contains(corner)));
    deliver_hover_move(root, corner);
    CHECK(sibling->is_hovered());
    HostPointerSession session(root);
    CHECK(session.press(corner, MouseButton::left, 0, 1));
    session.release(corner, MouseButton::left, 0);
    CHECK(sibling->presses == 1);
}

FRAMEWORK_TEST(rotated_dropdown_flips_to_keep_the_far_edge_on_screen) {
    View root;
    auto* combo = rotated_combo(root, {240, 280});
    CHECK(combo->flips_up());
    float x, y, w, h;
    CHECK(combo->dropdown_window_rect(x, y, w, h));
    CHECK(x >= 0 && y >= 0 && x + w <= 500 && y + h <= 400);
    // Row two of the flipped menu is at (120, -38) in control space.
    const float unit = std::sqrt(0.5f);
    root.simulate_click({240 + 158 * unit, 280 + 82 * unit});
    CHECK(combo->selected() == 1);
}

FRAMEWORK_TEST(the_thumb_of_a_scrolled_pane_follows_the_pointer) {
    View root;
    root.set_bounds({0, 0, 400, 300});
    auto* pane = add<ScrollView>(root, {40, 30, 200, 100});
    pane->set_content_size({200, 400});
    pane->scroll_by(0, 150, false);
    // The thumb is 25 high on a 100 high track and now covers 37.5 to 62.5.
    HostPointerSession session(root);
    CHECK(session.press({235, 75}, MouseButton::left, 0, 1));
    CHECK(pane->target_scroll_y() == 150);  // on the thumb, so it did not jump
    session.motion({235, 100}, 0);
    session.release({235, 100}, MouseButton::left, 0);
    CHECK(std::abs(pane->scroll_y() - 250) < 0.01f);  // 25 of 75 is a third of 300
}

FRAMEWORK_TEST(a_press_an_overlay_consumes_holds_hover_until_release) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    Cell* a = add<Cell>(root, {0, 0, 100, 100});
    Cell* b = add<Cell>(root, {100, 0, 100, 100});
    View* popup = add<View>(root, {150, 0, 50, 50});
    HostPointerSession session(root);

    deliver_hover_move(root, {50, 50});
    CHECK(a->is_hovered());
    popup->set_overlay_consumes_outside_click(true);
    popup->claim_overlay();

    // The press lands outside the popup and is spent on dismissing it.
    CHECK(!session.press({50, 50}, MouseButton::left, 0, 1));
    CHECK(a->presses == 0);
    b->set_bounds({0, 0, 100, 100});
    CHECK(!reevaluate_stationary_hover(root));
    CHECK(!b->is_hovered());

    session.release({50, 50}, MouseButton::left, 0);
    CHECK(reevaluate_stationary_hover(root));
    CHECK(b->is_hovered());
}

FRAMEWORK_TEST(a_press_that_hits_nothing_holds_hover_until_release) {
    OpenRoot root;
    root.set_bounds({0, 0, 200, 100});
    Cell* b = add<Cell>(root, {100, 0, 100, 100});
    HostPointerSession session(root);

    deliver_hover_move(root, {50, 50});
    CHECK(!session.press({50, 50}, MouseButton::left, 0, 1));
    b->set_bounds({0, 0, 100, 100});
    CHECK(!reevaluate_stationary_hover(root));
    CHECK(!b->is_hovered());

    session.release({50, 50}, MouseButton::left, 0);
    CHECK(reevaluate_stationary_hover(root));
    CHECK(b->is_hovered());
}

// A press delivered to a view, the ordinary path, still holds and ends.
FRAMEWORK_TEST(a_delivered_press_holds_hover_until_release) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    Cell* a = add<Cell>(root, {0, 0, 100, 100});
    Cell* b = add<Cell>(root, {100, 0, 100, 100});
    HostPointerSession session(root);

    deliver_hover_move(root, {50, 50});
    CHECK(session.press({50, 50}, MouseButton::left, 0, 1));
    CHECK(a->presses == 1);
    a->set_bounds({100, 0, 100, 100});
    b->set_bounds({0, 0, 100, 100});
    CHECK(!reevaluate_stationary_hover(root));

    session.release({50, 50}, MouseButton::left, 0);
    CHECK(session.button() == MouseButton::none);
    CHECK(reevaluate_stationary_hover(root));
    CHECK(b->is_hovered());
}

// A press on nothing whose release never arrives: the next motion reports
// the button up, so the press ends and stationary hover resumes.
FRAMEWORK_TEST(a_motion_showing_an_unseen_release_ends_an_uncaptured_press) {
    OpenRoot root;
    root.set_bounds({0, 0, 200, 100});
    Cell* b = add<Cell>(root, {100, 0, 100, 100});
    HostPointerSession session(root);
    const std::uint8_t left = HostPointerSession::button_bit(MouseButton::left);

    deliver_hover_move(root, {50, 50});
    CHECK(!session.press({50, 50}, MouseButton::left, 0, 1));
    session.motion({55, 50}, 0, left);  // still held: no hover, record kept
    CHECK(session.any_held());
    CHECK(has_press_record(root));

    CHECK(!session.motion({55, 50}, 0, 0));  // the button is up: no capture to end
    CHECK(!session.any_held());
    CHECK(!has_press_record(root));
    b->set_bounds({0, 0, 100, 100});
    CHECK(reevaluate_stationary_hover(root));
    CHECK(b->is_hovered());
}

// The captured press's release never arrives: the view hears a cancel, never
// a release, so no click fires, and hover resumes.
FRAMEWORK_TEST(a_motion_showing_an_unseen_release_cancels_the_captured_press) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    Cell* a = add<Cell>(root, {0, 0, 100, 100});
    Cell* b = add<Cell>(root, {100, 0, 100, 100});
    int clicks = 0;
    a->on_click = [&clicks] { ++clicks; };
    HostPointerSession session(root);

    deliver_hover_move(root, {50, 50});
    CHECK(session.press({50, 50}, MouseButton::left, 0, 1));
    CHECK(session.button() == MouseButton::left);

    CHECK(session.motion({50, 50}, 0, 0));  // ended the capture
    CHECK(session.button() == MouseButton::none);
    CHECK(a->cancels == 1);
    CHECK(a->releases == 0);
    CHECK(clicks == 0);
    CHECK(!has_press_record(root));
    a->set_bounds({100, 0, 100, 100});
    b->set_bounds({0, 0, 100, 100});
    CHECK(reevaluate_stationary_hover(root));
    CHECK(b->is_hovered());
}

// A fake accessibility provider: shutting it down only counts.
int g_provider_shutdowns = 0;
int g_provider_handle = 0;
void count_provider_shutdown(void*) { ++g_provider_shutdowns; }

// Stands in for a window host: it owns the session and an accessibility
// provider, and a callback may destroy it.
struct Owner {
    explicit Owner(View& root)
        : session(root), accessibility(&g_provider_handle, &count_provider_shutdown) {}
    HostPointerSession session;
    AccessibilityRegistration accessibility;
};

// Where an Owner lives, so a use of it after a callback destroyed it is
// caught. Under AddressSanitizer it is an ordinary heap object, really freed,
// and the sanitizer reports any use. Otherwise it lives in storage this test
// owns: destroying it runs the destructor and fills the storage with 0x01, so
// a pointer read from it faults when followed, and any later write to it shows
// up as a changed byte.
class OwnerSlot {
public:
    static constexpr unsigned char kPoison = 0x01;

    Owner* create(View& root) {
#ifdef SESSION_TEST_ASAN
        owner_ = new Owner(root);
#else
        owner_ = new (storage_.data()) Owner(root);
#endif
        return owner_;
    }

    void destroy() {
#ifdef SESSION_TEST_ASAN
        delete owner_;
#else
        owner_->~Owner();
        std::memset(storage_.data(), kPoison, storage_.size());
        // Keep the compiler from treating the fill as a dead store.
        std::atomic_signal_fence(std::memory_order_seq_cst);
#endif
        owner_ = nullptr;
    }

    bool destroyed() const { return owner_ == nullptr; }

    // True when nothing wrote to the storage after `destroy`.
    bool untouched_since_destroy() const {
#ifdef SESSION_TEST_ASAN
        return true;
#else
        std::atomic_signal_fence(std::memory_order_seq_cst);
        for (unsigned char byte : storage_)
            if (byte != kPoison) return false;
        return true;
#endif
    }

private:
    alignas(Owner) std::array<unsigned char, sizeof(Owner)> storage_{};
    Owner* owner_ = nullptr;
};

// A lost release cancels the captured view, and its cancel callback closes the
// host. The session must stop there without touching itself again, and the
// lost button's press must still have ended, so the next settle hovers the
// content now under the still pointer.
FRAMEWORK_TEST(a_cancel_that_destroys_the_owner_during_a_resync_motion_ends_it) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    Cell* a = add<Cell>(root, {0, 0, 100, 100});
    Cell* b = add<Cell>(root, {100, 0, 100, 100});
    OwnerSlot slot;
    Owner* owner = slot.create(root);
    deliver_hover_move(root, {50, 50});
    CHECK(owner->session.press({50, 50}, MouseButton::left, 0, 1));
    // A second button is held through it all, and its release never comes
    // either: the session that held it ends its press when destroyed.
    CHECK(!owner->session.press({50, 50}, MouseButton::right, 0, 1));

    a->on_cancel = [&slot] { slot.destroy(); };
    HostPointerSession* session = &owner->session;
    const auto alive = session->alive_token();
    // Only the left button is up.
    session->motion({50, 50}, 0, HostPointerSession::button_bit(MouseButton::right));
    CHECK(slot.destroyed());
    CHECK(!alive->load());
    CHECK(a->cancels == 1);
    CHECK(slot.untouched_since_destroy());

    CHECK(!has_press_record(root));
    a->set_bounds({100, 0, 100, 100});
    b->set_bounds({0, 0, 100, 100});
    CHECK(reevaluate_stationary_hover(root));
    CHECK(b->is_hovered());
}

// The same through cancel(): focus is lost, and the captured view's cancel
// callback closes the host.
FRAMEWORK_TEST(a_cancel_that_destroys_the_owner_ends_cancel) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    Cell* a = add<Cell>(root, {0, 0, 100, 100});
    Cell* b = add<Cell>(root, {100, 0, 100, 100});
    OwnerSlot slot;
    Owner* owner = slot.create(root);
    deliver_hover_move(root, {50, 50});
    CHECK(owner->session.press({50, 50}, MouseButton::left, 0, 1));

    a->on_cancel = [&slot] { slot.destroy(); };
    HostPointerSession* session = &owner->session;
    const auto alive = session->alive_token();
    session->cancel(0, true);
    CHECK(slot.destroyed());
    CHECK(!alive->load());
    CHECK(slot.untouched_since_destroy());

    CHECK(!has_press_record(root));
    a->set_bounds({100, 0, 100, 100});
    b->set_bounds({0, 0, 100, 100});
    CHECK(reevaluate_stationary_hover(root));
    CHECK(b->is_hovered());
}

// A cancel while the buttons are still held, with a second button held too.
// The cancel callback destroys the owner: the session must end both presses
// and must not record the cancelled button again after the callback.
FRAMEWORK_TEST(a_cancel_that_destroys_the_owner_while_buttons_are_held_ends_their_presses) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    Cell* a = add<Cell>(root, {0, 0, 100, 100});
    Cell* b = add<Cell>(root, {100, 0, 100, 100});
    OwnerSlot slot;
    Owner* owner = slot.create(root);
    deliver_hover_move(root, {50, 50});
    CHECK(owner->session.press({50, 50}, MouseButton::left, 0, 1));
    CHECK(!owner->session.press({50, 50}, MouseButton::right, 0, 1));

    a->on_cancel = [&slot] { slot.destroy(); };
    HostPointerSession* session = &owner->session;
    const auto alive = session->alive_token();
    session->cancel(0, false);
    CHECK(slot.destroyed());
    CHECK(!alive->load());
    CHECK(slot.untouched_since_destroy());

    CHECK(!has_press_record(root));
    a->set_bounds({100, 0, 100, 100});
    b->set_bounds({0, 0, 100, 100});
    CHECK(reevaluate_stationary_hover(root));
    CHECK(b->is_hovered());
}

// The host shuts its accessibility provider down at the end of its loop and
// is destroyed later: the provider is shut down once.
FRAMEWORK_TEST(an_accessibility_provider_ended_on_exit_is_shut_down_once) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    g_provider_shutdowns = 0;
    OwnerSlot slot;
    Owner* owner = slot.create(root);
    CHECK(owner->accessibility.get() == &g_provider_handle);
    owner->accessibility.release();  // the loop's normal exit
    CHECK(g_provider_shutdowns == 1);
    CHECK(owner->accessibility.get() == nullptr);
    slot.destroy();
    CHECK(g_provider_shutdowns == 1);
}

// A pointer callback destroys the host before its loop could end: the
// provider is still shut down, once.
FRAMEWORK_TEST(an_accessibility_provider_is_shut_down_when_a_pointer_callback_destroys_its_host) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    Cell* a = add<Cell>(root, {0, 0, 100, 100});
    g_provider_shutdowns = 0;
    OwnerSlot slot;
    Owner* owner = slot.create(root);
    CHECK(owner->session.press({50, 50}, MouseButton::left, 0, 1));

    a->on_cancel = [&slot] { slot.destroy(); };
    owner->session.motion({50, 50}, 0, 0);  // the release was lost
    CHECK(slot.destroyed());
    CHECK(g_provider_shutdowns == 1);
}

// ── Owner destroyed inside each routing callback ─────────────────────────
//
// Every place HostPointerSession runs a callback, a callback may destroy the
// host that owns it. Wherever that happens, the root must be left with no
// press the dead session opened, so stationary hover resumes on the next
// settle. One fixture drives each site; only the hook that destroys the owner
// differs.

// A view whose handlers run a hook.
class HookCell : public View {
public:
    void on_mouse_down(Point) override { if (on_down) on_down(); }
    void on_mouse_drag(Point) override { if (on_drag) on_drag(); }
    void on_mouse_up(Point) override { if (on_up) on_up(); }
    void on_mouse_cancel(Point) override { if (on_cancel) on_cancel(); }
    void on_mouse_enter() override { if (on_enter) on_enter(); }
    void on_focus_changed(bool gained) override {
        View::on_focus_changed(gained);
        if (on_focus) on_focus();
    }
    std::function<void()> on_down, on_drag, on_up, on_cancel, on_enter, on_focus;
};

// A root whose hit test runs a hook.
class HookRoot : public View {
public:
    View* hit_test(vellum::view::Point p) override {
        if (on_hit) on_hit();
        return View::hit_test(p);
    }
    std::function<void()> on_hit;
};

// Moves to `began` on the phase it is told and to `ended` on release; its
// callbacks run inside the session's gesture check.
class PhaseRecognizer : public GestureRecognizer {
public:
    explicit PhaseRecognizer(MousePhase phase) : phase_(phase) {}

protected:
    void on_pointer_event(const MouseEvent& event, const GestureContext&) override {
        if (event.phase == phase_ && state() == GestureState::possible)
            transition_to(phase_ == MousePhase::release ? GestureState::ended
                                                        : GestureState::began);
    }

private:
    MousePhase phase_;
};

enum class Site {
    press_overlay_dismissal,
    press_hit_test,
    press_focus,
    press_recognizer,
    press_context_menu,
    press_mouse_down,
    motion_recognizer,
    motion_drag,
    release_recognizer,
    release_mouse_up,
    cancel_still_held,
    cancel_buttons_lost,
    resync_cancel,
    resync_cancel_both_lost,
    resync_follow_on_hover,
};

struct SiteScene {
    HookRoot root;
    HookCell* a = nullptr;  // the press target
    HookCell* b = nullptr;  // a second view beside it
    View* popup = nullptr;
    OwnerSlot slot;
    Owner* owner = nullptr;
    std::function<void()> kill;

    SiteScene() {
        root.set_bounds({0, 0, 200, 100});
        a = add<HookCell>(root, {0, 0, 100, 100});
        b = add<HookCell>(root, {100, 0, 100, 100});
        popup = add<View>(root, {180, 80, 20, 20});
        owner = slot.create(root);
        kill = [this] {
            if (!slot.destroyed()) slot.destroy();
        };
        deliver_hover_move(root, {50, 50});
    }
};

// Drives one site until the owner is destroyed inside its callback.
void drive(SiteScene& s, Site site) {
    HostPointerSession& session = s.owner->session;
    const auto left = MouseButton::left;
    switch (site) {
        case Site::press_overlay_dismissal:
            s.popup->set_overlay_consumes_outside_click(true);
            s.popup->on_overlay_dismissed = s.kill;
            s.popup->claim_overlay();
            session.press({50, 50}, left, 0, 1);
            break;
        case Site::press_hit_test:
            s.root.on_hit = s.kill;
            session.press({50, 50}, left, 0, 1);
            break;
        case Site::press_focus:
            s.a->set_focusable(true);
            s.a->on_focus = s.kill;
            session.press({50, 50}, left, 0, 1);
            break;
        case Site::press_recognizer: {
            auto& r = s.root.add_gesture_recognizer(
                std::make_unique<PhaseRecognizer>(MousePhase::press));
            r.on_began = [&s](GestureRecognizer&) { s.kill(); };
            session.press({50, 50}, left, 0, 1);
            break;
        }
        case Site::press_context_menu:
            s.a->on_context_menu = [&s](vellum::view::Point) { s.kill(); };
            session.press({50, 50}, MouseButton::right, 0, 1);
            break;
        case Site::press_mouse_down:
            s.a->on_down = s.kill;
            session.press({50, 50}, left, 0, 1);
            break;
        case Site::motion_recognizer: {
            auto& r = s.root.add_gesture_recognizer(
                std::make_unique<PhaseRecognizer>(MousePhase::drag));
            r.on_began = [&s](GestureRecognizer&) { s.kill(); };
            CHECK(session.press({50, 50}, left, 0, 1));
            session.motion({55, 50}, 0);
            break;
        }
        case Site::motion_drag:
            s.a->on_drag = s.kill;
            CHECK(session.press({50, 50}, left, 0, 1));
            session.motion({55, 50}, 0);
            break;
        case Site::release_recognizer: {
            auto& r = s.root.add_gesture_recognizer(
                std::make_unique<PhaseRecognizer>(MousePhase::release));
            r.on_ended = [&s](GestureRecognizer&) { s.kill(); };
            CHECK(session.press({50, 50}, left, 0, 1));
            session.release({50, 50}, left, 0);
            break;
        }
        case Site::release_mouse_up:
            s.a->on_up = s.kill;
            CHECK(session.press({50, 50}, left, 0, 1));
            session.release({50, 50}, left, 0);
            break;
        case Site::cancel_still_held:
            s.a->on_cancel = s.kill;
            CHECK(session.press({50, 50}, left, 0, 1));
            CHECK(!session.press({50, 50}, MouseButton::right, 0, 1));
            session.cancel(0, false);
            break;
        case Site::cancel_buttons_lost:
            s.a->on_cancel = s.kill;
            CHECK(session.press({50, 50}, left, 0, 1));
            session.cancel(0, true);
            break;
        case Site::resync_cancel:
            s.a->on_cancel = s.kill;
            CHECK(session.press({50, 50}, left, 0, 1));
            CHECK(!session.press({50, 50}, MouseButton::right, 0, 1));
            session.motion({50, 50}, 0, HostPointerSession::button_bit(MouseButton::right));
            break;
        case Site::resync_cancel_both_lost:
            // Both releases were lost; the right button's press is not the
            // captured one, so only the session can end it.
            s.a->on_cancel = s.kill;
            CHECK(session.press({50, 50}, left, 0, 1));
            CHECK(!session.press({50, 50}, MouseButton::right, 0, 1));
            session.motion({50, 50}, 0, 0);
            break;
        case Site::resync_follow_on_hover:
            // Every button is up; the motion that reports it is then a hover
            // onto the other view.
            s.b->on_enter = s.kill;
            CHECK(session.press({50, 50}, left, 0, 1));
            session.motion({150, 50}, 0, 0);
            break;
    }
}

// The owner died inside `site`: no press it opened remains, and a view slid
// under the still pointer is hovered on the next settle.
void check_site(Site site) {
    SiteScene s;
    drive(s, site);
    CHECK(s.slot.destroyed());
    CHECK(s.slot.untouched_since_destroy());
    CHECK(!has_press_record(s.root));
    HookCell* fresh = add<HookCell>(s.root, {0, 0, 200, 100});
    CHECK(reevaluate_stationary_hover(s.root));
    CHECK(fresh->is_hovered());
}

FRAMEWORK_TEST(owner_destroyed_in_an_overlay_dismissal_on_press_leaves_no_press) {
    check_site(Site::press_overlay_dismissal);
}
FRAMEWORK_TEST(owner_destroyed_in_a_hit_test_on_press_leaves_no_press) {
    check_site(Site::press_hit_test);
}
FRAMEWORK_TEST(owner_destroyed_in_a_focus_change_on_press_leaves_no_press) {
    check_site(Site::press_focus);
}
FRAMEWORK_TEST(owner_destroyed_inside_a_recognizer_callback_on_press_leaves_no_press) {
    check_site(Site::press_recognizer);
}
FRAMEWORK_TEST(owner_destroyed_in_a_context_menu_on_press_leaves_no_press) {
    check_site(Site::press_context_menu);
}
FRAMEWORK_TEST(owner_destroyed_in_mouse_down_leaves_no_press) {
    check_site(Site::press_mouse_down);
}
FRAMEWORK_TEST(owner_destroyed_inside_a_recognizer_callback_on_motion_leaves_no_press) {
    check_site(Site::motion_recognizer);
}
FRAMEWORK_TEST(owner_destroyed_in_a_drag_leaves_no_press) {
    check_site(Site::motion_drag);
}
FRAMEWORK_TEST(owner_destroyed_inside_a_recognizer_callback_on_release_leaves_no_press) {
    check_site(Site::release_recognizer);
}
FRAMEWORK_TEST(owner_destroyed_in_mouse_up_leaves_no_press) {
    check_site(Site::release_mouse_up);
}
FRAMEWORK_TEST(owner_destroyed_in_a_cancel_with_buttons_held_leaves_no_press) {
    check_site(Site::cancel_still_held);
}
FRAMEWORK_TEST(owner_destroyed_in_a_cancel_with_buttons_lost_leaves_no_press) {
    check_site(Site::cancel_buttons_lost);
}
FRAMEWORK_TEST(owner_destroyed_in_a_resync_cancel_leaves_no_press) {
    check_site(Site::resync_cancel);
}
FRAMEWORK_TEST(owner_destroyed_in_a_resync_cancel_with_both_releases_lost_leaves_no_press) {
    check_site(Site::resync_cancel_both_lost);
}
FRAMEWORK_TEST(owner_destroyed_in_the_hover_after_a_resync_leaves_no_press) {
    check_site(Site::resync_follow_on_hover);
}

} // namespace

int main() { return framework_test::run_all(); }
