// Built with -fgnu-unique, so check_elf_unique.py must refuse it.
inline int& planted_unique() {
    static int value = 0;
    return value;
}

int planted_use() { return ++planted_unique(); }
