#pragma once

#include <cstddef>
#include <string>

namespace vellum::app_host {

/// The byte at which the last character of valid UTF-8 `text` starts, as a
/// reader counts characters: one Backspace deletes from there. Zero for an
/// empty text. macOS asks Foundation. Other hosts ask the framework, which
/// counts these as characters of their own where Foundation joins them to what
/// precedes: Hebrew and Arabic marks, the spacing vowel signs of Indic scripts,
/// the tags of regional flags, Thai sara am after an emoji and separate Hangul
/// letters.
[[nodiscard]] std::size_t last_grapheme_start(const std::string& text);

/// The byte one character after `byte_offset` of valid UTF-8 `text`, or before
/// it unless `forward`. The hosts whose window this repository draws use it;
/// macOS moves its cursor through Foundation.
[[nodiscard]] std::size_t grapheme_step(const std::string& text, std::size_t byte_offset,
                                        bool forward);

}  // namespace vellum::app_host
