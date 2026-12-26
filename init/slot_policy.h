#pragma once

#include <cstdint>
#include <string>

namespace fox {
inline std::string physical_slot(const std::string& suffix, const std::string& slot) {
    if ((suffix != "_a" && suffix != "_b") || (!slot.empty() && suffix != "_" + slot)) return {};
    return suffix;
}

inline std::string resolve_boot_target(const std::string& part, const std::string& op,
                                       const std::string& suffix, const std::string& slot,
                                       const std::string& request, const std::string& resolved) {
    if (part != "boot" && part != "init_boot" && part != "vendor_boot") return {};
    if (op != "backup" && op != "restore" && op != "flash") return {};
    const auto active = physical_slot(suffix, slot);
    if (active.empty() || (request != "active" && request != active)) return {};
    return resolved == part + active ? resolved : std::string{};
}

template<class Operation>
bool with_boot_target(const std::string& part, const std::string& op, const std::string& suffix,
                      const std::string& slot, const std::string& request, const std::string& resolved,
                      uint64_t expected, uint64_t observed, Operation operation) {
    const auto target = resolve_boot_target(part,op,suffix,slot,request,resolved);
    return !target.empty() && expected && expected == observed && operation(target);
}
}  // namespace fox
