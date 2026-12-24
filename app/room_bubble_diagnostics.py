"""Read-only bubble evidence and image privacy; no I/O, logs, storage or UI actions."""


def validate_room_bubbles(data,rows,meta):
    height=data["bounds"][3]
    if ("room_bubble_boundary" in data)!=("room_bubble_reads" in data):
        raise ValueError("invalid room bubble evidence")
    if "room_bubble_reads" in data:
        boundary=data["room_bubble_boundary"]
        bubble_reads=data["room_bubble_reads"]
        if (type(boundary) is not int or not height*65//100<=boundary<=height or
                not isinstance(bubble_reads,list) or len(bubble_reads)>24):
            raise ValueError("invalid room bubble evidence")
        edits={r[0]:r for r in rows if r[5]==50004}
        by_id={r[0]:r[1:] for r in meta}
        seen_bubbles=set()
        total_text=0
        for item in bubble_reads:
            if (not isinstance(item,dict) or set(item)!={"id","proof","name","value","text"} or
                type(item["id"]) is not int or item["id"] not in edits or
                item["id"] in seen_bubbles or type(item["proof"]) is not str or item["proof"] not in
                {"value_readonly","text_readonly","legacy_readonly"}):
                raise ValueError("invalid room bubble evidence")
            idx=item["id"]
            _,x,y,w,h,*_=edits[idx]
            off,password,_enabled=by_id[idx]
            if off!=0 or password!=0 or y<76 or y+h>boundary or w<8 or h<8:
                raise ValueError("invalid room bubble scope")
            for field in ("name","value","text"):
                value=item[field]
                if value is None:
                    continue
                if (not isinstance(value,str) or len(value)>2048 or
                    any(ord(c)<32 and c not in "\r\n\t" or 127<=ord(c)<=159 or
                        0xd800<=ord(c)<=0xdfff for c in value)):
                    raise ValueError("invalid room bubble text")
                units=len(value.encode("utf-16-le"))//2
                if units>2048:
                    raise ValueError("invalid room bubble text")
                total_text+=units
            if total_text>8192:
                raise ValueError("invalid room bubble text")
            seen_bubbles.add(idx)


def clipped_edit_masks(data,origin,crop,approved):
    x,y=origin
    left,top,width,height=crop
    right,bottom=left+width,top+height
    masks=[]
    for row in data["rows"]:
        if row[5]!=50004 or row[0] in approved:
            continue
        ax,ay=x+row[1],y+row[2]
        l,t=max(ax,left),max(ay,top)
        r,b=min(ax+row[3],right),min(ay+row[4],bottom)
        if l<r and t<b:
            masks.append([l-left,t-top,r-l,b-t])
    # A missing writable UIA node must not uncover a draft in the screenshot.
    # Legacy/geometry-only providers have no boundary: use the conservative
    # native cutoff rather than assuming an unlisted composer is absent.
    boundary=data.get("room_bubble_boundary",data["bounds"][3]*65//100)
    cut=max(0,y+boundary-top)
    if cut<height:
        masks.append([0,cut,width,height-cut])
    return masks
