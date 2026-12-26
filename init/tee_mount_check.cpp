#include "tee_mount_check.h"

#include <android-base/file.h>
#include <android-base/properties.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>

int main() {
    constexpr char property[] = "vendor.recovery.persist_ready";
    if (!android::base::SetProperty(property, "0")) return 1;
    struct stat block{}, mount{}, registry{};
    if (stat("/dev/block/by-name/persist", &block) || !S_ISBLK(block.st_mode) ||
        lstat("/mnt/vendor/persist", &mount) || !S_ISDIR(mount.st_mode) ||
        mount.st_dev != block.st_rdev) return 1;

    const bool real = !lstat("/mnt/vendor/persist/mcRegistry", &registry) &&
                      S_ISDIR(registry.st_mode) && registry.st_dev == mount.st_dev;
    bool nodes = true;
    for (const char* path : {"/dev/mobicore", "/dev/mobicore-user", "/dev/rpmb0"}) {
        struct stat node{};
        if (lstat(path, &node) || !S_ISCHR(node.st_mode)) nodes = false;
    }
    const auto dev = std::to_string(major(block.st_rdev)) + ":" + std::to_string(minor(block.st_rdev));
    std::string info;
    if (!android::base::ReadFileToString("/proc/self/mountinfo", &info) ||
        !ready(info, dev, real, nodes)) return 1;
    return android::base::SetProperty(property, "1") ? 0 : 1;
}
