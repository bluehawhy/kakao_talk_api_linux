"""Read-only bubble evidence and image privacy; no I/O, logs, storage or UI actions."""


PROVIDER_PATHS=frozenset({"uia_name_property","uia_current_name","uia_value_property",
                          "uia_value_pattern","legacy_name","legacy_value","uia_text",
                          "msaa_name","msaa_value"})
PROVIDER_STATES=frozenset({"read","empty","unavailable","type_mismatch","rejected","unsafe","conflict"})


class ProviderValidationError(ValueError):
    """Fixed diagnostics only; never includes raw provider payload or values."""
    def __init__(self,reason,idx=-1,field="-",*,scope=False):
        super().__init__("invalid room bubble scope" if scope else "invalid room provider diagnostics")
        self.reason=reason
        self.idx=idx if type(idx) is int and 1<=idx<=256 else -1
        self.field=field if field in PROVIDER_PATHS|{"name","value","text","offscreen","password","-"} else "-"

def _provider_scope(data,key,rows,diagnostics):
    expected={"id","role","offscreen","password","offscreen_hr","password_hr",
              "offscreen_getter","password_getter"}
    values=data.get(key)
    if not isinstance(values,list) or len(values)>24:
        raise ProviderValidationError("scope_receipt_missing",scope=True)
    by_id={r[0]:r for r in rows}
    known={}
    for item in values:
        if (not isinstance(item,dict) or set(item)!=expected or
                any(type(v) is not int for v in item.values())):
            raise ProviderValidationError("scope_receipt_schema",scope=True)
        idx=item["id"]
        row=by_id.get(idx)
        if row is None or idx in known or row[5]!=item["role"]:
            raise ProviderValidationError("scope_receipt_role",idx,scope=True)
        for field in ("offscreen","password"):
            getter=item[field+"_getter"];hr=item[field+"_hr"]
            if (item[field]!=0 or not -(2**31)<=hr<2**31 or getter not in {-1,0} or
                    (getter==0)!=(hr==0)):
                raise ProviderValidationError("scope_property_conflict",idx,field,scope=True)
        known[idx]=item
    if not isinstance(diagnostics,list) or any(not isinstance(v,dict) or type(v.get("id")) is not int for v in diagnostics):
        raise ProviderValidationError("metadata_schema")
    if set(known)!={v["id"] for v in diagnostics}:
        raise ProviderValidationError("scope_receipt_ids",scope=True)
    return known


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
    extended=bool({"room_text_reads","room_provider_diagnostics","room_provider_scope"}&data.keys())
    if extended and not ({"room_bubble_boundary","room_text_reads","room_provider_diagnostics",
                          "room_provider_scope","context_binding"}<=data.keys()):
        raise ProviderValidationError("room_extended_schema")
    if "room_bubble_reads" not in data:
        return
    boundary=data["room_bubble_boundary"]
    if type(boundary) is not int or not height*65//100<=boundary<=height:
        raise ValueError("invalid room bubble evidence")
    by_id={r[0]:r for r in rows}
    edit_meta={r[0]:r[1:] for r in meta}
    receipts=(_provider_scope(data,"room_provider_scope",rows,data["room_provider_diagnostics"])
              if extended else {})

    def scoped(idx,role):
        row=by_id.get(idx)
        if not row or (row[5]!=role if role==50004 else row[5] not in {50020,50034,50035}):
            return False
        _,x,y,w,h,_,visible,*_=row
        if y<(76 if role==50004 else 0) or y+h>boundary or w<8 or h<8:
            return False
        if extended:
            if idx not in receipts:
                return False
            # Legacy GetCurrentIsOffscreen may fail even when explicit
            # property proved false. Scope receipt carries the native proof.
            # Explicit Edit metadata still may veto contradictory readings.
            if role==50004:
                off,password,_enabled=edit_meta[idx]
                return off!=1 and password!=1
            return True
        if role==50004:
            off,password,_enabled=edit_meta[idx]
            return off==0 and password==0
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
                if extended:
                    raise ProviderValidationError("room_geometry_or_scope",idx,scope=True)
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
        raise ProviderValidationError("metadata_count")
    checked=set()
    for item in diagnostics:
        if (not isinstance(item,dict) or set(item)!={"id","sources"} or
                type(item["id"]) is not int or item["id"] in checked or
                not isinstance(item["sources"],dict) or set(item["sources"])!=PROVIDER_PATHS):
            raise ProviderValidationError("metadata_schema")
        idx=item["id"]
        if not scoped(idx):
            raise ProviderValidationError("metadata_geometry_or_scope",idx,scope=True)
        for path,source in item["sources"].items():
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
                raise ProviderValidationError("source_schema_or_status",idx,path)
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
                    raise ProviderValidationError("projection_source_mismatch",idx,field)
        checked.add(idx)
    if projections.keys()!=checked:
        raise ProviderValidationError("projection_ids")


def validate_main_provider(data,rows):
    """Developer-only ordinary static text from a verified signed-in main."""
    if not ({"main_text_reads","main_provider_diagnostics","main_provider_scope"}&data.keys()):
        return
    if not {"main_text_reads","main_provider_diagnostics","main_provider_scope","context_binding"}<=data.keys():
        raise ProviderValidationError("main_extended_schema")
    if data.get("name_scope")!="signed_in_main":
        if data["main_text_reads"]==[] and data["main_provider_diagnostics"]==[] and data["main_provider_scope"]==[]:
            return
        raise ValueError("invalid room provider diagnostics")
    by_id={r[0]:r for r in rows}
    receipts=_provider_scope(data,"main_provider_scope",rows,data["main_provider_diagnostics"])
    def scoped(idx):
        r=by_id.get(idx)
        return bool(r and idx in receipts and r[5] in {50020,50034,50035} and r[3]>=8 and r[4]>=8)
    reads=data["main_text_reads"]
    if not isinstance(reads,list) or len(reads)>24:
        raise ValueError("invalid room provider diagnostics")
    projections={}
    total=0
    for item in reads:
        if (not isinstance(item,dict) or set(item)!={"id","proof","name","value","text"} or
                type(item["id"]) is not int or item["id"] in projections or
                item["proof"]!="static_text"):
            raise ProviderValidationError("main_read_schema")
        if not scoped(item["id"]):
            raise ProviderValidationError("main_geometry_or_scope",item["id"],scope=True)
        total+=sum(_text_units(item[k]) for k in ("name","value","text"))
        if total>8192:
            raise ValueError("invalid room bubble text")
        projections[item["id"]]=item
    _validate_provider_metadata(data["main_provider_diagnostics"],projections,scoped)


def containing_text_ids(data):
    """Link empty Edits to one enclosing Text by native bounds, without copying text."""
    scope = set(data.get("raw_name_scope", ()))
    if not scope:
        return {}
    names = {n["id"] for n in data["names"] if n["status"] == "read" and n["name"].strip()}
    populated = {item["id"] for item in data.get("room_bubble_reads", ())
                 if any((item[k] or "").strip() for k in ("name", "value", "text"))}
    conflicts = {d["id"] for d in data.get("room_provider_diagnostics", ())
                 if any(v["status"] == "conflict" for v in d["sources"].values())}
    edits = {idx for idx, off, password, _ in data["room_edit_meta"] if off != 1 and password == 0}
    edits.difference_update(r[0] for r in data.get("room_password_meta", ()) if 1 in r[1:])
    readable = (scope & names) - conflicts
    parents = [r for r in data["rows"] if r[5] == 50020 and r[0] in readable]
    links = {}
    for idx, x, y, w, h, role, *_ in data["rows"]:
        if role != 50004 or idx not in edits or idx in populated or idx in names or idx in conflicts:
            continue
        matches = [pid for pid, px, py, pw, ph, *_ in parents
                   if px <= x and py <= y and x + w <= px + pw and y + h <= py + ph
                   and (pw > w or ph > h)]
        if len(matches) == 1:
            links[idx] = matches[0]
    return links


def clipped_edit_masks(data,origin,crop,approved,*,ordinary_preview=False):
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
    if ordinary_preview:
        return masks
    # A missing writable UIA node must not uncover a draft in the screenshot.
    # Legacy/geometry-only providers have no boundary: use the conservative
    # native cutoff rather than assuming an unlisted composer is absent.
    boundary=data.get("room_bubble_boundary",data["bounds"][3]*65//100)
    cut=max(0,y+boundary-top)
    if cut<height:
        masks.append([0,cut,width,height-cut])
    return masks
