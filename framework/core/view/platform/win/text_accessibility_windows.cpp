// Windows UI Automation fragments for painted text registered by an HWND host.

#ifdef _WIN32

#include <vellum/view/text_accessibility.hpp>

#include "accessibility_win_providers.hpp"

#include <map>

namespace vellum::view {
namespace {

long control_type_for(TextAccessibilityRole role) {
    switch (role) {
        case TextAccessibilityRole::Label:      return UIA_TextControlTypeId;       // 50020
        case TextAccessibilityRole::Button:     return UIA_ButtonControlTypeId;     // 50000
        case TextAccessibilityRole::TextEditor: return UIA_EditControlTypeId;       // 50004
        case TextAccessibilityRole::Heading:    return UIA_HeaderControlTypeId;     // 50034
        case TextAccessibilityRole::Other:
        default:                                return UIA_CustomControlTypeId;     // 50025
    }
}

struct RegisteredText {
    TextAccessibilityNode node;
    std::uint32_t serial = 0;
};

struct Registry {
    std::mutex mutex;
    std::map<std::string, RegisteredText, std::less<>> nodes;
    std::uint32_t next_serial = 1;
};

Registry& registry() {
    static Registry state;
    return state;
}

// The fragment holds a COM reference, so clients can cache it after either
// the HWND or the text registration has been retired. There is no cycle:
// the HWND provider looks up text fragments in the registry on navigation.
class WindowsTextAccessibilityProvider final : public IRawElementProviderSimple,
                                               public IRawElementProviderFragment {
public:
    WindowsTextAccessibilityProvider(PulpHostProvider& host, const RegisteredText& entry)
        : host_(host), id_(entry.node.id), serial_(entry.serial) {
        host_.AddRef();
    }

    IFACEMETHODIMP QueryInterface(REFIID iid, void** out) override {
        if (!out) return E_POINTER;
        *out = nullptr;
        if (iid == __uuidof(IUnknown) || iid == __uuidof(IRawElementProviderSimple))
            *out = static_cast<IRawElementProviderSimple*>(this);
        else if (iid == __uuidof(IRawElementProviderFragment))
            *out = static_cast<IRawElementProviderFragment*>(this);
        else
            return E_NOINTERFACE;
        AddRef();
        return S_OK;
    }

    IFACEMETHODIMP_(ULONG) AddRef() override { return ++refs_; }
    IFACEMETHODIMP_(ULONG) Release() override {
        const ULONG remaining = --refs_;
        if (!remaining) delete this;
        return remaining;
    }

    IFACEMETHODIMP get_ProviderOptions(ProviderOptions* out) override {
        return host_.get_ProviderOptions(out);
    }

    IFACEMETHODIMP GetPatternProvider(PATTERNID, IUnknown** out) override {
        if (!out) return E_POINTER;
        *out = nullptr;
        return S_OK;
    }

    IFACEMETHODIMP GetPropertyValue(PROPERTYID propertyId, VARIANT* pRetVal) override {
        if (!pRetVal) return E_POINTER;
        VariantInit(pRetVal);

        PulpHostProvider::Call call(host_);
        TextAccessibilityNode snap;
        if (!call || !read_node(call.session()->hwnd, &snap)) return UIA_E_ELEMENTNOTAVAILABLE;

        switch (propertyId) {
            case UIA_NamePropertyId: {
                BSTR bs = make_bstr(snap.text);
                if (bs) {
                    pRetVal->vt = VT_BSTR;
                    pRetVal->bstrVal = bs;
                }
                break;
            }
            case UIA_AutomationIdPropertyId: {
                BSTR bs = make_bstr(snap.id);
                if (bs) {
                    pRetVal->vt = VT_BSTR;
                    pRetVal->bstrVal = bs;
                }
                break;
            }
            case UIA_ControlTypePropertyId: {
                pRetVal->vt = VT_I4;
                pRetVal->lVal = control_type_for(snap.role);
                break;
            }
            case UIA_IsControlElementPropertyId:
            case UIA_IsContentElementPropertyId: {
                pRetVal->vt = VT_BOOL;
                pRetVal->boolVal = VARIANT_TRUE;
                break;
            }
            case UIA_FrameworkIdPropertyId: {
                // Match the host provider in accessibility_win.cpp so
                // UIA clients can filter on "Vellum".
                pRetVal->vt = VT_BSTR;
                pRetVal->bstrVal = SysAllocString(L"Vellum");
                break;
            }
            default:
                // Leave the property unset for UIA.
                break;
        }
        return S_OK;
    }

    IFACEMETHODIMP get_HostRawElementProvider(IRawElementProviderSimple** out) override {
        if (!out) return E_POINTER;
        *out = nullptr;
        return S_OK;
    }

    IFACEMETHODIMP Navigate(NavigateDirection direction, IRawElementProviderFragment** out) override {
        if (!out) return E_POINTER;
        *out = nullptr;
        PulpHostProvider::Call call(host_);
        if (!call || !read_node(call.session()->hwnd)) return UIA_E_ELEMENTNOTAVAILABLE;
        if (direction == NavigateDirection_Parent) {
            host_.AddRef();
            *out = static_cast<IRawElementProviderFragment*>(&host_);
        } else if (direction == NavigateDirection_NextSibling) {
            *out = find_uia_text(host_, call.session()->hwnd, true, id_);
        } else if (direction == NavigateDirection_PreviousSibling) {
            *out = find_uia_text(host_, call.session()->hwnd, false, id_);
            if (!*out) *out = host_.view_child(false);
        }
        return S_OK;
    }

    IFACEMETHODIMP GetRuntimeId(SAFEARRAY** out) override {
        if (!out) return E_POINTER;
        *out = nullptr;
        PulpHostProvider::Call call(host_);
        if (!call || !read_node(call.session()->hwnd)) return UIA_E_ELEMENTNOTAVAILABLE;
        // View fragments use two components and reserve zero. Painted text
        // uses a distinct prefix and retains its identity across upserts.
        LONG ids[] = {uia::kUiaAppendRuntimeId, 0, static_cast<LONG>(serial_)};
        auto* array = SafeArrayCreateVector(VT_I4, 0, 3);
        if (!array) return E_OUTOFMEMORY;
        for (LONG i = 0; i < 3; ++i) {
            const auto result = SafeArrayPutElement(array, &i, &ids[i]);
            if (FAILED(result)) {
                SafeArrayDestroy(array);
                return result;
            }
        }
        *out = array;
        return S_OK;
    }

    IFACEMETHODIMP get_BoundingRectangle(UiaRect* out) override {
        if (!out) return E_POINTER;
        *out = {}; // The text registry has no layout geometry.
        return S_OK;
    }

    IFACEMETHODIMP GetEmbeddedFragmentRoots(SAFEARRAY** out) override {
        if (!out) return E_POINTER;
        *out = nullptr;
        return S_OK;
    }

    IFACEMETHODIMP SetFocus() override { return UIA_E_NOTSUPPORTED; }

    IFACEMETHODIMP get_FragmentRoot(IRawElementProviderFragmentRoot** out) override {
        if (!out) return E_POINTER;
        *out = nullptr;
        PulpHostProvider::Call call(host_);
        if (!call || !read_node(call.session()->hwnd)) return UIA_E_ELEMENTNOTAVAILABLE;
        return host_.get_FragmentRoot(out);
    }

private:
    ~WindowsTextAccessibilityProvider() { host_.Release(); }

    bool read_node(HWND hwnd, TextAccessibilityNode* out = nullptr) const {
        auto& state = registry();
        std::lock_guard lock(state.mutex);
        const auto it = state.nodes.find(id_);
        if (it == state.nodes.end() || it->second.serial != serial_ ||
            it->second.node.host_handle != hwnd)
            return false;
        if (out) *out = it->second.node;
        return true;
    }

    PulpHostProvider& host_;
    const std::string id_;
    const std::uint32_t serial_;
    std::atomic<ULONG> refs_{1};
};

} // namespace

IRawElementProviderFragment* find_uia_text(PulpHostProvider& host, HWND hwnd, bool forward,
                                           std::optional<std::string_view> from) {
    if (!hwnd) return nullptr;
    auto& state = registry();
    std::lock_guard lock(state.mutex);
    const auto& nodes = state.nodes;
    if (forward) {
        for (auto it = from ? nodes.upper_bound(*from) : nodes.begin(); it != nodes.end(); ++it) {
            if (it->second.node.host_handle == hwnd)
                return new WindowsTextAccessibilityProvider(host, it->second);
        }
    } else {
        auto it = from ? nodes.lower_bound(*from) : nodes.end();
        while (it != nodes.begin()) {
            --it;
            if (it->second.node.host_handle == hwnd)
                return new WindowsTextAccessibilityProvider(host, it->second);
        }
    }
    return nullptr;
}

std::string_view accessibility_backend_name() noexcept {
    return "windows-uia";
}

void register_text_accessibility_node(const TextAccessibilityNode& node) {
    auto& state = registry();
    std::lock_guard lock(state.mutex);
    auto [it, inserted] = state.nodes.try_emplace(node.id);
    auto& entry = it->second;
    if (inserted || entry.node.host_handle != node.host_handle)
        entry.serial = state.next_serial++;
    entry.node = node;
}

void unregister_text_accessibility_node(std::string_view id) {
    auto& state = registry();
    std::lock_guard lock(state.mutex);
    const auto it = state.nodes.find(id);
    if (it != state.nodes.end()) state.nodes.erase(it);
}

std::vector<TextAccessibilityNode> snapshot_accessibility_nodes() {
    auto& state = registry();
    std::lock_guard lock(state.mutex);
    std::vector<TextAccessibilityNode> out;
    out.reserve(state.nodes.size());
    for (const auto& [_, entry] : state.nodes)
        out.push_back(entry.node);
    return out;
}

} // namespace vellum::view

#endif // _WIN32
