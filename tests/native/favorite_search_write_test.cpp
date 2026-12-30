#include <cassert>
#include <cstddef>
#include <cstdint>
#include <cwchar>
#include <vector>
#include "../../native/favorite-search-write.inc"

using V=FavoriteSearchValueState;
struct Fixture {
    std::vector<V> samples;
    std::size_t sample=0;
    unsigned reads=0,pauses=0;
    std::uint64_t now=0,read_cost=0;
    V run() {
        return favorite_search_settle(
            [&] { ++reads; now+=read_cost; return sample<samples.size()?samples[sample++]:V::pending; },
            [&] { return now; },
            [&](unsigned delay) { ++pauses; now+=delay; });
    }
};
int main() {
    // A fully accepted/complete sequence alone does not prove the Value.
    assert(favorite_search_full_dispatch(0,3,3));
    assert(favorite_search_full_dispatch(98,3,3)); // final guard lost
    assert(!favorite_search_full_dispatch(98,2,3)); // mid-sequence loss
    assert(!favorite_search_full_dispatch(99,3,3)); // partial key event
    assert(!favorite_search_full_dispatch(96,0,3)); // no input
    assert(!favorite_search_full_dispatch(0,0,0));
    // Exact UTF-16 units only; provider prefixes are pending, not success.
    const wchar_t query[]={L'A',0xd83e,0xde77,L'B',0};
    assert(favorite_search_prefix(L"",0,query));
    assert(favorite_search_prefix(query,4,query));
    assert(favorite_search_prefix(query,3,query));
    assert(!favorite_search_prefix(L"B",1,query));
    const wchar_t embedded[]={L'A',0,L'B',0};
    assert(!favorite_search_prefix(embedded,3,query));
    { Fixture f{{V::exact,V::exact}}; assert(f.run()==V::exact && f.reads==2 && f.pauses==1); }
    { Fixture f{{V::pending,V::pending,V::exact,V::exact}}; assert(f.run()==V::exact && f.reads==4); }
    { Fixture f{{V::exact,V::pending,V::exact,V::exact}}; assert(f.run()==V::exact && f.reads==4); }
    { Fixture f{{V::exact,V::pending,V::exact}}; assert(f.run()==V::pending && f.reads==6); }
    { Fixture f{{V::exact,V::blocked,V::exact,V::exact}}; assert(f.run()==V::blocked && f.reads==2); }
    { Fixture f{{V::blocked,V::exact,V::exact}}; assert(f.run()==V::blocked && f.reads==1 && !f.pauses); }
    { Fixture f{{V::exact,V::exact}}; f.read_cost=2000; assert(f.run()==V::pending && f.reads==2); }
    { Fixture f{{V::exact,V::exact}}; f.read_cost=4000; assert(f.run()==V::pending && f.reads==1 && !f.pauses); }
}
