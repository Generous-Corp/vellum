// SPDX-License-Identifier: MIT
#include "application_host.hpp"

#include <iostream>
#include <vector>

int main() {
    @autoreleasepool {
        NSString* directory = [NSTemporaryDirectory()
            stringByAppendingPathComponent:NSUUID.UUID.UUIDString];
        auto* files = NSFileManager.defaultManager;
        if (![files createDirectoryAtPath:directory withIntermediateDirectories:YES
                               attributes:nil error:nullptr]) return 1;
        NSString* path = [directory stringByAppendingPathComponent:@"bundle.js"];
        NSString* bundle = @R"JS(
          (() => {
            let held = false;
            let pressure = 0;
            const protocol = "vellum.authoring-host.v1";
            const render = () => JSON.stringify({protocol, tree: {
              type: "view", id: "instrument", style: {width: 100, height: 60},
              events: {press: "begin", drag: "adjust", release: "end", keyDown: "down", keyUp: "up"}, children: []
            }});
            globalThis.__vellum = {
              protocol,
              renderJSON: render,
              restoreStateJSON(raw) { pressure = JSON.parse(raw).pressure; return render(); },
              dispatchJSON(raw) { const {action, payload} = JSON.parse(raw);
                if (action === "adjust") pressure += payload.deltaY / 100;
                held = action === "down"; return render(); },
              snapshotStateJSON() { return JSON.stringify({pressure, held}); }
            };
          })();
        )JS";
        if (![bundle writeToFile:path atomically:YES encoding:NSUTF8StringEncoding
                           error:nullptr]) return 1;

        std::vector<std::string> observed;
        std::string error;
        NSView* view = vellum::app_host::create_application_view(
            NSMakeRect(0, 0, 100, 60), path.fileSystemRepresentation,
            R"({"pressure":0.75})", [&](auto snapshot) { observed.emplace_back(snapshot); }, error);
        [files removeItemAtPath:directory error:nullptr];
        if (!view) {
            std::cerr << error << '\n';
            return 1;
        }
        NSView* parent = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, 100, 60)];
        [parent addSubview:view];
        const auto key = [](NSEventType type, BOOL repeat) {
            return [NSEvent keyEventWithType:type
                location:NSZeroPoint modifierFlags:0 timestamp:0 windowNumber:0
                context:nil characters:@"a" charactersIgnoringModifiers:@"a"
                isARepeat:repeat keyCode:0];
        };
        [view keyDown:key(NSEventTypeKeyDown, NO)];
        [view keyDown:key(NSEventTypeKeyDown, YES)];
        [view keyUp:key(NSEventTypeKeyUp, NO)];
        const auto keySnapshots = observed;
        const auto mouse = [&](NSEventType type, CGFloat y) {
            return [NSEvent mouseEventWithType:type
                location:[view convertPoint:NSMakePoint(20, y) toView:nil]
                modifierFlags:0 timestamp:0 windowNumber:0 context:nil eventNumber:0
                clickCount:1 pressure:1];
        };
        [view mouseDown:mouse(NSEventTypeLeftMouseDown, 20)];
        const auto pressed = observed.size();
        [view mouseMoved:mouse(NSEventTypeMouseMoved, 50)];
        if (observed.size() != pressed) {
            std::cerr << "hover mutated captured drag: " << observed.back() << '\n';
            return 1;
        }
        [view mouseDragged:mouse(NSEventTypeLeftMouseDragged, 25)];
        if (observed.size() != pressed + 1 || observed.back() != R"({"pressure":0.8,"held":false})") {
            std::cerr << "wrong drag delta: " << observed.back() << '\n';
            return 1;
        }
        [view mouseUp:mouse(NSEventTypeLeftMouseUp, 25)];
        [view removeFromSuperview];
        if (keySnapshots != std::vector<std::string>{
                R"({"pressure":0.75,"held":false})",
                R"({"pressure":0.75,"held":true})",
                R"({"pressure":0.75,"held":false})"}) {
            for (const auto& snapshot : observed) std::cerr << snapshot << '\n';
            return 1;
        }
    }
    return 0;
}
