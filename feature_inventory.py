"""Inventory visible UI controls and reconcile them with reviewed feature names."""
import re
import unicodedata

# Only presentation labels are read. Form values, DOM IDs and link targets stay in the browser.
VISIBLE_CONTROLS = """() => {
  const result = new Map();
  const elements = document.querySelectorAll('a[href],button,summary,select,input:not([type=hidden]),[role=button],[role=link],[role=tab],[role=menuitem]');
  for (const el of elements) {
    if (!el.getClientRects().length || el.closest('[hidden],[inert],[aria-hidden=true]') || getComputedStyle(el).visibility!=='visible') continue;
    const role=el.getAttribute('role') || ({A:'link',BUTTON:'button',SUMMARY:'button',SELECT:'select',INPUT:el.type==='submit'?'button':'input'})[el.tagName];
    const labelled=el.getAttribute('aria-labelledby')?.split(/\\s+/).map(id=>document.getElementById(id)?.textContent||'').join(' ');
    const label=el.getAttribute('aria-label') || labelled || el.labels?.[0]?.textContent || el.getAttribute('placeholder') ||
       (el.tagName==='INPUT'?'':el.innerText) || el.querySelector('img[alt]')?.alt || el.title;
    if(!label || !role) continue;
    const name=label.trim().split('\\n').map(s=>s.trim()).filter(Boolean)[0]?.slice(0,96);
    if(!name) continue;
    const key=role+' '+name;
    if(result.has(key)) continue;
    if(result.size>=180) return {items:Array.from(result.values()),truncated:true};
    result.set(key,{role,name});
  }
  return {items:Array.from(result.values()),truncated:false};
}"""


def normal(label):
    return ' '.join(unicodedata.normalize("NFKC", label).casefold().split())


def clean(label):
    # Public control labels only. Suppress contact details, opaque tokens and long IDs.
    if re.search(r"@|https?://|[A-Za-z0-9_=-]{26,}|\d{6,}", label):
        return ""
    return " ".join(label.split())[:96]


async def observe(page, session, feature_id, phase):
    snapshot = await page.evaluate(VISIBLE_CONTROLS)
    session["truncated"] |= snapshot["truncated"]
    for item in snapshot["items"]:
        label = clean(item["name"])
        if not label:
            continue
        key = (item["role"], normal(label))
        seen = session["controls"].setdefault(key, {"role":item["role"], "name":label, "on":[]})
        where = feature_id + " · " + phase
        if where not in seen["on"]:
            seen["on"].append(where)


def reconcile(profile, results, session):
    entries = {}
    aliases = {}
    for item in profile.get("reference", []):
        key = item["id"]
        entries[key] = {"id":key, "name":item["name"], "state":item["state"], "basis":item["basis"],
                        "source":True, "observed":False, "controls":[]}
        for label in item.get("labels", []):
            aliases.setdefault(normal(label), set()).add(key)
    for f in profile["features"]:
        key = f["id"]
        entries[key] = {"id":key, "name":f["name"], "state":"미실행", "basis":"등록된 조회 동작",
                        "source":key in entries, "observed":False, "controls":[]}
        for label in f.get("labels", []):
            aliases.setdefault(normal(label), set()).add(key)
    for f in results:
        e = entries[f["id"]]
        e["state"] = {"화면 확인":"실행 확인", "미실행":"미실행"}.get(f["state"],"확인 실패")
        e["basis"] = f.get("note") or " · ".join(f.get("actions", [])) or f["state"]
    unmatched = []
    for c in session["controls"].values():
        keys = aliases.get(normal(c["name"]),set())
        if not keys:
            unmatched.append(c)
        for key in keys:
            entries[key]["observed"]=True
            entries[key]["controls"].append(c)
    return {"items":list(entries.values()),"unmatched":unmatched,"source":profile.get("source",""),
            "truncated":session["truncated"],"visible_controls":len(session["controls"])}
