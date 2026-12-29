// A library with its own copy of the archive that throws into its caller.
#include <iostream>
#include <stdexcept>
#include <string>

__attribute__((visibility("default"))) std::string vellum_test_throw(std::string text) {
    std::cout << "library called\n";
    text.replace(0, 0, text.data(), text.size());
    if (text.size() > 4) throw std::runtime_error(text);
    return text;
}
