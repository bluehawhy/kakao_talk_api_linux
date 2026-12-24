"""Private, read-only result-row evidence for an explicit LIVE-03 key check."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import time

from PIL import Image, ImageOps

from app.handler.hybrid_room import (_image, _isolated_title_line, _result_hit, _title_left_after_avatar,
                             candidate_result_rows, title_rect)
from app.history.wine_list_previews import _ocr

_CHANNELS=("raw_uia","control_view","msaa","win32")
_STATES=("unsupported","no_title_node","empty","ambiguous","title_present","unreadable")
_MAX_RESULT_ROWS=12


def _owned_rows(data):
    candidates=sorted(candidate_result_rows(data),key=lambda row:(row[2],row[1]))
    owned=[row for row in candidates if row[7] and row[8] in {4,5} and _result_hit(row)]
    return candidates,owned


def _native_titles(data):
    return {ev[0]:ev for ev in data.get("_result_title_evidence",())}


def _tight_title(image,row):
    crop,reason=_isolated_title_line(image,row)
    if crop is not None:
        return crop,None
    # Some painted Kakao rows have one wide virtual item and no title
    # child. Inspect only a conservative first-line band after the avatar,
    # well before time/counts. Do not OCR a band touching any crop edge.
    x,y,w,h=row[1:5]
    legacy,top,far_right,_=title_rect(row)
    separated=_title_left_after_avatar(image,row,legacy,top,y+int(h*.58))
    # Preserve any independently observed avatar/title separator. The
    # original wider strip may still be rejected because of time text.
    left=separated if separated is not None else x+max(46,int(h*.82))
    right=min(far_right,left+320)
    bottom=y+min(30,int(h*.46))
    if not 0<=left<right<=image.width or not 0<=top<bottom<=image.height:
        return None,reason
    part=ImageOps.grayscale(image.crop((left,top,right,bottom)))
    if sum(part.histogram()[205:])<part.width*part.height*.65:
        return None,"title_background"
    ink=part.point(lambda value:255 if value<175 else 0).getbbox()
    if ink is None:
        return None,"title_blank"
    a,b,c,d=ink
    if (not 3<=a<=max(44,int(h*.77)) or c>part.width-4 or b<2 or d>part.height-2 or
            not 6<=d-b<=max(9,int(h*.31)) or b+4>h*.33):
        return None,reason
    return part.crop((a-2,b-1,c+2,d+1)),None


@dataclass(frozen=True)
class ResultFrame:
    count: int
    owned: int
    status: str
    rows: tuple = ()

    def public(self):
        return {"candidates":self.count,"owned":self.owned,"state":self.status}


def result_frame(data):
    candidates,owned=_owned_rows(data)
    count,ownership=len(candidates),len(owned)
    if not count:
        return ResultFrame(0,0,"no_accessible_rows")
    if count!=ownership or count>_MAX_RESULT_ROWS:
        return ResultFrame(count,ownership,"rows_unverified")
    # Overlapping proxies can duplicate one accessible row. A title mask
    # cannot make such a tree unambiguous.
    if any(a[2]+a[4]>b[2] for a,b in zip(owned,owned[1:])):
        return ResultFrame(count,ownership,"rows_overlapping")
    image=_image(data)
    native=_native_titles(data)
    rows=[]
    fingerprints=set()
    for row in owned:
        proof=native.get(row[0])
        if proof and proof[5]==-1:
            return ResultFrame(count,ownership,"native_title_conflict")
        if proof and proof[5]==0 and 4 in proof[1:5]:
            return ResultFrame(count,ownership,"native_title_witness_unavailable")
        if proof and proof[5]>0:
            stamp=bytes.fromhex(proof[8])
            if stamp in fingerprints:
                return ResultFrame(count,ownership,"titles_indistinguishable")
            fingerprints.add(stamp)
            rows.append((tuple(row[1:6]),stamp,bool(proof[6])))
            continue
        strip,_=_tight_title(image,row)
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
        # Tag the raster witness separately from native keyed title text.
        stamp=b"r"+hashlib.sha256(bytes((glyphs.width//256,glyphs.width%256,glyphs.height))+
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


def _crop_texts(crops,deadline):
    """OCR only validated title crops, grouped in a temporary image."""
    if not crops or time.monotonic()+1>=deadline:
        return {}
    slots=48
    sheet=Image.new("L",(max(c.width for c in crops.values())+28,len(crops)*slots),"white")
    order=list(crops)
    for index,image in enumerate(crops.values()):
        sheet.paste(image,(12,index*slots+8))
    bounds=(0,0,sheet.width,sheet.height)
    def read(psm):
        budget=min(3.0,deadline-time.monotonic()-.2)
        if budget<.6:
            return {}
        words=_ocr(sheet,bounds,psm=psm,language="kor+eng",seconds=budget)
        grouped={}
        invalid=set()
        for line in words:
            if not line:
                continue
            index=line[0].y//slots
            if not 0<=index<len(order):
                continue
            if (index in grouped or any(word.y//slots!=index or (word.y+word.height-1)//slots!=index
                                        or word.confidence<65 for word in line)):
                invalid.add(index)
                continue
            text=" ".join(word.text for word in sorted(line,key=lambda word:word.x))
            if not (0<len(text)<=120 and text.isprintable()) or "…" in text or "..." in text:
                invalid.add(index)
            else:
                grouped[index]=text
        return {order[index]:text for index,text in grouped.items() if index not in invalid}
    first,second=read(6),read(11)
    return {idx:text for idx,text in first.items() if second.get(idx)==text}


def _scan_frame(data,query,key,deadline):
    candidates,owned=_owned_rows(data)
    if (len(candidates)>_MAX_RESULT_ROWS or len(candidates)!=len(owned) or
            any(a[2]+a[4]>b[2] for a,b in zip(owned,owned[1:]))):
        return len(candidates),len(owned),[]
    img=_image(data)
    native=_native_titles(data)
    crops={}
    observations=[]
    for row in owned:
        idx=row[0]
        witness=native.get(idx)
        sources={channel:_STATES[witness[i+1]] for i,channel in enumerate(_CHANNELS)} if witness else {
            channel:"unavailable" for channel in _CHANNELS}
        record={"sources":sources,"state":"title_unavailable","visual":"not_used","exact":False}
        stamp=None
        if witness and witness[5]==-1:
            record["state"]="native_title_conflict"
        elif witness and witness[5]==0 and 4 in witness[1:5]:
            record["state"]="native_title_witness_unavailable"
        elif witness and witness[5]>0:
            record.update(state="native_title",exact=bool(witness[6]))
            stamp=bytes.fromhex(witness[8])
        else:
            strip,reason=_tight_title(img,row)
            record["visual"]=reason or "ocr_unmatched_or_unavailable"
            if strip is not None:
                crops[idx]=strip
        observations.append((idx,tuple(row[1:6]),record,stamp))
    read=_crop_texts(crops,deadline)
    verified=[]
    for idx,rect,record,stamp in observations:
        if idx in read:
            text=read[idx]
            stamp=hmac.digest(key,text.encode("utf-16le"),"sha256")
            record.update(state="localized_title_ocr",visual="two_reads_agree",exact=text==query)
        verified.append((rect,record,stamp))
    return len(candidates),len(owned),verified


def scan_titles(first,second,query,key,*,deadline):
    """Two observations of current visible titles; no query and no title are exported."""
    before=_scan_frame(first,query,key,deadline)
    after=_scan_frame(second,query,key,deadline)
    rows=[]
    same_layout=before[:2]==after[:2] and len(before[2])==len(after[2])
    for n,(rect,record,stamp) in enumerate(after[2],1):
        prior=before[2][n-1] if same_layout else None
        stable=(prior is not None and prior[0]==rect and prior[2] is not None and prior[2]==stamp and
                prior[1]["state"]==record["state"] and prior[1]["exact"]==record["exact"])
        rows.append({"row":n,**record,"verified":stable,"exact":bool(stable and record["exact"])})
    verified=sum(r["verified"] for r in rows)
    exact=[r["row"] for r in rows if r["exact"]]
    complete=verified>0 and verified==after[0]
    return {"visible_rows":after[0],"owned_rows":after[1],"verified_titles":verified,"exact_rows":exact,
            "visible_titles_complete":complete,
            "native_search_scope":[first.get("_result_title_scope"),second.get("_result_title_scope")],
            "native_search_scope_reasons":[frame.get("_result_title_scope_reason") for frame in (first,second)],
            "native_search_chat_proof":[frame.get("_result_title_chat_view_proof") for frame in (first,second)],
            "title_match":("duplicate" if len(exact)>1 else "one_exact" if len(exact)==1 and complete else
                           "one_exact_other_titles_unverified" if exact else
                           "no_exact" if complete else "unverified"),
            "rows":rows}
