#include "grapheme.hpp"

#include <vellum/canvas/text_utf8.hpp>

std::size_t vellum::app_host::last_grapheme_start(const std::string& text) {
    return vellum::canvas::cluster_step(text, text.size(), false);
}
