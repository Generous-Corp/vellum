#pragma once

#include <vellum/authoring/js_application.hpp>

#include <string>
#include <string_view>

/// The steps of a scenario, and what the window host shares with them.
namespace vellum::app_host::text_semantics {

const authoring::TextInputControl* find_text_input(
    const authoring::RenderedApplication& rendered, std::string_view node_id);

bool press_node(
    authoring::JsApplication& application,
    authoring::RenderedApplication& rendered,
    std::string_view node_id,
    std::string* error);

bool input_node(
    authoring::JsApplication& application,
    authoring::RenderedApplication& rendered,
    std::string_view node_id,
    std::string_view value,
    std::string_view source,
    std::string* error);

bool key_node(
    authoring::JsApplication& application,
    authoring::RenderedApplication& rendered,
    std::string_view node_id,
    std::string_view key,
    std::string_view source,
    std::string* error);

bool focus_node(
    const authoring::RenderedApplication& rendered,
    std::string_view node_id,
    std::string* error);

bool compose_node(
    authoring::JsApplication& application,
    authoring::RenderedApplication& rendered,
    std::string_view node_id,
    std::string_view composition,
    std::string* error);

bool assert_accessibility_node(
    const authoring::RenderedApplication& rendered,
    std::string_view node_id,
    std::string_view expected_json,
    std::string* error);

bool assert_node_text(
    const authoring::RenderedApplication& rendered,
    std::string_view node_id,
    std::string_view expected,
    std::string* error);

bool touch_node(
    authoring::JsApplication& application,
    authoring::RenderedApplication& rendered,
    std::string_view node_id,
    std::string_view event_json,
    std::string* error);

}  // namespace vellum::app_host::text_semantics
