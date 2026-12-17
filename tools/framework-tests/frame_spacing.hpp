#pragma once

// Spacing of the frames an editor painted, judged without letting one
// scheduling hiccup stand for a regression.
//
// The host skips a display-link refresh that comes within half a refresh of
// the last frame. Without that skip, every refresh that follows a stalled
// paint lands a few milliseconds after the late one, so each stall leaves a
// short gap. On a paravirtual runner the main thread is now and then
// descheduled right at that boundary, and one gap in a hundred frames comes
// out short although the host skipped correctly. A single short gap therefore
// proves nothing; a skip that does not work shows one after most stalls.

#include <chrono>
#include <cstddef>
#include <vector>

namespace framework_test {

// Fewest completed stall-and-recovery samples spacing is judged on. With ten
// stalls the allowance of two short gaps equals what one stall length in five
// leaves without the skip, so a smaller run cannot tell the two apart.
inline constexpr int kMinFrameSpacingStalls = 20;

// How many stalls are complete. A stall leaves its short gap between the late
// frame (the first paint after the stall) and the paint after that, so the
// gap exists only once two paints have followed. Earlier stalls always have
// them; only the latest can be short of one. `paints_after_last_stall` counts
// the paints made since the latest stall's own paint.
inline int completed_stalls(int stalls, int paints_after_last_stall) {
    return (stalls > 0 && paints_after_last_stall < 2) ? stalls - 1 : stalls;
}

struct FrameSpacing {
    double closest_ms = 1e9;  // the smallest gap, for the log
    int short_gaps = 0;       // gaps under the floor
    int allowed = 0;          // short gaps one stall may account for, in all
    bool enough = false;      // enough stalls completed to judge at all
    bool ok = true;
};

// `floor_ms` is the shortest acceptable gap. `stalls` is how many paints the
// editor stalled and recovered from; each can leave one short gap if the host
// fails to skip. A run under kMinFrameSpacingStalls is not judged: it is
// reported not ok, with `enough` false.
inline FrameSpacing judge_frame_spacing(
    const std::vector<std::chrono::steady_clock::time_point>& paints, double floor_ms,
    int stalls) {
    FrameSpacing result;
    for (std::size_t i = 1; i < paints.size(); ++i) {
        const double gap =
            std::chrono::duration<double, std::milli>(paints[i] - paints[i - 1]).count();
        if (gap < result.closest_ms) result.closest_ms = gap;
        if (gap < floor_ms) ++result.short_gaps;
    }
    // One short gap, and one more for every ten stalls, is scheduling jitter:
    // ten stalls with the skip removed leave about ten.
    result.allowed = 1 + stalls / 10;
    result.enough = stalls >= kMinFrameSpacingStalls;
    result.ok = result.enough && result.short_gaps <= result.allowed;
    return result;
}

}  // namespace framework_test
