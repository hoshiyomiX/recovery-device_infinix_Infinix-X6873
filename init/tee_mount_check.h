#pragma once

#include <sstream>
#include <string>

// mountinfo fields 1-6, optional propagation fields, then '-' and filesystem.
inline bool valid_mount(const std::string& text, const std::string& device) {
    std::istringstream input(text);
    std::string line;
    bool found = false;
    while (std::getline(input, line)) {
        std::istringstream fields(line);
        std::string id, parent, dev, root, target, options, word;
        if (!(fields >> id >> parent >> dev >> root >> target >> options)) return false;
        if (target.find("/mnt/vendor/persist/") == 0) return false;
        if (target != "/mnt/vendor/persist") continue;
        if (found || root != "/" || dev != device) return false;
        options = "," + options + ",";
        for (const char* flag : {",ro,", ",nosuid,", ",nodev,"}) {
            if (options.find(flag) == std::string::npos) return false;
        }
        if (options.find(",rw,") != std::string::npos) return false;
        while (fields >> word && word != "-") {}
        std::string type, source, super;
        if (!(fields >> type >> source >> super) || type != "ext4" ||
            source.find("/dev/block/") != 0 || ("," + super + ",").find(",ro,") == std::string::npos)
            return false;
        found = true;
    }
    return found;
}

inline bool ready(const std::string& text, const std::string& device, bool registry, bool nodes) {
    return registry && nodes && valid_mount(text, device);
}
