"""Source-corroborated product groups for an archived report without DOM card metadata."""
from collections import Counter


# The archived run selected the 2.22.0 image or built the catalog's pinned fallback.
# Both source versions have the same app/page.tsx, ProductGrid.tsx and prisma/seed.ts.
# In both ProductCard.tsx versions, each card wraps the name heading and image in
# a /products/{id} link. The archive retains the name, not an item's href or parent.
REPO = "https://github.com/kOaDT/oss-oopssec-store/blob/"
FALLBACK = REPO + "ed7ae9b8b17dc17fd8617e9c79bd7222ca842374/"
RELEASE = REPO + "735fa4c0ce3140aec271841aa69d32443f279fbb/"
OOPS_HOME = {
    "name": "OopsSec Store",
    "origin": "http://localhost:3000",
    "inventory_source": FALLBACK + "app",
    "home_sha256": "51d07ce7ac156a53cfd08013df9c83336088d7dd1c0886a668066c8e28a1b317",
    "sections": ("Featured Products", "New Arrivals"),
    "names": frozenset((
        "Artisan Sourdough Bread", "Fresh Avocado", "Strawberry Smoothie", "Gourmet Coffee Beans",
        "Organic Honey", "Fresh Pasta", "Craft Beer Selection", "Fresh Cherry Tomatoes",
        "Artisan Cheese Board", "Organic Blueberries", "Extra Virgin Olive Oil", "Fresh Spinach",
        "Fresh Basil", "Premium Balsamic Vinegar", "Premium Tea Collection", "Fresh Broccoli",
        "Fresh Carrots",
    )),
    "source_url": RELEASE + "app/components/ProductCard.tsx",
}


def historical_product_cards(walk, groups, evidence=OOPS_HOME):
    """Replace eligible singleton candidates while leaving the original controls untouched."""
    inventory = walk.get("inventory") or {}
    if (walk.get("name") != evidence["name"] or walk.get("origin") != evidence["origin"]
            or inventory.get("source") != evidence["inventory_source"]):
        return groups
    home_rows = (row for feature in walk.get("features", []) if feature.get("id") == "home"
                 for row in feature.get("rows", []))
    if not any(row.get("method") == "GET" and row.get("path") == "/" and row.get("status") == 200
               and row.get("state") == "response" and row.get("sha256") == evidence["home_sha256"]
               for row in home_rows):
        return groups
    controls = inventory.get("unmatched", [])
    if any("context" in c or "scene" in c or "card_group" in c for c in controls):
        return groups

    home = {"home · 화면 열기", "home · 결과 화면"}
    home_controls = {index: c for index, c in enumerate(controls)
                     if c.get("audience") == "public" and set(c.get("on", [])) == home}
    headings = Counter(c["name"] for c in home_controls.values() if c.get("role") == "heading")
    links = Counter(c["name"] for c in home_controls.values() if c.get("role") == "link")
    if any(headings[s] != 1 for s in evidence["sections"]):
        return groups

    matches = {}
    for number, group in enumerate(groups):
        indices = group.get("indices", [])
        if group.get("kind") != "control" or len(indices) != 1:
            continue
        index = indices[0]
        control = home_controls.get(index)
        if not control or control.get("role") != "link":
            continue
        name = control["name"]
        if name in evidence["names"] and links[name] == headings[name] == 1:
            matches[number] = index
    if len(matches) < 2:
        return groups

    merged = {"kind": "product_cards", "name": "상품 상세 조회", "audience": "public",
              "context": "스토어 홈 · " + " / ".join(evidence["sections"]),
              "basis": "pinned_source", "source_url": evidence["source_url"],
              "indices": list(matches.values())}
    first = next(iter(matches))
    return [merged if i == first else g for i, g in enumerate(groups) if i == first or i not in matches]
