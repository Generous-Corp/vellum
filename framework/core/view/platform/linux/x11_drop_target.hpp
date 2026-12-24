#pragma once

#include <vellum/view/drag_drop.hpp>
#include <vellum/view/geometry.hpp>
#include <vellum/view/view.hpp>

#include "xdnd_parse.hpp"

#include <X11/Xatom.h>
#include <X11/Xlib.h>

#include <algorithm>
#include <memory>
#include <string>
#include <vector>

namespace vellum::view::detail {

/// Receives files and text that another application drops on an editor window.
///
/// The drag source finds the window by its XdndAware property and drives the
/// drag with client messages. After the drop, the window asks for the content
/// and tells the source whether a view took it.
///
/// The source looks from the top-level window down, and stops at the first one
/// with that property. If the DAW's own window has it, the DAW gets the drag.
class X11DropTarget {
public:
    /// Makes the window a drop target. The connection must outlive close().
    void open(Display* display, Window window) {
        display_ = display;
        window_ = window;
        const auto atom = [&](const char* name) { return XInternAtom(display, name, False); };
        enter_ = atom("XdndEnter");
        position_ = atom("XdndPosition");
        status_ = atom("XdndStatus");
        leave_ = atom("XdndLeave");
        drop_ = atom("XdndDrop");
        finished_ = atom("XdndFinished");
        selection_ = atom("XdndSelection");
        copy_ = atom("XdndActionCopy");
        type_list_ = atom("XdndTypeList");
        files_ = atom("text/uri-list");
        text_ = atom("UTF8_STRING");
        content_ = atom("VELLUM_XDND_CONTENT");
        const long version = 5;
        XChangeProperty(display, window, atom("XdndAware"), XA_ATOM, 32, PropModeReplace,
                        reinterpret_cast<const unsigned char*>(&version), 1);
    }

    /// Ends the drag for the source, which would otherwise wait for an answer.
    /// It runs no view code.
    void close() {
        if (!source_) return;
        // An editor that closes because of the drop has taken it.
        if (stage_ != Stage::hovering) send_finished(stage_ == Stage::delivering);
        forget();
    }

    /// Ends the drag for the source and for the view below it, whose code may
    /// destroy this object.
    void cancel(View& root) {
        close();
        leave_views(root);
    }

    /// Handles one event of the window, and returns whether view code ran. That
    /// code may destroy this object: `alive` is asked before it is used again.
    /// `to_root` maps a point in the window to the root view.
    template <typename ToRoot, typename Alive>
    bool handle(const XEvent& event, View& root, ToRoot to_root, Alive alive) {
        if (event.type == SelectionNotify)
            return event.xselection.selection == selection_ && stage_ == Stage::waiting &&
                   deliver(event.xselection, root, to_root, alive);
        if (event.type != ClientMessage || event.xclient.format != 32) return false;

        const XClientMessageEvent& message = event.xclient;
        const auto sender = static_cast<Window>(message.data.l[0]);
        if (message.message_type == enter_) {
            // The last source may have quit during its drag.
            leave_views(root);
            if (!alive()) return true;
            close();
            source_ = sender;
            type_ = best_type(message);
            return true;
        }
        if (!source_ || sender != source_ || stage_ != Stage::hovering) return false;
        if (message.message_type == position_) {
            root_x_ = static_cast<int>((message.data.l[2] >> 16) & 0xffff);
            root_y_ = static_cast<int>(message.data.l[2] & 0xffff);
            // Answered first, because a view may close the editor. The content
            // is not known before the drop, so a view cannot refuse it here.
            send(status_, type_ ? kAcceptEveryMove : 0, 0, type_ ? copy_ : None);
            if (!type_) return false;
            DropData hover;
            hover.type = type_ == files_ ? DropData::Type::files : DropData::Type::text;
            const auto session = session_;
            dispatch_drag_move(root, *session, hover, to_root(window_point()));
            return true;
        }
        if (message.message_type == leave_) {
            forget();
            leave_views(root);
            return true;
        }
        if (message.message_type == drop_) {
            if (!type_) {
                send_finished(false);
                forget();
                return false;
            }
            stage_ = Stage::waiting;
            XConvertSelection(display_, selection_, type_, content_, window_,
                              static_cast<Time>(message.data.l[2]));
            XFlush(display_);
        }
        return false;
    }

private:
    enum class Stage { hovering, waiting, delivering };

    // Accepts the drop, and asks for every move within the window.
    static constexpr long kAcceptEveryMove = 3;

    template <typename ToRoot, typename Alive>
    bool deliver(const XSelectionEvent& answer, View& root, ToRoot to_root, Alive alive) {
        DropData data;
        std::string content;
        bool has_content = answer.property != None && read_content(answer.property, content);
        if (type_ == files_) {
            data.type = DropData::Type::files;
            data.file_paths = xdnd::parse_uri_list(content);
            has_content = has_content && !data.file_paths.empty();
        } else {
            data.type = DropData::Type::text;
            data.text = std::move(content);
            has_content = has_content && !data.text.empty();
        }
        if (!has_content) {
            send_finished(false);
            forget();
            leave_views(root);
            return true;
        }
        stage_ = Stage::delivering;
        // The dispatch uses the session after the view that closes the editor.
        const auto session = session_;
        const bool taken = dispatch_drop(root, *session, data, to_root(window_point()));
        // close() has answered if the editor was closed or detached.
        if (!alive() || stage_ != Stage::delivering) return true;
        send_finished(taken);
        forget();
        return true;
    }

    // An enter message holds up to three types. Its low bit says that there are
    // more, in a property of the source.
    Atom best_type(const XClientMessageEvent& enter) const {
        std::vector<Atom> offered;
        if (enter.data.l[1] & 1) {
            Atom type = None;
            int format = 0;
            unsigned long count = 0, rest = 0;
            unsigned char* list = nullptr;
            if (XGetWindowProperty(display_, source_, type_list_, 0, 1024, False, XA_ATOM, &type,
                                   &format, &count, &rest, &list) == Success &&
                list && format == 32) {
                const auto* atoms = reinterpret_cast<const Atom*>(list);
                offered.assign(atoms, atoms + count);
            }
            if (list) XFree(list);
        } else {
            for (int i = 2; i <= 4; ++i) offered.push_back(static_cast<Atom>(enter.data.l[i]));
        }
        for (const Atom wanted : {files_, text_})
            if (std::find(offered.begin(), offered.end(), wanted) != offered.end()) return wanted;
        return None;
    }

    // Content sent in parts has another format, and is refused.
    bool read_content(Atom property, std::string& content) const {
        Atom type = None;
        int format = 0;
        unsigned long count = 0, rest = 0;
        unsigned char* bytes = nullptr;
        const bool read =
            XGetWindowProperty(display_, window_, property, 0, 0x7fffffff, True, AnyPropertyType,
                               &type, &format, &count, &rest, &bytes) == Success &&
            bytes && format == 8;
        if (read) content.assign(reinterpret_cast<const char*>(bytes), count);
        if (bytes) XFree(bytes);
        return read;
    }

    // The source reports the pointer in screen coordinates.
    Point window_point() const {
        int x = 0, y = 0;
        Window below = None;
        XTranslateCoordinates(display_, window_, DefaultRootWindow(display_), 0, 0, &x, &y, &below);
        return xdnd::root_to_child_local(root_x_, root_y_, x, y);
    }

    void send_finished(bool taken) {
        send(finished_, taken ? 1 : 0, taken ? static_cast<long>(copy_) : None, 0);
    }

    void send(Atom message, long flags, long second, long action) {
        XEvent reply{};
        reply.xclient.type = ClientMessage;
        reply.xclient.window = source_;
        reply.xclient.message_type = message;
        reply.xclient.format = 32;
        reply.xclient.data.l[0] = static_cast<long>(window_);
        reply.xclient.data.l[1] = flags;
        reply.xclient.data.l[2] = second;
        reply.xclient.data.l[4] = action;
        XSendEvent(display_, source_, False, NoEventMask, &reply);
        XFlush(display_);
    }

    void forget() {
        source_ = None;
        type_ = None;
        stage_ = Stage::hovering;
    }

    void leave_views(View& root) {
        const auto session = session_;
        dispatch_drag_exit(root, *session);
    }

    Display* display_ = nullptr;
    Window window_ = None;
    Atom enter_ = None, position_ = None, status_ = None, leave_ = None, drop_ = None;
    Atom finished_ = None, selection_ = None, copy_ = None, type_list_ = None;
    Atom files_ = None, text_ = None, content_ = None;

    Window source_ = None;
    Atom type_ = None;  // what the source will be asked for, if anything
    Stage stage_ = Stage::hovering;
    int root_x_ = 0;
    int root_y_ = 0;
    // Shared with a dispatch in progress, which outlives a closed editor.
    std::shared_ptr<DragSession> session_ = std::make_shared<DragSession>();
};

}  // namespace vellum::view::detail
