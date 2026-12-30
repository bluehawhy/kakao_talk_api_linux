#include "../../native/favorite-mouse-gesture.inc"
#include <cassert>
#include <cstdint>

struct Fixture {
    unsigned limit=500;
    std::uint64_t now=0, post_cost=0, last_post_cost=0;
    unsigned clicks=0, post_reads=0, pointer_reads=0;
    unsigned block_post_on=0, fail_click_on=0, open_post_on=0, pending_until=0, pending_on=0;
    bool first_opens=false, change_time=false, pointer_ok=true;
    bool edit_focus=true; // first click normally transfers focus to the list
    FavoriteMouseResult run() {
        return favorite_mouse_gesture(
            [&]{return limit;},[&]{return now;},
            [&](unsigned t){now+=t;},
            [&]{++pointer_reads;return pointer_ok;},
            [&]{return (first_opens && clicks) || (open_post_on && post_reads>=open_post_on);},
            [&]{
                ++post_reads;now+=post_reads==2?last_post_cost:post_cost;
                if(change_time) ++limit;
                if(post_reads==block_post_on) return FavoriteMousePost::blocked;
                if(post_reads==pending_on || post_reads<=pending_until) return FavoriteMousePost::release_pending;
                // No search/Edit focus requirement in one mouse gesture.
                return FavoriteMousePost::ready;
            },
            [&]{++clicks;edit_focus=false;return clicks!=fail_click_on;});
    }
};

struct FocusFixture {
    int proofs=0,moves=0,pauses=0,positions=0,clicks=0;
    int fail_proof=0,fail_position=0;
    bool move_ok=true,click_ok=true;
    FavoriteFocusClickResult run() {
        return favorite_focus_click([&]{return ++proofs!=fail_proof;},
            [&]{++moves;return move_ok;},[&]{++pauses;},
            [&]{return ++positions!=fail_position;},
            [&]{++clicks;return click_ok;});
    }
};

int main() {
    struct Rect { long left,top,right,bottom; };
    const Rect pane{70,100,390,600};
    assert(favorite_recent_tail_sliver(Rect{70,582,390,642},pane));
    assert(!favorite_recent_tail_sliver(Rect{70,570,390,630},pane)); // exactly half
    assert(!favorite_recent_tail_sliver(Rect{70,560,390,620},pane)); // mostly visible
    assert(!favorite_recent_tail_sliver(Rect{70,540,390,600},pane)); // full
    assert(!favorite_recent_tail_sliver(Rect{69,582,390,642},pane)); // out of pane
    assert(!favorite_recent_tail_sliver(Rect{70,600,390,660},pane)); // outside pane
    using G=FavoriteRecentRowGeometry;
    assert(favorite_recent_row_geometry(Rect{70,110,390,170},pane)==G::whole);
    assert(favorite_recent_row_geometry(Rect{70,582,390,642},pane)==G::tail_sliver);
    assert(favorite_recent_row_geometry(Rect{70,570,390,630},pane)==G::ambiguous); // half
    assert(favorite_recent_row_geometry(Rect{70,560,390,620},pane)==G::ambiguous);
    assert(favorite_recent_row_geometry(Rect{69,582,390,642},pane)==G::ambiguous);
    assert(favorite_recent_row_geometry(Rect{70,80,390,120},pane)==G::ambiguous); // partially visible top
    assert(favorite_recent_row_geometry(Rect{70,600,390,660},pane)==G::not_visible);
    assert(favorite_recent_row_geometry(Rect{70,0,390,100},pane)==G::not_visible);
    assert(favorite_recent_row_geometry(Rect{0,120,70,180},pane)==G::not_visible);
    assert(favorite_recent_row_geometry(Rect{70,110,70,170},pane)==G::not_visible); // actual zero area
    assert(favorite_recent_row_geometry(Rect{70,170,390,170},pane)==G::not_visible);
    assert(favorite_recent_row_geometry(Rect{390,110,70,170},pane)==G::ambiguous); // invalid, not omitted
    using O=FavoritePointerObservation;
    { unsigned reads=0,paused=0; assert(favorite_pointer_settle([&]{return ++reads==3?O::ready:O::position_pending;},[&](unsigned t){paused+=t;}) && reads==3 && paused==100); }
    { unsigned reads=0,paused=0; assert(!favorite_pointer_settle([&]{++reads;return O::position_pending;},[&](unsigned t){paused+=t;}) && reads==5 && paused==200); }
    { unsigned reads=0,paused=0; assert(!favorite_pointer_settle([&]{return ++reads==2?O::blocked:O::position_pending;},[&](unsigned t){paused+=t;}) && reads==2 && paused==50); }
    using R=FavoriteMouseResult;
    { Fixture f; assert(f.run()==R::double_dispatched && f.clicks==2 && f.post_reads==2 && !f.edit_focus && f.now==80); }
    { Fixture f; f.first_opens=true; assert(f.run()==R::first_dispatched && f.clicks==1 && !f.post_reads); }
    { Fixture f; f.open_post_on=1;f.block_post_on=1; assert(f.run()==R::first_dispatched && f.clicks==1); }
    { Fixture f; f.open_post_on=2; assert(f.run()==R::first_dispatched && f.clicks==1); }
    { Fixture f; f.pointer_ok=false; assert(f.run()==R::cursor_changed && !f.clicks && !f.post_reads); }
    { Fixture f; f.block_post_on=1; assert(f.run()==R::after_first_changed && f.clicks==1 && f.post_reads==1); }
    { Fixture f; f.block_post_on=2; assert(f.run()==R::after_first_changed && f.clicks==1 && f.post_reads==2); }
    { Fixture f; f.pending_until=1; assert(f.run()==R::double_dispatched && f.clicks==2 && f.now==90); }
    { Fixture f; f.pending_until=3; assert(f.run()==R::double_dispatched && f.clicks==2 && f.now==110); }
    { Fixture f; f.pending_until=100; assert(f.run()==R::release_unconfirmed && f.clicks==1 && f.now==140); }
    { Fixture f; f.pending_on=2; assert(f.run()==R::release_unconfirmed && f.clicks==1); }
    { Fixture f; f.limit=40; assert(f.run()==R::interval_unverified && !f.clicks); }
    { Fixture f; f.last_post_cost=419; assert(f.run()==R::double_dispatched && f.clicks==2 && f.now==499); }
    { Fixture f; f.last_post_cost=420; assert(f.run()==R::interval_elapsed && f.clicks==1 && f.now==500); }
    { Fixture f; f.post_cost=800; assert(f.run()==R::interval_elapsed && f.clicks==1); }
    { Fixture f; f.change_time=true; assert(f.run()==R::interval_elapsed && f.clicks==1); }
    { Fixture f; f.fail_click_on=1; assert(f.run()==R::first_uncertain && f.clicks==1 && !f.post_reads); }
    { Fixture f; f.fail_click_on=2; assert(f.run()==R::double_uncertain && f.clicks==2); }
    using F=FavoriteFocusClickResult;
    { FocusFixture f; assert(f.run()==F::dispatched && f.clicks==1 && f.proofs==2 && f.positions==2 && f.moves==1); }
    { FocusFixture f; f.fail_proof=1; assert(f.run()==F::preflight_blocked && !f.moves && !f.clicks); }
    { FocusFixture f; f.move_ok=false; assert(f.run()==F::cursor_unconfirmed && f.moves==1 && !f.clicks); }
    { FocusFixture f; f.fail_position=1; assert(f.run()==F::cursor_unconfirmed && !f.clicks && f.proofs==1); }
    { FocusFixture f; f.fail_proof=2; assert(f.run()==F::target_changed && f.moves==1 && !f.clicks); }
    { FocusFixture f; f.fail_position=2; assert(f.run()==F::target_changed && !f.clicks); }
    { FocusFixture f; f.click_ok=false; assert(f.run()==F::dispatch_unconfirmed && f.clicks==1 && f.moves==1); }
}
