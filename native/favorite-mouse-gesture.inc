// One native double-click gesture. Kept independent of Win32 so a
// deterministic fixture can verify timing/stop semantics without Kakao,
// a GUI, or synthetic messages to any real chat.
enum class FavoriteMousePost { ready, release_pending, blocked };
enum class FavoriteMouseResult {
    cursor_changed, first_uncertain, first_dispatched, after_first_changed,
    release_unconfirmed, interval_unverified, interval_elapsed,
    double_uncertain, double_dispatched
};

template<class Period,class Clock,class Pause,class Pointer,class MainLeft,class Post,class Dispatch>
static FavoriteMouseResult favorite_mouse_gesture(Period period,Clock clock,Pause pause,
        Pointer pointer,MainLeft main_left,Post post,Dispatch dispatch) {
    const auto limit=period();
    if(limit<50) return FavoriteMouseResult::interval_unverified;
    if(!pointer()) return FavoriteMouseResult::cursor_changed;
    const auto first=clock();
    if(!dispatch()) return FavoriteMouseResult::first_uncertain;
    // This is a single double-click, not two UIA actions. A normal first
    // click may select the row and move focus out of the search Edit.
    // Only cheap native receiver/point/queue checks belong between clicks.
    pause(limit/5<80?limit/5:80);
    const auto release_limit=limit<140?limit:140;
    for(;;) {
        if(main_left()) return FavoriteMouseResult::first_dispatched;
        if(period()!=limit || clock()-first>=limit) return FavoriteMouseResult::interval_elapsed;
        const auto state=post();
        if(main_left()) return FavoriteMouseResult::first_dispatched;
        if(state==FavoriteMousePost::blocked) return FavoriteMouseResult::after_first_changed;
        if(state==FavoriteMousePost::ready) break;
        // An accepted down/up can still be finishing in the native queue.
        // Poll only its release, never move the cursor or send more input.
        const auto elapsed=clock()-first;
        if(elapsed>=release_limit) return FavoriteMouseResult::release_unconfirmed;
        const auto remaining=release_limit-elapsed;
        pause(remaining<10?remaining:10);
    }
    if(main_left()) return FavoriteMouseResult::first_dispatched;
    if(period()!=limit || clock()-first>=limit) return FavoriteMouseResult::interval_elapsed;
    const auto final_state=post();
    if(main_left()) return FavoriteMouseResult::first_dispatched;
    if(final_state==FavoriteMousePost::release_pending) return FavoriteMouseResult::release_unconfirmed;
    if(final_state==FavoriteMousePost::blocked) return FavoriteMouseResult::after_first_changed;
    if(period()!=limit || clock()-first>=limit) return FavoriteMouseResult::interval_elapsed;
    if(!dispatch()) return FavoriteMouseResult::double_uncertain;
    return FavoriteMouseResult::double_dispatched;
}
