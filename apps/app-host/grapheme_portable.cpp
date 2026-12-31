#include "grapheme.hpp"

#include <vellum/canvas/text_utf8.hpp>

namespace vellum::app_host {

std::size_t last_grapheme_start(const std::string& text) {
    return grapheme_step(text, text.size(), false);
}

std::size_t grapheme_step(const std::string& text, std::size_t byte_offset, bool forward) {
    return canvas::cluster_step(text, byte_offset, forward);
}

}  // namespace vellum::app_host
