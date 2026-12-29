#pragma once

namespace vellum::app_host {

class FrameFailureLogPolicy {
public:
    struct Decision { bool write; unsigned suppressed; };

    Decision observe(double now) {
        if (last_ == 0.0 || now - last_ >= 10.0) {
            const auto result = Decision{true, suppressed_};
            last_ = now;
            suppressed_ = 0;
            return result;
        }
        ++suppressed_;
        return {false, 0};
    }

private:
    double last_ = 0.0;
    unsigned suppressed_ = 0;
};

} // namespace vellum::app_host
