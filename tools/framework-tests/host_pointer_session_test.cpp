// The press, motion and release routing the SDL window host runs, driven
// without a window. A button held down blocks the stationary-hover settle
// however its press was routed: one an open overlay consumes, and one that
// lands on no view, hold it exactly as a delivered press does, until the
// release. A release the platform never delivered is caught from a motion's
// own button state.

#include "framework_test.hpp"

#include <vellum/view/accessibility_provider.hpp>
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

} // namespace

int main() { return framework_test::run_all(); }
