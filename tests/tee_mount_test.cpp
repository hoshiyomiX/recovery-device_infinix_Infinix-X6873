#include "tee_mount_check.h"
#include <cassert>

int main() {
    const std::string valid = "147 57 8:42 / /mnt/vendor/persist ro,nosuid,nodev,noatime shared:50 - ext4 /dev/block/sdc10 ro,seclabel\n";
    assert(valid_mount(valid, "8:42"));
    assert(!valid_mount("", "8:42"));
    assert(!valid_mount(valid, "8:41"));
    assert(!valid_mount(valid + valid, "8:42"));
    for (auto s : {"ro,nosuid", "ext4", " / /", "nodev"}) {
        auto bad = valid;
        bad.replace(bad.find(s), std::string(s).size(), "bad");
        assert(!valid_mount(bad, "8:42"));
    }
    assert(!valid_mount(valid + "148 147 8:43 / /mnt/vendor/persist/mcRegistry ro - ext4 /dev/block/sdc11 ro\n", "8:42"));
    assert(ready(valid, "8:42", true, true));
    assert(!ready(valid, "8:42", false, true));
    assert(!ready(valid, "8:42", true, false));
}
