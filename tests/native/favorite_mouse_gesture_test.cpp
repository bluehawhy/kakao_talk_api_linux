#include "../../native/favorite-mouse-gesture.inc"
#include <cassert>
#include <cstdint>

struct Fixture {
    unsigned limit=500;
    std::uint64_t now=0, row_cost=10;
    unsigned clicks=0, row_reads=0, pointer_reads=0;
    unsigned fail_pointer_on=0, fail_click_on=0, last_pointer_cost=0;
    bool first_opens=false, row_opens=false, row_same=true, change_time=false;
    FavoriteMouseResult run() {
        return favorite_mouse_gesture(
            [&]{return limit;},[&]{return now;},
            [&](unsigned t){now+=t;},
            [&]{++pointer_reads;if(pointer_reads==4) now+=last_pointer_cost;return pointer_reads!=fail_pointer_on;},
            [&]{return (first_opens && clicks) || (row_opens && row_reads);},
            [&]{++row_reads;now+=row_cost;if(change_time) ++limit;return row_same;},
            [&]{return ++clicks!=fail_click_on;});
    }
};

int main() {
    using R=FavoriteMouseResult;
    { Fixture f; assert(f.run()==R::double_dispatched && f.clicks==2 && f.row_reads==1); }
    { Fixture f; f.first_opens=true; assert(f.run()==R::first_dispatched && f.clicks==1 && !f.row_reads); }
    { Fixture f; f.row_opens=true; f.row_same=false; assert(f.run()==R::first_dispatched && f.clicks==1); }
    { Fixture f; f.fail_pointer_on=1; assert(f.run()==R::cursor_changed && !f.clicks); }
    { Fixture f; f.fail_pointer_on=2; assert(f.run()==R::after_first_changed && f.clicks==1 && !f.row_reads); }
    { Fixture f; f.fail_pointer_on=3; assert(f.run()==R::after_first_changed && f.clicks==1); }
    { Fixture f; f.fail_pointer_on=4; assert(f.run()==R::after_first_changed && f.clicks==1); }
    { Fixture f; f.row_same=false; assert(f.run()==R::row_changed && f.clicks==1); }
    { Fixture f; f.limit=40; assert(f.run()==R::interval_unverified && !f.clicks); }
    { Fixture f; f.row_cost=419; assert(f.run()==R::double_dispatched && f.clicks==2 && f.now==499); }
    { Fixture f; f.row_cost=420; assert(f.run()==R::interval_elapsed && f.clicks==1 && f.now==500); }
    { Fixture f; f.row_cost=419; f.last_pointer_cost=1; assert(f.run()==R::interval_elapsed && f.clicks==1); }
    { Fixture f; f.row_cost=800; assert(f.run()==R::interval_elapsed && f.clicks==1); }
    { Fixture f; f.change_time=true; assert(f.run()==R::interval_elapsed && f.clicks==1); }
    { Fixture f; f.fail_click_on=1; assert(f.run()==R::first_uncertain && f.clicks==1 && !f.row_reads); }
    { Fixture f; f.fail_click_on=2; assert(f.run()==R::double_uncertain && f.clicks==2); }
}
