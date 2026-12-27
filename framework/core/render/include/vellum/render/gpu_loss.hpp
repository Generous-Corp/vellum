#pragma once

namespace vellum::render {

/// Counts how often a host had to start its GPU again. A driver reset or update,
/// or a GPU that was taken away, loses the device. Dawn takes work for a lost
/// device without an error and shows nothing, so a host asks
/// `GpuDevice::is_lost()` after each frame it presents, and on each tick for a
/// window that shows nothing new. For use on the host's UI thread.
class GpuLossRecovery {
public:
    static constexpr unsigned max_restarts = 3;
    static constexpr unsigned frames_to_trust = 120;

    /// Call when the device is lost. True to start the GPU again, false to give
    /// it up because it was lost again and again.
    bool may_restart() {
        frames_ = 0;
        if (restarts_ == max_restarts) return false;
        ++restarts_;
        return true;
    }
    /// Call for each frame whose device was not lost once it was presented. One
    /// frame does not prove a restarted GPU: a loss may be reported later.
    void frame_shown() {
        if (restarts_ != 0 && ++frames_ == frames_to_trust) reset();
    }
    /// Call when the GPU gets a new chance, for example in another window.
    void reset() {
        restarts_ = 0;
        frames_ = 0;
    }

private:
    unsigned restarts_ = 0;
    unsigned frames_ = 0;
};

} // namespace vellum::render
