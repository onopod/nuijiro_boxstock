from __future__ import annotations

import html
import os
import re
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import requests
from flask import Flask, Response


app = Flask(__name__)

DEFAULT_API_VERSION = "2026-04"
DEFAULT_PRODUCT_QUERY = "tag:'委託ボックス'"
SHOPIFY_GRAPHQL_TIMEOUT_SECONDS = 20
TOKEN_EXPIRY_SAFETY_MARGIN_SECONDS = 300
_ACCESS_TOKEN_CACHE: str | None = None
_ACCESS_TOKEN_EXPIRES_AT: float = 0
PLAN_OPTION_NAMES = ["プラン", "plan", "Plan"]
SHELF_OPTION_NAMES = ["棚番号", "棚番", "shelf", "Shelf", "shelf_no", "Shelf No"]
NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}


class ShopifyApiError(RuntimeError):
    """Raised when Shopify Admin API returns an unusable response."""


def _required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ShopifyApiError(f"{name} is not set")
    return value


def _clear_access_token_cache() -> None:
    global _ACCESS_TOKEN_CACHE, _ACCESS_TOKEN_EXPIRES_AT
    _ACCESS_TOKEN_CACHE = None
    _ACCESS_TOKEN_EXPIRES_AT = 0


def get_shopify_access_token() -> str:
    """Fetch and cache a Shopify Admin API access token using Client Credentials Grant."""
    global _ACCESS_TOKEN_CACHE, _ACCESS_TOKEN_EXPIRES_AT

    if _ACCESS_TOKEN_CACHE and time.time() < _ACCESS_TOKEN_EXPIRES_AT:
        return _ACCESS_TOKEN_CACHE

    store_domain = _required_env("SHOPIFY_STORE_DOMAIN")
    client_id = _required_env("SHOPIFY_CLIENT_ID")
    client_secret = _required_env("SHOPIFY_CLIENT_SECRET")

    token_endpoint = f"https://{store_domain}/admin/oauth/access_token"
    response = requests.post(
        token_endpoint,
        json={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
        },
        headers={"Content-Type": "application/json"},
        timeout=SHOPIFY_GRAPHQL_TIMEOUT_SECONDS,
    )

    if response.status_code >= 400:
        raise ShopifyApiError(f"Shopify token API returned HTTP {response.status_code}")

    payload = response.json()
    access_token = str(payload.get("access_token", "")).strip()
    if not access_token:
        raise ShopifyApiError("Shopify token API response did not include access_token")

    try:
        expires_in = int(payload.get("expires_in", 3600))
    except (TypeError, ValueError):
        expires_in = 3600

    _ACCESS_TOKEN_CACHE = access_token
    _ACCESS_TOKEN_EXPIRES_AT = time.time() + expires_in - TOKEN_EXPIRY_SAFETY_MARGIN_SECONDS
    return access_token


def _post_shopify_graphql(endpoint: str, query: str, variables: dict[str, Any] | None) -> requests.Response:
    access_token = get_shopify_access_token()
    return requests.post(
        endpoint,
        json={"query": query, "variables": variables or {}},
        headers={
            "Content-Type": "application/json",
            "X-Shopify-Access-Token": access_token,
        },
        timeout=SHOPIFY_GRAPHQL_TIMEOUT_SECONDS,
    )


def shopify_graphql(query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
    """Call Shopify Admin GraphQL API and return the JSON payload."""
    store_domain = _required_env("SHOPIFY_STORE_DOMAIN")
    api_version = os.environ.get("SHOPIFY_API_VERSION", DEFAULT_API_VERSION).strip() or DEFAULT_API_VERSION

    endpoint = f"https://{store_domain}/admin/api/{api_version}/graphql.json"
    response = _post_shopify_graphql(endpoint, query, variables)

    if response.status_code == 401:
        _clear_access_token_cache()
        response = _post_shopify_graphql(endpoint, query, variables)

    if response.status_code >= 400:
        raise ShopifyApiError(f"Shopify API returned HTTP {response.status_code}")

    payload = response.json()
    if payload.get("errors"):
        raise ShopifyApiError(f"Shopify GraphQL errors: {payload['errors']}")

    return payload


def get_option(selected_options: list[dict[str, Any]], names: list[str]) -> str:
    """Return a variant option value by matching one of the expected option names."""
    normalized_names = {name.casefold() for name in names}
    for option in selected_options:
        option_name = str(option.get("name", "")).strip()
        if option_name in names or option_name.casefold() in normalized_names:
            return str(option.get("value", "")).strip()
    return ""


def get_quantity(level: dict[str, Any], quantity_name: str) -> int:
    """Extract a named inventory quantity from an inventory level."""
    for quantity in level.get("quantities", []) or []:
        if quantity.get("name") == quantity_name:
            try:
                return int(quantity.get("quantity", 0) or 0)
            except (TypeError, ValueError):
                return 0
    return 0


def _natural_sort_key(value: str) -> list[int | str]:
    """Sort shelves in a human-friendly order such as A-2 before A-10."""
    return [int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", value)]


def fetch_boxes() -> list[dict[str, Any]]:
    """Fetch matching Shopify variants and transform them into display rows."""
    product_query = os.environ.get("SHOPIFY_PRODUCT_QUERY", DEFAULT_PRODUCT_QUERY).strip() or DEFAULT_PRODUCT_QUERY
    query = """
    query BoxStatusProducts($query: String!) {
      products(first: 10, query: $query) {
        nodes {
          title
          status
          variants(first: 250) {
            nodes {
              title
              sku
              price
              selectedOptions {
                name
                value
              }
              inventoryItem {
                inventoryLevels(first: 50) {
                  nodes {
                    quantities(names: ["available", "on_hand", "committed"]) {
                      name
                      quantity
                    }
                  }
                }
              }
            }
          }
        }
      }
    }
    """
    payload = shopify_graphql(query, {"query": product_query})
    products = payload.get("data", {}).get("products", {}).get("nodes", []) or []

    rows: list[dict[str, Any]] = []
    for product in products:
        variants = product.get("variants", {}).get("nodes", []) or []
        for variant in variants:
            selected_options = variant.get("selectedOptions", []) or []
            shelf = get_option(selected_options, SHELF_OPTION_NAMES)
            plan = get_option(selected_options, PLAN_OPTION_NAMES)
            inventory_item = variant.get("inventoryItem") or {}
            inventory_levels = (inventory_item.get("inventoryLevels", {}).get("nodes", []) or [])
            available = sum(get_quantity(level, "available") for level in inventory_levels)
            on_hand = sum(get_quantity(level, "on_hand") for level in inventory_levels)
            committed = sum(get_quantity(level, "committed") for level in inventory_levels)
            status = "空き" if available >= 1 else "契約中"

            rows.append(
                {
                    "product_title": str(product.get("title", "")),
                    "product_status": str(product.get("status", "")),
                    "variant_title": str(variant.get("title", "")),
                    "sku": str(variant.get("sku", "")),
                    "price": str(variant.get("price", "")),
                    "plan": plan or "未設定",
                    "shelf": shelf or variant.get("sku") or variant.get("title") or "未設定",
                    "available": available,
                    "on_hand": on_hand,
                    "committed": committed,
                    "status": status,
                }
            )

    return sorted(rows, key=lambda row: _natural_sort_key(str(row["shelf"])))


def color_for_status(status: str) -> str:
    """Return fill color for a display status."""
    if status == "空き":
        return "#82d173"
    if status == "契約中":
        return "#b8b8b8"
    return "#ff8a80"


def _svg_text(value: Any) -> str:
    return html.escape(str(value), quote=True)


def generate_svg(rows: list[dict[str, Any]], error_message: str | None = None) -> str:
    """Generate an embeddable SVG for box status rows or an error message."""
    updated_at = datetime.now(ZoneInfo("Asia/Tokyo")).strftime("%Y-%m-%d %H:%M:%S JST")
    width = 1120
    columns = 5
    card_width = 200
    card_height = 96
    gap = 16
    left = 32
    top = 128

    if error_message:
        safe_error = _svg_text(error_message)
        return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="260" viewBox="0 0 {width} 260" role="img" aria-label="在庫状況の取得に失敗しました">
  <rect width="100%" height="100%" fill="#fff7f7"/>
  <text x="32" y="56" font-family="sans-serif" font-size="28" font-weight="700" fill="#333">ぬい次郎 委託ボックス空き状況</text>
  <rect x="32" y="92" width="1056" height="116" rx="16" fill="#ff8a80" opacity="0.22"/>
  <text x="56" y="140" font-family="sans-serif" font-size="24" font-weight="700" fill="#8a1f18">在庫状況の取得に失敗しました</text>
  <text x="56" y="176" font-family="sans-serif" font-size="14" fill="#8a1f18">{safe_error}</text>
  <text x="32" y="238" font-family="sans-serif" font-size="13" fill="#666">更新日時: {_svg_text(updated_at)}</text>
</svg>'''

    row_count = max(len(rows), 1)
    svg_height = top + ((row_count + columns - 1) // columns) * (card_height + gap) + 48
    cards: list[str] = []

    if rows:
        for index, row in enumerate(rows):
            col = index % columns
            line = index // columns
            x = left + col * (card_width + gap)
            y = top + line * (card_height + gap)
            status = str(row.get("status", "未取得"))
            fill = color_for_status(status)
            cards.append(
                f'''  <g transform="translate({x} {y})">
    <rect width="{card_width}" height="{card_height}" rx="14" fill="#ffffff" stroke="#dddddd"/>
    <circle cx="22" cy="24" r="9" fill="{fill}"/>
    <text x="40" y="30" font-family="sans-serif" font-size="20" font-weight="700" fill="#333">{_svg_text(row.get("shelf", ""))}</text>
    <text x="16" y="56" font-family="sans-serif" font-size="14" fill="#555">状態: {_svg_text(status)}</text>
    <text x="16" y="76" font-family="sans-serif" font-size="14" fill="#555">プラン: {_svg_text(row.get("plan", ""))}</text>
    <text x="126" y="76" font-family="sans-serif" font-size="14" fill="#555">在庫: {_svg_text(row.get("available", 0))}</text>
  </g>'''
            )
    else:
        cards.append(
            f'''  <g transform="translate({left} {top})">
    <rect width="1056" height="96" rx="14" fill="#ffffff" stroke="#dddddd"/>
    <circle cx="22" cy="24" r="9" fill="{color_for_status("未取得・エラー系")}"/>
    <text x="48" y="31" font-family="sans-serif" font-size="18" font-weight="700" fill="#333">表示できる棚情報がありません</text>
    <text x="48" y="62" font-family="sans-serif" font-size="14" fill="#555">SHOPIFY_PRODUCT_QUERY と商品バリエーション設定を確認してください。</text>
  </g>'''
        )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{svg_height}" viewBox="0 0 {width} {svg_height}" role="img" aria-label="ぬい次郎 委託ボックス空き状況">
  <rect width="100%" height="100%" fill="#f7f8fb"/>
  <text x="32" y="48" font-family="sans-serif" font-size="28" font-weight="700" fill="#333">ぬい次郎 委託ボックス空き状況</text>
  <text x="32" y="82" font-family="sans-serif" font-size="14" fill="#666">更新日時: {_svg_text(updated_at)}</text>
  <circle cx="814" cy="76" r="8" fill="{color_for_status("空き")}"/>
  <text x="830" y="81" font-family="sans-serif" font-size="14" fill="#555">空き</text>
  <circle cx="900" cy="76" r="8" fill="{color_for_status("契約中")}"/>
  <text x="916" y="81" font-family="sans-serif" font-size="14" fill="#555">契約中</text>
{chr(10).join(cards)}
</svg>'''


def svg_response(svg: str, status: int = 200) -> Response:
    """Create a no-cache SVG response."""
    return Response(svg, status=status, mimetype="image/svg+xml", headers=NO_CACHE_HEADERS)


@app.get("/")
def healthcheck() -> str:
    return "OK"


@app.get("/box-status.svg")
def box_status_svg() -> Response:
    try:
        return svg_response(generate_svg(fetch_boxes()))
    except Exception:
        app.logger.exception("Failed to generate box status SVG")
        return svg_response(generate_svg([], "現在、在庫状況を取得できません。"), status=500)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
