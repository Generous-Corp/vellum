// The press, motion and release routing the SDL window host runs, driven
// without a window. A button held down blocks the stationary-hover settle
// however its press was routed: one an open overlay consumes, and one that
// lands on no view, hold it exactly as a delivered press does, until the
// release. A release the platform never delivered is caught from a motion's
// own button state.

#include "framework_test.hpp"

#include <vellum/view/accessibility_provider.hpp>
#include <vellum/view/color_picker.hpp>
#include <vellum/view/gap_widgets.hpp>
#include <vellum/view/gesture.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/reorder_list.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/widgets.hpp>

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

// A control the pointer holds when its editor closes.
struct Heard {
    int begins = 0;
    int ends = 0;
    int writes = 0;
};

template <typename T>
void count_gestures(T& control, Heard& heard) {
    control.on_gesture_begin = [&heard] { ++heard.begins; };
    control.on_gesture_end = [&heard] { ++heard.ends; };
}

template <typename T>
void check_cancelled_drag(bool has_gesture, const std::function<void(T&, Heard&)>& listen) {
    for (const bool dragged : {false, true}) {
        View root;
        root.set_bounds({0, 0, 200, 100});
        T* control = add<T>(root, {0, 0, 200, 100});
        Heard heard;
        listen(*control, heard);
        HostPointerSession session(root);
        CHECK(session.press({100, 50}, MouseButton::left, 0, 1));
        if (dragged) session.motion({150, 20}, 0);
        CHECK(heard.begins == (has_gesture ? 1 : 0));
        CHECK(heard.ends == 0);
        // Without a write to begin with, the check below would prove nothing.
        if (dragged) CHECK(heard.writes > 0);
        const int written = heard.writes;
        session.cancel(0, /*buttons_lost=*/true);
        session.cancel(0, /*buttons_lost=*/true);
        CHECK(heard.ends == heard.begins);
        CHECK(heard.writes == written);
    }
}

FRAMEWORK_TEST(a_cancel_ends_a_controls_gesture_once_and_writes_nothing) {
    check_cancelled_drag<Knob>(true, [](Knob& knob, Heard& heard) {
        count_gestures(knob, heard);
        knob.on_change = [&heard](float) { ++heard.writes; };
    });
    check_cancelled_drag<Fader>(true, [](Fader& fader, Heard& heard) {
        count_gestures(fader, heard);
        fader.on_change = [&heard](float) { ++heard.writes; };
    });
    check_cancelled_drag<RangeSlider>(true, [](RangeSlider& slider, Heard& heard) {
        count_gestures(slider, heard);
        slider.on_change = [&heard](float) { ++heard.writes; };
    });
    check_cancelled_drag<XYPad>(true, [](XYPad& pad, Heard& heard) {
        count_gestures(pad, heard);
        pad.on_change = [&heard](float, float) { ++heard.writes; };
    });
    check_cancelled_drag<DualRangeSlider>(false, [](DualRangeSlider& slider, Heard& heard) {
        slider.on_change = [&heard](float, float) { ++heard.writes; };
    });
    check_cancelled_drag<NumberBox>(false, [](NumberBox& box, Heard& heard) {
        box.on_change = [&heard](double) { ++heard.writes; };
    });
}

// Only a release drops the lifted item. When the press is taken away instead,
// as when the editor closes, the list keeps its order.
FRAMEWORK_TEST(a_cancelled_drag_does_not_reorder_a_list) {
    for (const bool cancelled : {false, true}) {
        View root;
        root.set_bounds({0, 0, 200, 200});
        ReorderList* list = add<ReorderList>(root, {0, 0, 200, 200});
        View* first = nullptr;
        for (int i = 0; i < 3; ++i) {
            auto item = std::make_unique<View>();
            if (i == 0) first = item.get();
            list->add_item(std::move(item));
        }
        list->layout_children();
        int reorders = 0;
        list->on_reorder = [&](int, int) { ++reorders; };
        HostPointerSession session(root);
        CHECK(session.press({100, 10}, MouseButton::left, 0, 1));
        session.motion({100, 110}, 0);
        CHECK(list->drop_target_index() == 2);
        if (cancelled) session.cancel(0, /*buttons_lost=*/true);
        else session.release({100, 110}, MouseButton::left, 0);
        CHECK(reorders == (cancelled ? 0 : 1));
        CHECK(list->index_of(first) == (cancelled ? 0 : 2));
        CHECK(list->dragging_index() == -1);
        if (cancelled) CHECK(first->bounds().y == 0);
    }
}

} // namespace

int main() { return framework_test::run_all(); }
