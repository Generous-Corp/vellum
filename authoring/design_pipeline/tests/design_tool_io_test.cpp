// read_stream_checked: a complete read succeeds; a read error or a stop before
// EOF fails and yields no content, so lint-adherence and record never treat a
// failed read as an empty or clean file.

#include "../src/design_tool_io.hpp"

#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <string>

#if !defined(_WIN32)
#include <fcntl.h>
#include <unistd.h>
#endif

using vellum::design_tool::read_stream_checked;
namespace fs = std::filesystem;

static int failures = 0;
#define EXPECT(cond)                                                          \
    do {                                                                      \
        if (!(cond)) {                                                        \
            std::fprintf(stderr, "FAIL %s:%d %s\n", __FILE__, __LINE__, #cond); \
            ++failures;                                                       \
        }                                                                     \
    } while (0)

int main() {
    const fs::path dir = fs::temp_directory_path() / ("vellum-io-test-" + std::to_string(std::rand()));
    fs::create_directories(dir);

    // Readable files: empty, small and larger than the read buffer.
    for (std::size_t size : {std::size_t{0}, std::size_t{5}, std::size_t{20000}}) {
        const fs::path f = dir / ("f" + std::to_string(size));
        std::FILE* w = std::fopen(f.string().c_str(), "wb");
        const std::string body(size, 'x');
        std::fwrite(body.data(), 1, body.size(), w);
        std::fclose(w);
        std::FILE* r = std::fopen(f.string().c_str(), "rb");
        std::string out = "stale";
        EXPECT(read_stream_checked(r, out));
        EXPECT(out == body);
        std::fclose(r);
    }

    EXPECT(![] { std::string o; return read_stream_checked(nullptr, o); }());

#if !defined(_WIN32)
    // Injected read error: fopen on a directory succeeds on POSIX and every
    // read fails with EISDIR, setting ferror on the stream.
    {
        std::FILE* r = std::fopen(dir.string().c_str(), "rb");
        if (r) {
            std::string out = "stale";
            EXPECT(!read_stream_checked(r, out));
            EXPECT(out.empty());
            std::fclose(r);
        }
    }
    // Write-only descriptor: reads fail (EBADF) after a successful open.
    {
        const fs::path f = dir / "wo";
        std::FILE* w = std::fopen(f.string().c_str(), "wb");
        std::fputs("data", w);
        std::fclose(w);
        std::FILE* r = fdopen(::open(f.string().c_str(), O_WRONLY), "r");
        if (r) {
            std::string out = "stale";
            EXPECT(!read_stream_checked(r, out));
            EXPECT(out.empty());
            std::fclose(r);
        }
    }
#endif

    fs::remove_all(dir);
    if (failures) return 1;
    std::puts("design_tool_io_test: ok");
    return 0;
}
