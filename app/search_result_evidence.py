"""Private, read-only result-row evidence for an explicit LIVE-03 key check."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib

from app.hybrid_room import _image, _isolated_title_line, _result_hit, candidate_result_rows


@dataclass(frozen=True)
class ResultFrame:
    count: int
    owned: int
    status: str
    rows: tuple = ()

    def public(self):
        return {"candidates":self.count,"owned":self.owned,"state":self.status}


def result_frame(data):
    candidates=sorted(candidate_result_rows(data),key=lambda row:(row[2],row[1]))
    owned=[row for row in candidates if row[7] and row[8] in {4,5} and _result_hit(row)]
    count,ownership=len(candidates),len(owned)
    if not count:
        return ResultFrame(0,0,"no_accessible_rows")
    if count!=ownership or count>12:
        return ResultFrame(count,ownership,"rows_unverified")
    # Overlapping proxies can duplicate one accessible row. A title mask
    # cannot make such a tree unambiguous.
    if any(a[2]+a[4]>b[2] for a,b in zip(owned,owned[1:])):
        return ResultFrame(count,ownership,"rows_overlapping")
    image=_image(data)
    rows=[]
    fingerprints=set()
    for row in owned:
        strip,_=_isolated_title_line(image,row)
        if strip is None:
            return ResultFrame(count,ownership,"title_unavailable")
        mask=strip.point(lambda value:255 if value<185 else 0)
        ink=mask.getbbox()
        if ink is None:
            return ResultFrame(count,ownership,"title_unavailable")
        glyphs=mask.crop(ink)
        if not 3<=glyphs.width<=min(360,row[3]//2) or not 6<=glyphs.height<=30 or glyphs.histogram()[255]<12:
            # Long/overspanning bands can include a status badge or an
            # adjacent unrecognized control. They are not exact title proof.
            return ResultFrame(count,ownership,"title_unavailable")
        # The bitmap only compares a bounded title line in this request. It
        # isn't OCR'd, persisted, exported, nor used to identify/open a room.
        stamp=hashlib.sha256(bytes((glyphs.width//256,glyphs.width%256,glyphs.height))+
                             glyphs.tobytes()).digest()
        if stamp in fingerprints:
            return ResultFrame(count,ownership,"titles_indistinguishable")
        fingerprints.add(stamp)
        rows.append((tuple(row[1:6]),stamp,bool(row[10]&65536)))
    return ResultFrame(count,ownership,"owned_distinct_rows",tuple(rows))


def compare(before_pair,after_pair,*,explicit_empty):
    before,latest=(result_frame(frame) for frame in before_pair)
    early,after=(result_frame(frame) for frame in after_pair)
    result={"before":before.public(),"before_key":latest.public(),
            "after_key":early.public(),"after":after.public(),
            "baseline_stable":before==latest,"result_stable":early==after,
            "basis":"unverified"}
    if before!=latest or early!=after:
        result["basis"]="observations_unstable"
        return result
    if latest.status!="owned_distinct_rows":
        # Missing or opaque controls do not by themselves prove a prior empty
        # list, even if a later independently verified row appears.
        result["basis"]="baseline_rows_unverified"
        return result
    if after.status=="no_accessible_rows":
        if all(explicit_empty(frame) for frame in after_pair):
            result["basis"]="owned_rows_to_explicit_empty"
        else:
            result["basis"]="empty_label_unverified"
        return result
    if after.status!="owned_distinct_rows":
        result["basis"]="new_rows_unverified"
        return result
    old={stamp for _,stamp,_ in latest.rows}
    new={stamp for _,stamp,_ in after.rows}
    exact=[stamp for _,stamp,matches in after.rows if matches]
    if len(exact)==1 and exact[0] not in old:
        # An owned, exact full-name UIA match is independently corroborated
        # by the new stable title line. This still never grants a room ticket.
        result["basis"]="new_exact_owned_result"
    elif new<old:
        # Lower count alone is insufficient: all remaining title glyphs
        # must already be individually present, and at least one must leave.
        result["basis"]="owned_results_filtered_subset"
    else:
        # A reorder, cosmetic changes, and arbitrary replacement by
        # unrelated rows are not evidence that filtering ran.
        result["basis"]="no_verified_filter_change"
    return result


VERIFIED=frozenset({"owned_rows_to_explicit_empty","new_exact_owned_result","owned_results_filtered_subset"})
