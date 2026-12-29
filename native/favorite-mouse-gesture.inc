// One native double-click gesture. Kept independent of Win32 so a
// deterministic fixture can verify timing/stop semantics without Kakao,
// a GUI, or synthetic messages to any real chat.
enum class FavoriteMouseResult {
    cursor_changed, first_uncertain, first_dispatched, after_first_changed,
    row_changed, interval_unverified, interval_elapsed, double_uncertain,
    double_dispatched
};

template<class Period,class Clock,class Pause,class Pointer,class MainLeft,class Row,class Dispatch>
static FavoriteMouseResult favorite_mouse_gesture(Period period,Clock clock,Pause pause,
        Pointer pointer,MainLeft main_left,Row row,Dispatch dispatch) {
    const auto limit=period();
    if(limit<50) return FavoriteMouseResult::interval_unverified;
    if(!pointer()) return FavoriteMouseResult::cursor_changed;
    const auto first=clock();
    if(!dispatch()) return FavoriteMouseResult::first_uncertain;
    // Wait briefly for real queue processing, not long enough to turn the
    // second press into an unrelated single click by design.
    pause(limit/5<80?limit/5:80);
    if(main_left()) return FavoriteMouseResult::first_dispatched;
    if(!pointer()) return FavoriteMouseResult::after_first_changed;
    if(!row()) {
        if(main_left()) return FavoriteMouseResult::first_dispatched;
        return FavoriteMouseResult::row_changed;
    }
    if(main_left()) return FavoriteMouseResult::first_dispatched;
    if(!pointer()) return FavoriteMouseResult::after_first_changed;
    if(period()!=limit || clock()-first>=limit) return FavoriteMouseResult::interval_elapsed;
    // The receiver must still be identical right before the second press.
    if(!pointer()) return FavoriteMouseResult::after_first_changed;
    if(period()!=limit || clock()-first>=limit) return FavoriteMouseResult::interval_elapsed;
    if(!dispatch()) return FavoriteMouseResult::double_uncertain;
    return FavoriteMouseResult::double_dispatched;
}
