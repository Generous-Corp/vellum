#include <cstdio>
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <dbghelp.h>
#pragma comment(lib, "dbghelp.lib")
static LONG WINAPI probe_crash(EXCEPTION_POINTERS* info) {
    const HANDLE process = GetCurrentProcess();
    SymSetOptions(SYMOPT_LOAD_LINES | SYMOPT_UNDNAME | SYMOPT_DEFERRED_LOADS);
    SymInitialize(process, nullptr, TRUE);
    std::fprintf(stderr, "PROBE CRASH code=0x%08lx address=%p", info->ExceptionRecord->ExceptionCode,
                 info->ExceptionRecord->ExceptionAddress);
    for (DWORD i = 0; i < info->ExceptionRecord->NumberParameters && i < 2; ++i)
        std::fprintf(stderr, " p%lu=0x%llx", i, static_cast<unsigned long long>(info->ExceptionRecord->ExceptionInformation[i]));
    std::fputc('\n', stderr);
    CONTEXT context = *info->ContextRecord;
    STACKFRAME64 frame{};
    frame.AddrPC = {context.Rip, 0, AddrModeFlat};
    frame.AddrFrame = {context.Rbp, 0, AddrModeFlat};
    frame.AddrStack = {context.Rsp, 0, AddrModeFlat};
    for (int depth = 0; depth < 60 &&
         StackWalk64(IMAGE_FILE_MACHINE_AMD64, process, GetCurrentThread(), &frame, &context, nullptr,
                     SymFunctionTableAccess64, SymGetModuleBase64, nullptr) && frame.AddrPC.Offset; ++depth) {
        alignas(SYMBOL_INFO) char storage[sizeof(SYMBOL_INFO) + 1024]{};
        auto* symbol = reinterpret_cast<SYMBOL_INFO*>(storage);
        symbol->SizeOfStruct = sizeof(SYMBOL_INFO);
        symbol->MaxNameLen = 1000;
        DWORD64 offset = 0;
        SymFromAddr(process, frame.AddrPC.Offset, &offset, symbol);
        IMAGEHLP_LINE64 line{};
        line.SizeOfStruct = sizeof(line);
        DWORD column = 0;
        const bool lined = SymGetLineFromAddr64(process, frame.AddrPC.Offset, &column, &line);
        std::fprintf(stderr, "PROBE  #%d %s+0x%llx %s:%lu\n", depth, symbol->Name,
                     static_cast<unsigned long long>(offset), lined ? line.FileName : "?", lined ? line.LineNumber : 0);
    }
    std::fflush(stderr);
    return EXCEPTION_EXECUTE_HANDLER;
}

void probe_install_crash_handler() { SetUnhandledExceptionFilter(&probe_crash); }
