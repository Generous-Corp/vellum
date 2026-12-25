// closer METHOD open|save|replace: which request ends an IFileDialog that runs
// on its own thread, sent from a timer on that thread. No Pulp code.
#define NOMINMAX
#include <windows.h>
#include <commctrl.h>
#include <shobjidl.h>
#include <atomic>
#include <cstdio>
#include <string>
#include <thread>
static std::atomic<bool> cancelled{false}, over{false};
static std::atomic<int> ticks{0};
static std::string method;
static IFileDialog* dialog = nullptr;
static HWND own_window() {
    HWND w = nullptr; IOleWindow* o = nullptr;
    const HRESULT q = dialog->QueryInterface(IID_PPV_ARGS(&o));
    HRESULT g = E_FAIL;
    if (SUCCEEDED(q)) { g = o->GetWindow(&w); o->Release(); }
    static int said = 0;
    if (cancelled && said++ < 2) std::printf("IOleWindow %08lx GetWindow %08lx hwnd %p\n", q, g, (void*)w);
    return w;
}
static void CALLBACK tick(HWND, UINT, UINT_PTR, DWORD) {
    ++ticks;
    if (!cancelled) return;
    const HWND own = own_window();
    EnumThreadWindows(GetCurrentThreadId(), [](HWND t, LPARAM p) -> BOOL {
        wchar_t c[16] = {}; GetClassNameW(t, c, 16);
        if (t != (HWND)p && IsWindowVisible(t) && !wcscmp(c, L"#32770")) {
            PostMessageW(t, TDM_CLICK_BUTTON, IDNO, 0); PostMessageW(t, WM_COMMAND, IDNO, 0); PostMessageW(t, WM_CLOSE, 0, 0);
        }
        return TRUE; }, (LPARAM)own);
    static int said = 0;
    if (method == "close") {
        const HRESULT hr = dialog->Close(HRESULT_FROM_WIN32(ERROR_CANCELLED));
        if (said++ < 3) std::printf("Close %08lx\n", hr);
    } else if (own && IsWindowEnabled(own)) {
        if (method == "wmclose") PostMessageW(own, WM_CLOSE, 0, 0);
        if (method == "idcancel") PostMessageW(own, WM_COMMAND, IDCANCEL, 0);
        if (method == "close+idcancel") { dialog->Close(HRESULT_FROM_WIN32(ERROR_CANCELLED)); PostMessageW(own, WM_COMMAND, IDCANCEL, 0); }
    }
}
static HWND find() { HWND w = FindWindowW(L"#32770", L"closer test"); return w && IsWindowVisible(w) ? w : nullptr; }
static void pump(int ms) {
    for (const auto end = GetTickCount64() + ms; GetTickCount64() < end; Sleep(5)) {
        MSG m; while (PeekMessageW(&m, nullptr, 0, 0, PM_REMOVE)) { TranslateMessage(&m); DispatchMessageW(&m); }
    }
}
int main(int argc, char** argv) {
    setvbuf(stdout, nullptr, _IONBF, 0);
    method = argv[1]; const std::string what = argv[2]; const bool save = what != "open";
    wchar_t tmp[MAX_PATH]; GetTempPathW(MAX_PATH, tmp); const std::wstring file = std::wstring(tmp) + L"closer-test.wav";
    CloseHandle(CreateFileW(file.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_ALWAYS, 0, nullptr));
    HWND owner = CreateWindowExW(0, L"STATIC", L"owner", WS_OVERLAPPEDWINDOW | WS_VISIBLE, 0, 0, 400, 300, nullptr, nullptr, nullptr, nullptr);
    HRESULT shown = E_PENDING;
    std::thread t([&] {
        CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE);
        CoCreateInstance(save ? __uuidof(FileSaveDialog) : __uuidof(FileOpenDialog), nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&dialog));
        dialog->SetTitle(L"closer test"); if (what == "replace") dialog->SetFileName(file.c_str());
        const UINT_PTR id = SetTimer(nullptr, 0, 50, tick);
        shown = dialog->Show(owner); KillTimer(nullptr, id); dialog->Release(); CoUninitialize(); over = true;
    });
    HWND d = nullptr; for (int i = 0; i < 300 && !(d = find()); ++i) pump(100);
    std::printf("%s %s: dialog %p, ticks so far %d\n", method.c_str(), what.c_str(), (void*)d, ticks.load());
    pump(1000);
    if (what == "replace") { PostMessageW(d, WM_COMMAND, IDOK, 0); for (int i = 0; i < 100 && IsWindowEnabled(d); ++i) pump(100); pump(500); std::printf("prompt up: %d\n", !IsWindowEnabled(d)); }
    const int before = ticks; const auto start = GetTickCount64(); cancelled = true;
    HANDLE h = t.native_handle(); // like a scope that is destroyed: answers sent messages only
    while (GetTickCount64() - start < 15000) {
        const DWORD r = MsgWaitForMultipleObjects(1, &h, FALSE, 200, QS_SENDMESSAGE);
        if (r == WAIT_OBJECT_0) break;
        MSG m; PeekMessageW(&m, nullptr, 0, 0, PM_NOREMOVE | PM_QS_SENDMESSAGE);
    }
    std::printf("RESULT %s %s: %s after %llu ms, ticks %d, Show %08lx, owner enabled %d\n", method.c_str(), what.c_str(), over ? "closed" : "STILL OPEN",
                GetTickCount64() - start, ticks - before, shown, IsWindowEnabled(owner));
    ExitProcess(over ? 0 : 1);
}
