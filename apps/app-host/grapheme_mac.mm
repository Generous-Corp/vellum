#include "grapheme.hpp"

#import <Foundation/Foundation.h>

std::size_t vellum::app_host::last_grapheme_start(const std::string& text) {
    NSString* value = [[NSString alloc]
        initWithBytes:text.data() length:text.size() encoding:NSUTF8StringEncoding];
    if (value.length == 0U) return 0U;
    const NSRange last = [value rangeOfComposedCharacterSequenceAtIndex:value.length - 1U];
    return [[value substringToIndex:last.location] lengthOfBytesUsingEncoding:NSUTF8StringEncoding];
}
