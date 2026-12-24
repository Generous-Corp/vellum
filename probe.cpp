// What std::filesystem reports for a directory junction.
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <string>
namespace fs = std::filesystem;
int main() {
    std::cout << std::boolalpha;
    fs::remove_all("t"); fs::create_directories("t/root/real/deep"); fs::create_directories("t/other/sub");
    std::ofstream("t/root/real/deep/a.txt") << "in"; std::ofstream("t/other/b.txt") << "other"; std::ofstream("t/other/sub/c.txt") << "other";
    if (std::system("mklink /J t\\root\\j t\\other > nul") != 0) return 2;
    const std::string ps = "powershell -NoProfile -Command New-Item -ItemType Junction -Path '" + (fs::absolute("t/root/p")).make_preferred().string() + "' -Target '" + fs::absolute("t/other").make_preferred().string() + "' > nul";
    if (std::system(ps.c_str()) != 0) return 3;
    for (const fs::path j : {"t/root/j", "t/root/p"}) {
        const auto s = fs::symlink_status(j);
        std::cout << j << " is_symlink=" << fs::is_symlink(s) << " junction=" << (s.type() == fs::file_type::junction)
                  << " is_directory(status)=" << fs::is_directory(s) << " is_directory(path)=" << fs::is_directory(j)
                  << " is_other=" << fs::is_other(s) << "\n  read_symlink=" << fs::read_symlink(j)
                  << "\n  canonical=" << fs::canonical(j) << "\n  weakly_canonical(child)=" << fs::weakly_canonical(j / "b.txt")
                  << "\n  weakly_canonical(absent child)=" << fs::weakly_canonical(j / "none.txt") << '\n';
        std::ifstream in(j / "b.txt"); std::cout << "  opened through it: " << std::string(std::istreambuf_iterator<char>(in), {}) << '\n';
    }
    bool any = false; fs::path walk;
    for (const fs::path part : fs::path("t/root/j/b.txt")) { walk /= part; any = any || fs::is_symlink(fs::symlink_status(walk)); }
    std::cout << "some component of t/root/j/b.txt is_symlink=" << any << " is_regular_file=" << fs::is_regular_file("t/root/j/b.txt") << '\n';
    std::cout << "recursive walk of t/root:\n";
    for (const auto& e : fs::recursive_directory_iterator("t/root"))
        std::cout << "  " << e.path() << " entry.is_symlink=" << e.is_symlink() << " entry.is_directory=" << e.is_directory() << " entry.is_regular_file=" << e.is_regular_file() << '\n';
    std::cout << "recursive walk started at the junction:\n";
    for (const auto& e : fs::recursive_directory_iterator("t/root/j")) std::cout << "  " << e.path() << '\n';
    fs::copy("t/root", "t/copy", fs::copy_options::recursive);
    std::cout << "recursive copy holds j/b.txt=" << fs::exists("t/copy/j/b.txt") << '\n';
}
