#pragma once

#include <algorithm>
#include <string>

namespace fox {
template<class Clock, class Sleep, class Probe>
bool wait_ready(Clock now, Sleep pause, Probe probe) {
    const auto end = now() + 60000;
    while (now() < end) {
        if (probe(0) && probe(1) && probe(2) && probe(3)) return now() < end;
        const auto remaining = end - now();
        if (remaining <= 0) break;
        pause(std::min<int>(100, remaining));
    }
    return false;
}

inline bool verified(bool transport_ok, int status) {
    // IGatekeeper V1: STATUS_OK and STATUS_REENROLL only.
    return transport_ok && (status == 0 || status == 1);
}

inline bool repair_allowed(bool recovery, const std::string& mount) {
    return !recovery || (mount != "/data" && mount != "/metadata");
}
}  // namespace fox
