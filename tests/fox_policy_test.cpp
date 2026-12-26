#include "fox_policy.h"
#include <cassert>

int main() {
    for (int missing = 0; missing < 4; ++missing) {
        int now = 0;
        assert(!fox::wait_ready([&]{return now;}, [&](int n){assert(n<=100); now+=n;},
                               [&](int service){return service != missing;}));
        assert(now == 60000);
    }
    int now = 0;
    assert(fox::wait_ready([&]{return now;}, [&](int n){now+=n;},
                           [&](int service){return service != 2 || now >= 59900;}));
    assert(now == 59900);
    assert(!fox::verified(false,0));
    assert(!fox::verified(true,-1));
    assert(!fox::verified(true,-2));
    assert(!fox::verified(true,42));
    assert(fox::verified(true,0));
    assert(fox::verified(true,1));
    assert(!fox::repair_allowed(true,"/data"));
    assert(!fox::repair_allowed(true,"/metadata"));
    assert(fox::repair_allowed(false,"/data"));
    assert(fox::repair_allowed(true,"/cache"));
}
