#include "slot_policy.h"
#include <cassert>
#include <sstream>
#include <iostream>
#include <cstdio>

int main() {
    std::string line;
    int count = 0;
    while (std::getline(std::cin,line)) {
        std::istringstream in(line);
        std::string part, op, suffix, slot, request, target, want;
        for (auto* field : {&part,&op,&suffix,&slot,&request,&target,&want})
            assert(std::getline(in,*field,'|'));
        for (bool changed : {false,true}) {
            int opens = 0;
            auto result = fox::with_boot_target(part,op,suffix,slot,request,target,42,changed ? 43 : 42,
                [&](const std::string& name) {
                    ++opens;
                    assert(name == target);
                    auto* file = std::tmpfile();
                    assert(file);
                    if (op != "backup") assert(std::fputc(1,file) == 1);
                    return std::fclose(file) == 0;
                });
            assert(result == (!changed && want == "1"));
            assert(opens == int(result));
        }
        ++count;
    }
    assert(count > 0);
}
