// A native accepted down/up sequence is not text evidence. Only a complete
// sequence with normal return or final guard loss can enter readback; a
// partially accepted Unicode unit is explicitly unconfirmed and never replayed.
static bool favorite_search_full_dispatch(int result,size_t completed,size_t requested) {
    return requested>0 && completed==requested && (result==0 || result==98);
}

// Prefixes are only a categorical pending observation after dispatch. They
// never authorize input, open, cleanup, or completion.
static bool favorite_search_prefix(const wchar_t *value,size_t length,const wchar_t *query) {
    const size_t total=wcslen(query);
    return value && length<=total && wmemcmp(value,query,length)==0;
}

enum class FavoriteSearchValueState { exact, pending, blocked };

// The only callbacks here are read/clock/wait. Two consecutive exact reads
// prove an already-dispatched scoped write. Contradictions and deadline
// expiration fail closed; no input or second writer is possible here.
template<class Observe,class Clock,class Pause>
static FavoriteSearchValueState favorite_search_settle(Observe observe,Clock clock,Pause pause) {
    constexpr unsigned wait_ms=100,limit_ms=4000,max_reads=6;
    const auto start=clock();
    unsigned streak=0;
    for(unsigned i=0;i<max_reads && clock()-start<limit_ms;++i) {
        const auto state=observe();
        if(state==FavoriteSearchValueState::blocked) return state;
        if(clock()-start>=limit_ms) break;
        streak=state==FavoriteSearchValueState::exact?streak+1:0;
        if(streak==2) return FavoriteSearchValueState::exact;
        const auto elapsed=clock()-start;
        if(elapsed>=limit_ms) break;
        const auto remaining=limit_ms-elapsed;
        if(i+1<max_reads) pause(remaining<wait_ms?remaining:wait_ms);
    }
    return FavoriteSearchValueState::pending;
}
