// Wine may acknowledge a single cursor warp before its position observation
// settles. Only repeat a READ while all non-position witnesses remain valid.
// No second warp/click and no tolerance for a neighboring or foreign point.
enum class FavoritePointerObservation { ready, position_pending, blocked };
template<class Observe,class Pause>
static bool favorite_pointer_settle(Observe observe,Pause pause) {
    for(unsigned i=0;i<5;++i) {
        const auto state=observe();
        if(state==FavoritePointerObservation::ready) return true;
        if(state!=FavoritePointerObservation::position_pending || i==4) return false;
        pause(50);
    }
    return false;
}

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


// A one-click focus acquisition is a different gesture from selecting a
// search result. The source caret may be stale, but only the independently
// verified destination can be clicked. No second press or key dispatch.
enum class FavoriteFocusClickResult { preflight_blocked, cursor_unconfirmed, target_changed,
                                      dispatch_unconfirmed, dispatched };
template<class Proof,class Move,class Pause,class Pointer,class Dispatch>
static FavoriteFocusClickResult favorite_focus_click(Proof proof,Move move,Pause pause,
        Pointer pointer,Dispatch dispatch) {
    if(!proof()) return FavoriteFocusClickResult::preflight_blocked;
    if(!move()) return FavoriteFocusClickResult::cursor_unconfirmed;
    pause();
    if(!pointer()) return FavoriteFocusClickResult::cursor_unconfirmed;
    // Hover may expose an overlay or a different control. Prove the target
    // and current source again once, then verify the actual cursor before
    // the sole native button pair. Never retry an uncertain down/up.
    if(!proof() || !pointer()) return FavoriteFocusClickResult::target_changed;
    if(!dispatch()) return FavoriteFocusClickResult::dispatch_unconfirmed;
    return FavoriteFocusClickResult::dispatched;
}

// Match the Python registered recent-list projection: a clipped bottom
// sliver less than half the row height is not a fully visible candidate.
// This never permits skipping an unread full row, or selecting a sliver;
// the caller separately excludes duplicate slivers and overlap.
template<class Rect>
static bool favorite_recent_tail_sliver(const Rect &r,const Rect &pane) {
    return r.left>=pane.left && r.right<=pane.right && r.left<r.right &&
        r.top>=pane.top && r.top<pane.bottom && r.bottom>pane.bottom &&
        2LL*(static_cast<long long>(pane.bottom)-r.top)<
            static_cast<long long>(r.bottom)-r.top;
}

// The registered recent projection only includes fully visible current
// Chats rows. UIA's raw descendant tree may additionally contain hidden
// virtual rows outside this exact pane or report an actual zero-area row.
// A missing/inverted rectangle or any partially intersecting row (except
// the existing strictly less-than-half bottom sliver) remains ambiguous.
enum class FavoriteRecentRowGeometry { not_visible, whole, tail_sliver, ambiguous };
template<class Rect>
static FavoriteRecentRowGeometry favorite_recent_row_geometry(const Rect &r,const Rect &pane) {
    using G=FavoriteRecentRowGeometry;
    if(r.right<r.left || r.bottom<r.top) return G::ambiguous;
    if(r.right==r.left || r.bottom==r.top ||
       r.right<=pane.left || r.left>=pane.right ||
       r.bottom<=pane.top || r.top>=pane.bottom) return G::not_visible;
    if(r.left>=pane.left && r.top>=pane.top && r.right<=pane.right && r.bottom<=pane.bottom)
        return G::whole;
    if(favorite_recent_tail_sliver(r,pane)) return G::tail_sliver;
    return G::ambiguous;
}
