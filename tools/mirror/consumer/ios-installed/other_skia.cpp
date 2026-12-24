// A stand-in for an app's own Skia: the parts of SkCanvas another copy defines.
#include "other_skia.hpp"

SkCanvas::SkCanvas() = default;
SkCanvas::~SkCanvas() = default;
void SkCanvas::other_draw() { ++draws; }
