# nuijiro_boxstock
# Shopify Box Status SVG

Shopifyの商品バリエーション在庫を取得し、委託ボックスの空き状況をSVG画像として返すVercelアプリを作成する。

Shopifyのコレクション説明欄に以下のように埋め込む想定。

```html
<img
  src="https://<vercel-domain>/box-status.svg"
  alt="委託ボックス空き状況"
  style="max-width:100%; height:auto;"
>
```

Vercel上ではFlaskアプリとして動かす。

---

## 目的

Shopifyで管理している「委託ボックス」タグ付き商品のバリエーション在庫を読み取り、棚ごとの空き状況をSVGで表示する。

たとえば、Shopifyの商品バリエーションを以下のように設定しておく。

| プラン | 棚番号 | 在庫 |
|---|---|---:|
| エントリー | A-101 | 1 |
| エントリー | A-102 | 0 |
| ノーマル | B-101 | 1 |
| プレミアム | C-101 | 0 |

この在庫をもとに、以下のように判定する。

| available合計 | 表示 |
|---:|---|
| 1以上 | 空き |
| 0以下 | 契約中 |

---

## 作成する構成

```text
shopify-box-status-svg/
├─ app.py
├─ requirements.txt
├─ vercel.json
├─ README.md
└─ .gitignore
```

---

## 機能要件

### `/`

疎通確認用エンドポイント。

レスポンス例：

```text
OK
```

### `/box-status.svg`

Shopify Admin GraphQL APIから商品バリエーション在庫を取得し、SVG画像を返す。

Shopifyのコレクション説明欄に `<img src="">` で埋め込むため、HTMLではなくSVGとして返す。

レスポンスヘッダーは以下を設定する。

```text
Content-Type: image/svg+xml
Cache-Control: no-store, no-cache, must-revalidate, max-age=0
Pragma: no-cache
Expires: 0
```

---

## 必要なShopify Admin APIスコープ

Shopifyのカスタムアプリで以下のAdmin API権限を付与する。

```text
read_products
read_inventory
```

---

## 環境変数

Vercelの Project Settings → Environment Variables に以下を設定する。

```text
SHOPIFY_STORE_DOMAIN
SHOPIFY_CLIENT_ID
SHOPIFY_CLIENT_SECRET
SHOPIFY_API_VERSION
SHOPIFY_PRODUCT_QUERY
```

例：

```text
SHOPIFY_STORE_DOMAIN=nuijiro.myshopify.com
SHOPIFY_CLIENT_ID=Shopify Dev DashboardのクライアントID
SHOPIFY_CLIENT_SECRET=Shopify Dev Dashboardのシークレット
SHOPIFY_API_VERSION=2026-04
SHOPIFY_PRODUCT_QUERY=tag:'委託ボックス'
```

`SHOPIFY_API_VERSION` は未指定の場合、`2026-04` をデフォルトにする。

`SHOPIFY_PRODUCT_QUERY` は未指定の場合、`tag:'委託ボックス'` をデフォルトにする。

Shopify Dev Dashboardの「シークレット」はAdmin API tokenではない。アプリは `SHOPIFY_CLIENT_ID` / `SHOPIFY_CLIENT_SECRET` を使ったClient Credentials Grantで期限付きの `access_token` を自動取得し、同一Vercel Functionインスタンス内で期限前までキャッシュして利用する。

Client SecretはGitHubにコミットしないこと。Vercel環境変数にはClient IDとClient Secretを設定すること。

---

## Shopifyデータ取得仕様

GraphQL Admin APIを使う。APIアクセス時は、Shopify Dev DashboardのClient ID / Client SecretからClient Credentials Grantで取得した `access_token` を `X-Shopify-Access-Token` ヘッダーに設定する。

取得対象は、`SHOPIFY_PRODUCT_QUERY` に一致する商品。

取得したい情報：

- 商品タイトル
- 商品ステータス
- バリエーションタイトル
- バリエーションSKU
- バリエーション価格
- バリエーションの selectedOptions
- inventoryItem
- inventoryLevels
- available
- on_hand
- committed

GraphQLでは、商品から以下の流れで取得する。

```text
Product
  → variants
    → ProductVariant
      → selectedOptions
      → inventoryItem
        → inventoryLevels
          → quantities(names: ["available", "on_hand", "committed"])
```

---

## バリエーション前提

Shopifyの商品バリエーションは以下の2種類のオプションを持つ想定。

```text
プラン
棚番号
```

例：

| プラン | 棚番号 |
|---|---|
| エントリー | A-101 |
| ノーマル | B-101 |
| プレミアム | C-101 |

ただし、英語環境や表記ゆれに備えて、以下の名前にも対応する。

### プラン

```text
プラン
plan
Plan
```

### 棚番号

```text
棚番号
棚番
shelf
Shelf
shelf_no
Shelf No
```

---

## 在庫判定ロジック

複数ロケーションがある場合は、全ロケーションの `available` を合計する。

判定は以下。

| available合計 | 表示 |
|---:|---|
| 1以上 | 空き |
| 0以下 | 契約中 |

色は以下。

| 状態 | fill |
|---|---|
| 空き | `#82d173` |
| 契約中 | `#b8b8b8` |
| 未取得・エラー系 | `#ff8a80` |

---

## SVG表示仕様

SVG内に以下を表示する。

- タイトル：`ぬい次郎 委託ボックス空き状況`
- 凡例：空き / 契約中
- 更新日時
- 棚番号
- 状態
- プラン
- 在庫数

レイアウトは5列グリッドにする。

棚番号順で並べる。

SVG内に表示する文字列は `html.escape()` などでエスケープする。

---

## エラー時の仕様

Shopify API取得に失敗した場合も、JSONやHTMLではなくSVGを返す。

エラー時SVGには以下を表示する。

```text
在庫状況の取得に失敗しました
```

本番で内部情報が見えないよう、SVGには汎用的なエラーメッセージを表示し、詳細はVercel Logsに残す。

HTTPステータスは `500` で返す。

---

## 実装方針

Python + Flask + requests で実装する。

`app.py` にFlaskアプリを定義する。

主な関数は以下のように分ける。

```python
get_shopify_access_token() -> str
shopify_graphql(query: str, variables: dict) -> dict
get_option(selected_options: list[dict], names: list[str]) -> str
get_quantity(level: dict, quantity_name: str) -> int
fetch_boxes() -> list[dict]
color_for_status(status: str) -> str
generate_svg(rows: list[dict]) -> str
```

---

## requirements.txt

以下を入れる。

```text
Flask==3.0.3
requests==2.32.3
```

---

## vercel.json

Flaskアプリにルーティングされるようにする。

```json
{
  "rewrites": [
    {
      "source": "/(.*)",
      "destination": "/app.py"
    }
  ]
}
```

---

## .gitignore

以下を含める。

```text
.env
.venv/
__pycache__/
*.pyc
.vercel/
```

---

## Shopifyへの貼り付け例

VercelのデプロイURLが以下の場合：

```text
https://nuijiro-box-status.vercel.app
```

Shopifyのコレクション説明欄には以下を貼る。

```html
<img
  src="https://nuijiro-box-status.vercel.app/box-status.svg"
  alt="委託ボックス空き状況"
  style="max-width:100%; height:auto;"
>
```

---

## 注意点

- Shopify Dev Dashboardの「シークレット」はAdmin API tokenではない。
- Client ID / Client Secret からClient Credentials Grantで `access_token` を取得して使う。
- `access_token` は期限付きのため、アプリ側で自動取得・キャッシュする。
- Vercel環境変数にはClient IDとClient Secretを入れる。
- Client SecretはGitHubにコミットしないこと。
- ページアクセスのたびにShopify GraphQL APIを読むため、アクセスが増える場合はキャッシュや定期生成方式を検討すること。
- 取得対象商品は `SHOPIFY_PRODUCT_QUERY` で絞り込むこと。
- 商品バリエーションに `プラン` と `棚番号` のオプションが必要。
- SVGレスポンスにはキャッシュ無効ヘッダーを付けること。
- Shopify API取得に失敗しても、HTMLやJSONではなくエラー表示用SVGを返すこと。

---

## 品質要件

- 型ヒントを付ける。
- APIエラー時もSVGを返す。
- SVGレスポンスにはキャッシュ無効ヘッダーを付ける。
- Client Secretなどの秘密情報をコードに直書きしない。
- 例外処理を入れる。
- 余計な外部ライブラリは使わない。
