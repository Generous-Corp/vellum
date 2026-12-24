#include <stdexcept>
#include <string>
std::size_t archive_use(const std::string& text) {
    std::runtime_error error(text);
    std::runtime_error other("literal");
    return std::string(error.what()).size() + std::string(other.what()).size();
}
