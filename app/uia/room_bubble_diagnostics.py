"""Read-only bubble evidence and image privacy; no I/O, logs, storage or UI actions."""


PROVIDER_PATHS=frozenset({"uia_name_property","uia_current_name","uia_value_property",
                          "uia_value_pattern","legacy_name","legacy_value","uia_text",
                          "msaa_name","msaa_value"})
PROVIDER_STATES=frozenset({"read","empty","unavailable","type_mismatch","rejected","unsafe","conflict"})


def _text_units(value):
    if value is None:
        return 0
    if (not isinstance(value,str) or len(value)>2048 or
            any(ord(c)<32 and c not in "\r\n\t" or 127<=ord(c)<=159 or
                0xd800<=ord(c)<=0xdfff for c in value)):
        raise ValueError("invalid room bubble text")
    units=len(value.encode("utf-16-le"))//2
    if units>2048:
        raise ValueError("invalid room bubble text")
    return units


def validate_room_bubbles(data,rows,meta):
    height=data["bounds"][3]
    if ("room_bubble_boundary" in data)!=("room_bubble_reads" in data):
        raise ValueError("invalid room bubble evidence")
    extended=("room_text_reads" in data or "room_provider_diagnostics" in data)
    if extended and not ({"room_bubble_boundary","room_text_reads","room_provider_diagnostics",
                          "context_binding"}<=data.keys()):
        raise ValueError("invalid room provider diagnostics")
    if "room_bubble_reads" not in data:
        return
    boundary=data["room_bubble_boundary"]
    if type(boundary) is not int or not height*65//100<=boundary<=height:
        raise ValueError("invalid room bubble evidence")
    by_id={r[0]:r for r in rows}
    edit_meta={r[0]:r[1:] for r in meta}

    def scoped(idx,role):
        row=by_id.get(idx)
        if not row or (row[5]!=role if role==50004 else row[5] not in {50020,50034,50035}):
            return False
        _,x,y,w,h,_,visible,*_=row
        if y<(76 if role==50004 else 0) or y+h>boundary or w<8 or h<8:
            return False
        if role==50004:
            off,password,_enabled=edit_meta[idx]
            return off==0 and password==0
        # Native static Text proof also requires explicitly visible,
        # non-password and same-root membership. Reject clipped rows.
        return visible==1

    seen=set()
    total_text=0
    projections={}
    for field,role,proofs in (
        ("room_bubble_reads",50004,{"value_readonly","text_readonly","legacy_readonly"}),
        ("room_text_reads",50020,{"static_text"})):
        reads=data.get(field,[])
        if not isinstance(reads,list) or len(reads)>24:
            raise ValueError("invalid room bubble evidence")
        for item in reads:
            if (not isinstance(item,dict) or set(item)!={"id","proof","name","value","text"} or
                    type(item["id"]) is not int or item["id"] in seen or
                    type(item["proof"]) is not str or item["proof"] not in proofs):
                raise ValueError("invalid room bubble evidence")
            idx=item["id"]
            if not scoped(idx,role):
                raise ValueError("invalid room bubble scope")
            total_text+=sum(_text_units(item[k]) for k in ("name","value","text"))
            if total_text>8192:
                raise ValueError("invalid room bubble text")
            seen.add(idx)
            projections[idx]=item
    if not extended:
        return
    _validate_provider_metadata(data["room_provider_diagnostics"],projections,
                               lambda idx:scoped(idx,50004) or scoped(idx,50020))


def _validate_provider_metadata(diagnostics,projections,scoped):
    if not isinstance(diagnostics,list) or len(diagnostics)>24 or len(projections)>24:
        raise ValueError("invalid room provider diagnostics")
    checked=set()
    for item in diagnostics:
        if (not isinstance(item,dict) or set(item)!={"id","sources"} or
                type(item["id"]) is not int or item["id"] in checked or
                not isinstance(item["sources"],dict) or set(item["sources"])!=PROVIDER_PATHS):
            raise ValueError("invalid room provider diagnostics")
        idx=item["id"]
        if not scoped(idx):
            raise ValueError("invalid room bubble scope")
        for source in item["sources"].values():
            if (not isinstance(source,dict) or set(source)!={"status","hr","type","length"} or
                    type(source["status"]) is not str or source["status"] not in PROVIDER_STATES or
                    any(type(source[key]) is not int for key in ("hr","type","length")) or
                    not -(2**31)<=source["hr"]<2**31 or not -1<=source["type"]<=65535 or
                    not -1<=source["length"]<2**31 or
                    (source["status"]=="read" and (not 1<=source["length"]<=2048 or
                                                       source["hr"]!=0 or source["type"]!=8)) or
                    (source["status"]=="empty" and (source["length"]!=0 or
                                                        source["hr"]!=0 or source["type"]!=8)) or
                    (source["status"]=="unsafe" and source["length"]!=-1)):
                raise ValueError("invalid room provider diagnostics")
        projected=projections.get(idx)
        groups={"name":("uia_name_property","uia_current_name","legacy_name","msaa_name"),
                "value":("uia_value_property","uia_value_pattern","legacy_value","msaa_value"),
                "text":("uia_text",)}
        if projected:
            for field,keys in groups.items():
                value=projected[field]
                if value is None:
                    continue
                sources=[item["sources"][k] for k in keys]
                units=_text_units(value)
                if (any(source["status"]=="conflict" for source in sources) or
                        not any(source["status"]==("read" if units else "empty") and
                                source["length"]==units for source in sources)):
                    raise ValueError("invalid room provider diagnostics")
        checked.add(idx)
    if not projections.keys()<=checked:
        raise ValueError("invalid room provider diagnostics")


def validate_main_provider(data,rows):
    """Developer-only ordinary static text from a verified signed-in main."""
    if not ({"main_text_reads","main_provider_diagnostics"}&data.keys()):
        return
    if not {"main_text_reads","main_provider_diagnostics","context_binding"}<=data.keys():
        raise ValueError("invalid room provider diagnostics")
    if data.get("name_scope")!="signed_in_main":
        if data["main_text_reads"]==[] and data["main_provider_diagnostics"]==[]:
            return
        raise ValueError("invalid room provider diagnostics")
    by_id={r[0]:r for r in rows}
    def scoped(idx):
        r=by_id.get(idx)
        return bool(r and r[5] in {50020,50034,50035} and r[6]==1 and r[3]>=8 and r[4]>=8)
    reads=data["main_text_reads"]
    if not isinstance(reads,list) or len(reads)>24:
        raise ValueError("invalid room provider diagnostics")
    projections={}
    total=0
    for item in reads:
        if (not isinstance(item,dict) or set(item)!={"id","proof","name","value","text"} or
                type(item["id"]) is not int or item["id"] in projections or
                item["proof"]!="static_text" or not scoped(item["id"])):
            raise ValueError("invalid room provider diagnostics")
        total+=sum(_text_units(item[k]) for k in ("name","value","text"))
        if total>8192:
            raise ValueError("invalid room bubble text")
        projections[item["id"]]=item
    _validate_provider_metadata(data["main_provider_diagnostics"],projections,scoped)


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
