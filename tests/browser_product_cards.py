"""Exercise product-card evidence against an in-memory page. No fixture links are followed."""
import json
import shutil
import unittest

from playwright.sync_api import sync_playwright

from feature_inventory import UI_WORDS, VISIBLE_CONTROLS, candidate_groups


def product(title, url):
    return f'<article class="product-card"><h2><a href="{url}">{title}</a></h2></article>'


def shelf(name, cards):
    return f'<section aria-label="{name}"><div class="product-grid">{"".join(cards)}</div></section>'


def catalog_page():
    featured = [
        product("Fresh Avocado", "/products/71"), product("Fresh Pasta", "/products/72"),
        product("Old Jam", "/product/73"), product("Old Cocoa", "/product/74"),
        product("Login", "/login"), product("Settings", "/settings"),
        product("External brand", "https://elsewhere.example.test/products/73"),
        product("Ad link", "/products/74?token=fixture-hidden-key"),
        product("Edit", "/products/77/edit"), product("News", "/articles/78"),
        product("Account", "https://private:fixture-password@catalog.example.test/products/79"),
    ]
    new_arrivals = [product("Honey", "/products/81"), product("Tea", "/products/82")]
    duplicates = [product("Standard", "/products/91"), product("Featured", "/products/91")]
    articles = [product("First story", "/articles/92"), product("Second story", "/articles/93")]
    root_cards = ('<section aria-label="Bakery"><div class="grid">'
                  '<a href="/products/61"><h3>Rye</h3><span>Loaf</span></a>'
                  '<a href="/products/62"><h3>Wheat</h3><span>Loaf</span></a></div></section>')
    return ('<!doctype html><h1>Store</h1>' + root_cards + shelf("Featured", featured) +
            shelf("New arrivals", new_arrivals) + shelf("Specials", duplicates) + shelf("News", articles) +
            '<nav><a href="/products/82">Site navigation</a></nav>')


class ProductCardBrowserTests(unittest.TestCase):
    def test_only_sibling_details_with_distinct_local_product_targets_are_grouped(self):
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            page = browser.new_page()
            page.route("https://catalog.example.test/**", lambda route: route.fulfill(
                status=200, content_type="text/html", body=catalog_page()))
            page.goto("https://catalog.example.test/")
            snapshot = page.evaluate(VISIBLE_CONTROLS, {"privateView": False, "approved": [], "words": []})
            private = page.evaluate(VISIBLE_CONTROLS, {"privateView": True, "approved": [], "words": UI_WORDS})
            browser.close()
        links = [item for item in snapshot["items"] if item["role"] == "link"]
        controls = [{**link, "scene": "catalog", "audience": "public", "on": ["catalog · 화면 열기"]} for link in links]
        groups = candidate_groups(controls, [{"id": "catalog", "name": "Store"}])
        products = [{controls[i]["name"] for i in g["indices"]} for g in groups if g["kind"] == "product_cards"]
        self.assertCountEqual(products, [{"Fresh Avocado", "Fresh Pasta"}, {"Honey", "Tea"}, {"Old Jam", "Old Cocoa"}, {"Rye", "Wheat"}])
        serialized = json.dumps(snapshot)
        for secret in ("/products/", "fixture-hidden-key", "fixture-password", "elsewhere.example.test"):
            self.assertNotIn(secret, serialized)
        self.assertFalse(any(item.get("card_group") for item in private["items"]))
        self.assertNotIn("Fresh Avocado", json.dumps(private))
