// Windows UI Automation providers for registered painted text.
// Each provider exposes the node's name, ID and role. These providers are
// looked up by ID and are separate from the HWND fragment tree.

#ifdef _WIN32

#include <vellum/view/text_accessibility.hpp>

#include "accessibility_win_util.hpp"
#include <UIAutomation.h>

#include <atomic>
#include <mutex>
#include <string>
#include <unordered_map>
#include <vector>

namespace vellum::view {

namespace {

// Map an enum TextAccessibilityRole → UIA control-type ID. The numeric
// constants come from the UIA control-type enumeration documented at:
// https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-controltype-ids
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

using uia_detail::make_bstr;

}  // namespace

// ── WindowsTextAccessibilityProvider ─────────────────────────────────────────
//
// One instance per registered TextAccessibilityNode. Implements the
// minimal IRawElementProviderSimple surface UIA needs to expose the node
// as a discoverable control: a control-type, a name (the text content),
// and IsControlElement / IsContentElement booleans so the element is
// reachable through both the control tree and the content tree.
//
// The class is final so the inheritance chain doesn't accidentally grow;
// the IRawElementProviderSimple vtable is the only COM surface this
// backend needs.
class WindowsTextAccessibilityProvider final : public IRawElementProviderSimple {
public:
    explicit WindowsTextAccessibilityProvider(const TextAccessibilityNode& node)
        : node_(node) {}

    // ── IUnknown ──────────────────────────────────────────────────────
    IFACEMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_POINTER;
        if (riid == __uuidof(IUnknown) ||
            riid == __uuidof(IRawElementProviderSimple)) {
            *ppv = static_cast<IRawElementProviderSimple*>(this);
            AddRef();
            return S_OK;
        }
        *ppv = nullptr;
        return E_NOINTERFACE;
    }

    IFACEMETHODIMP_(ULONG) AddRef() override {
        return static_cast<ULONG>(refs_.fetch_add(1, std::memory_order_relaxed) + 1);
    }

    IFACEMETHODIMP_(ULONG) Release() override {
        const auto prev = refs_.fetch_sub(1, std::memory_order_acq_rel);
        if (prev == 1) {
            delete this;
            return 0;
        }
        return static_cast<ULONG>(prev - 1);
    }

    // ── IRawElementProviderSimple ────────────────────────────────────
    IFACEMETHODIMP get_ProviderOptions(ProviderOptions* pRetVal) override {
        if (!pRetVal) return E_POINTER;
        // Server-side provider: the process owning this object is the
        // one that originated it. UIA uses this hint to decide whether
        // to marshal calls across a process boundary.
        *pRetVal = ProviderOptions_ServerSideProvider;
        return S_OK;
    }

    IFACEMETHODIMP GetPatternProvider(PATTERNID /*patternId*/,
                                       IUnknown** pRetVal) override {
        // No patterns advertised yet. Returning nullptr here is the documented
        // way to tell UIA the pattern is not supported.
        if (!pRetVal) return E_POINTER;
        *pRetVal = nullptr;
        return S_OK;
    }

    IFACEMETHODIMP GetPropertyValue(PROPERTYID propertyId,
                                     VARIANT* pRetVal) override {
        if (!pRetVal) return E_POINTER;
        VariantInit(pRetVal);

        // Snapshot node_ under node_mu_ so a concurrent same-id
        // re-register (which calls update_node()) cannot mutate the
        // backing strings / role while we read them. Holding the lock
        // for the snapshot copy keeps the critical section bounded;
        // BSTR allocation runs against the local snapshot outside it.
        TextAccessibilityNode snap;
        {
            std::lock_guard<std::mutex> lock(node_mu_);
            snap = node_;
        }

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

    IFACEMETHODIMP get_HostRawElementProvider(
        IRawElementProviderSimple** pRetVal) override {
        // The TextAccessibilityNode registry is HWND-agnostic, nodes
        // are owned by the painted-text surface, not by any particular
        // window. The host provider chain belongs to the per-window
        // root in accessibility_win.cpp; returning nullptr here is the
        // documented "no host" answer and keeps this provider standalone.
        if (!pRetVal) return E_POINTER;
        *pRetVal = nullptr;
        return S_OK;
    }

    // Preserve provider identity when a node is registered again under the
    // same ID. Serialize updates with property reads on UIA callback threads.
    void update_node(const TextAccessibilityNode& node) {
        std::lock_guard<std::mutex> lock(node_mu_);
        node_ = node;
    }

private:
    ~WindowsTextAccessibilityProvider() = default;

    // Guards every access to node_. The registry's own mutex serializes
    // register / unregister, but UIA may call GetPropertyValue on
    // separate threads (and the registry releases its mutex before
    // returning), so node_ needs its own lock for the read path.
    std::mutex node_mu_;
    TextAccessibilityNode node_;
    std::atomic<LONG> refs_{1};
};

namespace {

struct Registry {
    std::mutex mu;
    // Shadow map for cross-platform snapshot semantics. Same shape as
    // the default backend so snapshot_accessibility_nodes() doesn't need
    // to round-trip through COM.
    std::unordered_map<std::string, TextAccessibilityNode> nodes;
    // Per-id COM provider. The map holds exactly one strong reference
    // per entry; replacing or erasing the entry Release()s that ref.
    std::unordered_map<std::string, WindowsTextAccessibilityProvider*> providers;
};

Registry& registry() {
    static Registry r;
    return r;
}

}  // namespace

std::string_view accessibility_backend_name() noexcept {
    return "windows-uia";
}

void register_text_accessibility_node(const TextAccessibilityNode& node) {
    auto& r = registry();
    std::lock_guard<std::mutex> lock(r.mu);

    // Shadow-map update, identical semantics to the default backend.
    r.nodes[node.id] = node;

    // Same-id update: keep the existing provider pointer so AT clients
    // that have cached it continue to resolve through us. The node
    // value the provider mirrors gets replaced in-place.
    auto it = r.providers.find(node.id);
    if (it != r.providers.end()) {
        it->second->update_node(node);
        return;
    }

    // First-time registration: construct the provider with +1 refcount
    // and stash it. The registry now owns that single ref; subsequent
    // QueryInterface / GetPatternProvider calls from UIA AddRef and
    // Release on their own copies.
    auto* prov = new WindowsTextAccessibilityProvider(node);
    r.providers.emplace(node.id, prov);
}

void unregister_text_accessibility_node(std::string_view id) {
    auto& r = registry();
    std::lock_guard<std::mutex> lock(r.mu);
    const std::string key(id);
    r.nodes.erase(key);
    auto it = r.providers.find(key);
    if (it != r.providers.end()) {
        // Drop the registry's +1 ref. Any UIA-cached client refs keep
        // the object alive until they're released; the object becomes
        // orphaned (no longer findable through the registry) but no
        // UAF can happen because the COM refcount is the sole truth.
        it->second->Release();
        r.providers.erase(it);
    }
}

std::vector<TextAccessibilityNode> snapshot_accessibility_nodes() {
    auto& r = registry();
    std::lock_guard<std::mutex> lock(r.mu);
    std::vector<TextAccessibilityNode> out;
    out.reserve(r.nodes.size());
    for (const auto& [_, node] : r.nodes) {
        out.push_back(node);
    }
    return out;
}

// ── Test hook ─────────────────────────────────────────────────────────────
//
// Return an owned COM reference so the caller can query the provider even
// after the node leaves the registry.
extern "C" IRawElementProviderSimple*
vellum_text_accessibility_lookup_windows(const char* id_utf8) {
    if (!id_utf8) return nullptr;
    auto& r = registry();
    std::lock_guard<std::mutex> lock(r.mu);
    auto it = r.providers.find(std::string(id_utf8));
    if (it == r.providers.end()) return nullptr;
    it->second->AddRef();
    return it->second;
}

}  // namespace vellum::view

#endif  // _WIN32
