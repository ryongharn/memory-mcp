# memory-mcp

このフォルダは **Claude Code 用の長期記憶 MCP サーバー** の置き場です。

## 概要

MCP（Model Context Protocol）を使って、Claude Code に会話をまたいだ長期記憶機能を提供します。

## ファイル構成

| ファイル | 説明 |
|---|---|
| `server.py` | MCP サーバーの本体 |
| `requirements.txt` | 依存パッケージ一覧（`pip install -r requirements.txt` で一括インストール） |
| `.gitignore` | Git 管理から除外するファイルの設定 |
| `memories.db` | SQLite データベース（初回起動時に自動生成、Git 管理対象外） |
| `README.md` | このファイル |

---

## ツールの挙動

### save_memory

| パラメーター | 必須 | 説明 |
|---|---|---|
| `project` | ✔ | 記憶を紐づけるプロジェクト名 |
| `content` | ✔ | 保存したい記憶の本文 |
| `summary` | — | 短い要約（省略時は content 先頭 40 文字から自動生成） |
| `type` | — | 記憶の種類（省略時は `context`） |
| `topic` | — | 記憶のトピック（省略時は `general`） |

**重複検出と `reference_count`**  
保存前に `project + type + topic + content` の完全一致チェックを行います。

- **一致あり（重複）:** 新規レコードを作成せず、既存レコードの `reference_count` を +1 して `updated_at` を更新します。戻り値の `status` は `"duplicate"` となり、`existing_id` に既存レコードの ID が返ります。
- **一致なし（新規）:** 通常どおり INSERT します。戻り値の `status` は `"saved"` で `reference_count` は `1` から開始します。

**`updated_at` と `reference_count` カラム**

| カラム | 説明 |
|---|---|
| `updated_at` | 最終更新日時（新規保存時は `created_at` と同値、重複検出のたびに更新） |
| `reference_count` | この記憶が何回参照（重複保存試行）されたかのカウント |

**`summary` の自動生成**  
`summary` を省略した場合（または空文字で渡した場合）、`content` の先頭 **40 文字**をベースに要約を自動生成して保存します。

- 改行・連続する空白はスペース 1 つに正規化されます。
- 40 文字を超える場合は末尾に `…` を付与します。
- 明示的に `summary` を指定した場合はそちらを優先します。

**`type` の使い方**  
記憶を種類で分類するための任意のラベルです。以下は使用例です（値は自由に定義できます）。

| 値 | 用途の例 |
|---|---|
| `context` | 一般的な状況メモ（デフォルト） |
| `decision` | 設計・方針の意思決定 |
| `error` | 発生したエラーや注意点 |
| `todo` | 今後やるべきこと |

**`topic` の使い方**  
記憶を機能領域や関心事でグループ化するためのラベルです。値は自由に定義できます。

| 値 | 用途の例 |
|---|---|
| `general` | 分類なし（デフォルト） |
| `auth` | 認証・認可まわり |
| `db` | データベース設計・クエリ |
| `ui` | フロントエンド・デザイン |
| `infra` | インフラ・デプロイ |

**例：**
```
// 新規保存 → status: "saved"
save_memory(project="MyApp", content="認証は JWT を採用")

// 同じ内容を再度保存 → status: "duplicate", existing_id が返る
save_memory(project="MyApp", content="認証は JWT を採用")
```

**`related_candidates`（新規保存時のみ）**  
新規保存時、保存した記憶を除くプロジェクト内の既存記憶をスコアリングし、**score ≥ 20**（`same_type` 一致 or キーワード2語以上）の候補を最大5件 `related_candidates` として返します。自動リンクは作成しません。空配列の場合は関連候補なしを意味します。

**`link_suggestions`（新規保存時のみ）**  
`related_candidates` のうち **score ≥ 50** の候補について、リンク作成の提案を `link_suggestions` として返します。`link_memory` ツールに渡せる形式（`from_memory_id` / `to_memory_id` / `link_type`）で返されますが、自動リンクは作成しません。提案を採用する場合は明示的に `link_memory` を呼んでください。

**戻り値の例（新規・関連候補あり）：**
```json
{
  "status": "saved",
  "id": 6,
  "project": "MyApp",
  "type": "decision",
  "topic": "auth",
  "summary": "認証は JWT を採用",
  "reference_count": 1,
  "created_at": "2026-04-14T09:00:00+00:00",
  "updated_at": "2026-04-14T09:00:00+00:00",
  "related_candidates": [
    {
      "id": 2,
      "summary": "認可は RBAC で実装",
      "type": "decision",
      "topic": "auth",
      "score": 50,
      "match_reasons": ["same_topic", "same_type", "keyword:認証"]
    }
  ],
  "link_suggestions": [
    {
      "from_memory_id": 6,
      "to_memory_id": 2,
      "link_type": "related_to"
    }
  ]
}
```

**戻り値の例（重複）：**
```json
{
  "status": "duplicate",
  "existing_id": 5,
  "project": "MyApp",
  "type": "context",
  "topic": "general",
  "summary": "認証は JWT を採用",
  "reference_count": 2,
  "updated_at": "2026-04-14T09:05:00+00:00"
}
```

---

### search_memory

| パラメーター | 必須 | 説明 |
|---|---|---|
| `query` | ✔ | 検索キーワード（部分一致） |
| `project` | — | 絞り込むプロジェクト名（省略時は全プロジェクト） |
| `type` | — | 絞り込む記憶の種類（省略時はすべての種類） |
| `topic` | — | 絞り込むトピック（省略時はすべてのトピック） |
| `limit` | — | 最大取得件数（デフォルト 10） |

取得結果には `updated_at`（最終更新日時）と `reference_count`（参照カウント）が含まれます。

---

### recall_memory

| パラメーター | 必須 | 説明 |
|---|---|---|
| `project` | ✔ | 取得するプロジェクト名 |
| `type` | — | 絞り込む記憶の種類（省略時はすべての種類） |
| `topic` | — | 絞り込むトピック（省略時はすべてのトピック） |
| `limit` | — | 最大取得件数（デフォルト 20） |

取得結果には `updated_at`（最終更新日時）と `reference_count`（参照カウント）が含まれます。

---

### link_memory

2 つの記憶 ID を関連付けて `memory_links` テーブルに保存します。

| パラメーター | 必須 | 説明 |
|---|---|---|
| `from_memory_id` | ✔ | 関連元の記憶 ID |
| `to_memory_id` | ✔ | 関連先の記憶 ID |
| `link_type` | — | 関連の種類（省略時は `related`） |

**`link_type` の使い方**  
関連の性質を表す任意のラベルです。以下は使用例です（値は自由に定義できます）。

| 値 | 用途の例 |
|---|---|
| `related` | 一般的な関連（デフォルト） |
| `contradicts` | 内容が矛盾・対立する |
| `supersedes` | 一方が他方を上書き・更新する |
| `depends_on` | 一方が他方に依存する |

**注意：** 指定した `from_memory_id` / `to_memory_id` のどちらかが存在しない場合は、エラーが返されリンクは作成されません。

**例：**
```
// ID 1 と ID 4 の記憶を「supersedes」で関連付ける
link_memory(from_memory_id=4, to_memory_id=1, link_type="supersedes")

// link_type を省略 → "related" として保存
link_memory(from_memory_id=2, to_memory_id=3)
```

**戻り値の例：**
```json
{
  "status": "linked",
  "id": 1,
  "from_memory_id": 4,
  "to_memory_id": 1,
  "link_type": "supersedes",
  "created_at": "2026-04-14T07:44:21.895839+00:00"
}
```

---

### list_links

`memory_links` テーブルのリンク一覧を返します。`memory_id` を指定すると、その記憶が関与する（from / to どちら側でも）リンクのみに絞り込めます。

| パラメーター | 必須 | 説明 |
|---|---|---|
| `memory_id` | — | 絞り込む記憶 ID（省略時は全リンクを返す） |
| `limit` | — | 最大取得件数（デフォルト 50） |

**例：**
```
// 全リンクを取得
list_links()

// ID 3 が関与するリンクのみ取得
list_links(memory_id=3)
```

**戻り値の例：**
```json
[
  {
    "id": 1,
    "from_memory_id": 3,
    "to_memory_id": 4,
    "link_type": "related_to",
    "created_at": "2026-04-14T08:05:05.602018+00:00"
  }
]
```

---

### get_related_memories

指定した `memory_id` に双方向でリンクされている記憶を `link_type` と `direction`（`outgoing` / `incoming`）付きで返します。

| パラメーター | 必須 | 説明 |
|---|---|---|
| `memory_id` | ✔ | 関連記憶を調べたい記憶 ID |
| `link_type` | — | 絞り込む link_type（省略時はすべての種類） |

- `direction: "outgoing"` — 指定した記憶 → 関連先
- `direction: "incoming"` — 関連元 → 指定した記憶

**例：**
```
// ID 3 に関連するすべての記憶を取得
get_related_memories(memory_id=3)

// ID 3 に "related_to" でリンクされた記憶のみ取得
get_related_memories(memory_id=3, link_type="related_to")
```

**戻り値の例：**
```json
[
  {
    "id": 4,
    "project": "ClaudeTest",
    "content": "長期記憶は Claude Code の外部MCPに保存する",
    "summary": "長期記憶方針 topic付き",
    "type": "decision",
    "topic": "memory_mcp",
    "created_at": "2026-04-14T07:44:21.895839+00:00",
    "link_type": "related_to",
    "direction": "outgoing"
  }
]
```

---

### delete_memory

指定した `id` の記憶を削除します。その記憶を参照している `memory_links` も合わせて削除されます。

| パラメーター | 必須 | 説明 |
|---|---|---|
| `id` | ✔ | 削除する記憶の ID |

**注意：** 存在しない ID を指定するとエラーが返されます。削除と同時に関連リンクも消えるため、事前に `list_links(memory_id=...)` で確認することを推奨します。

**例：**
```
delete_memory(id=2)
```

**戻り値の例：**
```json
{
  "status": "deleted",
  "id": 2,
  "deleted_links": 1
}
```
`deleted_links` は合わせて削除されたリンクの件数です。

---

### delete_link

指定した `id` のリンクを `memory_links` テーブルから削除します。記憶本体には影響しません。

| パラメーター | 必須 | 説明 |
|---|---|---|
| `id` | ✔ | 削除するリンクの ID |

**例：**
```
delete_link(id=1)
```

**戻り値の例：**
```json
{ "status": "deleted", "id": 1 }
```

---

### list_duplicate_memories

`project + type + topic + content` が完全一致する重複記憶のグループ一覧を返します。各グループには重複件数（`count`）と該当する全 ID（`ids`）が含まれます。

| パラメーター | 必須 | 説明 |
|---|---|---|
| `project` | — | 絞り込むプロジェクト名（省略時は全プロジェクト） |

**例：**
```
// 全プロジェクトの重複を確認
list_duplicate_memories()

// ClaudeTest プロジェクトのみ確認
list_duplicate_memories(project="ClaudeTest")
```

**戻り値の例：**
```json
[
  {
    "project": "ClaudeTest",
    "type": "decision",
    "topic": "general",
    "content": "長期記憶は Claude Code の外部MCPに保存する",
    "count": 2,
    "ids": [2, 3]
  }
]
```
`ids` のうち最小 ID（最初に保存したもの）を残して残りを `delete_memory` で削除するのが典型的な使い方です。

---

### list_duplicate_links

`from_memory_id + to_memory_id + link_type` が完全一致する重複リンクのグループ一覧を返します。

パラメーターなし。

**例：**
```
list_duplicate_links()
```

**戻り値の例：**
```json
[
  {
    "from_memory_id": 3,
    "to_memory_id": 4,
    "link_type": "related_to",
    "count": 2,
    "ids": [1, 2]
  }
]
```
`ids` のうち最小 ID を残して残りを `delete_link` で削除するのが典型的な使い方です。

---

### suggest_related_memories

入力内容に近い既存の記憶をスコアリングして候補として返します。ベクトル検索は使わず、SQLite + Python の簡易ロジックで動作します。

| パラメーター | 必須 | 説明 |
|---|---|---|
| `project` | ✔ | 検索対象のプロジェクト名 |
| `content` | ✔ | 比較元となる記憶の本文 |
| `type` | — | 比較元の記憶の種類（省略時は `context`） |
| `topic` | — | 比較元の記憶のトピック（省略時は `general`） |
| `limit` | — | 返す最大件数（デフォルト 10） |

**スコアリング基準（加算方式）**

| 条件 | 加点 | `match_reasons` への記録 |
|---|---|---|
| `project + type + topic + content` が完全一致 | +100 | `exact_duplicate` |
| `topic` が一致 | +30 | `same_topic` |
| `type` が一致 | +20 | `same_type` |
| `content` のキーワードが記憶本文に含まれる（1語につき） | +10 | `keyword:<語>` |

- **重複候補は必ず先頭**に来ます（score ≥ 100）。
- スコアが同じ場合は DB の取得順（id 昇順）になります。

**キーワード抽出ルール**

| ステップ | 処理内容 |
|---|---|
| 1. 記号分割 | 空白・句読点・括弧・スラッシュ・等号などで分割 |
| 2. ひらがな分割 | ひらがな連続部分でさらに分割し、助詞・活用語尾を切り離す |
| 2b. 文字種境界分割 | 漢字/カタカナ ↔ ASCII英数字の境界でさらに分割（例: `長期記憶MCP` → `長期記憶` + `MCP`） |
| 3. 英字小文字化 | ASCII アルファベットをすべて小文字に統一（マッチ時も小文字で比較） |
| 4. 長さフィルタ | 2 文字未満・21 文字以上のトークンを除外 |
| 5. ストップワード除去 | 日本語助詞・接続詞・形式名詞、英語ストップワードを除外 |
| 6. 重複排除 | 出現順を保ちつつ重複トークンを除去 |

例：`長期記憶は Claude Code の外部MCPに保存する`
→ ひらがな分割: `長期記憶`, `Claude`, `Code`, `外部MCP`, `保存`
→ 文字種境界分割: `長期記憶`, `Claude`, `Code`, `外部`, `MCP`, `保存`
→ 小文字化・フィルタ後: `長期記憶`, `claude`, `code`, `外部`, `mcp`, `保存`

例：`次は長期記憶MCPの関連候補提示を強化する`
→ ひらがな分割: `次`, `長期記憶MCP`, `関連候補提示`, `強化`
→ 文字種境界分割: `次`, `長期記憶`, `MCP`, `関連候補提示`, `強化`
→ 小文字化・長さフィルタ後: `長期記憶`, `mcp`, `関連候補提示`, `強化`（`次` は1文字で除外）

**例：**
```
suggest_related_memories(
  project="ClaudeTest",
  content="長期記憶は Claude Code の外部MCPに保存する",
  type="decision",
  topic="memory_mcp"
)
```

**戻り値の例：**
```json
[
  {
    "id": 4,
    "summary": "長期記憶方針 topic付き",
    "type": "decision",
    "topic": "memory_mcp",
    "content": "長期記憶は Claude Code の外部MCPに保存する",
    "reference_count": 3,
    "updated_at": "2026-04-14T08:57:03+00:00",
    "score": 180,
    "match_reasons": ["exact_duplicate", "same_topic", "same_type", "keyword:長期記憶", "keyword:Claude", "keyword:Code"]
  }
]
```

---

### マイグレーション（既存データの互換性）

サーバー起動時に自動で `PRAGMA table_info` を確認し、不足カラムを `ALTER TABLE ADD COLUMN` で追加します。データの手動変換は不要です。

| 追加カラム | デフォルト値 | 備考 |
|---|---|---|
| `type` | `'context'` | — |
| `topic` | `'general'` | — |
| `updated_at` | `created_at` と同値 | 既存レコードは `created_at` の値で初期化 |
| `reference_count` | `1` | 既存レコードはすべて 1 から開始 |

`memory_links` テーブルは `CREATE TABLE IF NOT EXISTS` で作成されるため、既存の `memories` テーブルやデータには一切影響しません。

---

## セットアップ手順（Windows / VS Code 初心者向け）

### 1. Python をインストールする

1. [https://www.python.org/downloads/](https://www.python.org/downloads/) を開く
2. 「Download Python 3.x.x」ボタンをクリックしてインストーラーをダウンロード
3. インストーラーを起動し、**「Add python.exe to PATH」にチェックを入れてから**「Install Now」をクリック
4. インストール完了後、VS Code を再起動する

> インストールできたか確認する方法：VS Code のターミナル（Ctrl + @）で以下を実行
> ```
> python --version
> ```
> `Python 3.x.x` と表示されれば OK

---

### 2. VS Code でこのフォルダを開く

1. VS Code を起動する
2. メニューから「ファイル」→「フォルダーを開く」で `memory-mcp` フォルダを選択する

---

### 3. 仮想環境を作る

プロジェクトごとに独立したパッケージ環境を作ります。  
VS Code のターミナル（Ctrl + @）で以下を順番に実行してください。

```bash
# 仮想環境を作成（.venv というフォルダが生成される）
python -m venv .venv

# 仮想環境を有効化
.venv\Scripts\activate
```

> ターミナルの先頭に `(.venv)` と表示されれば有効化成功です。

---

### 4. 必要なパッケージをインストールする

仮想環境が有効な状態で以下を実行します。

```bash
pip install -r requirements.txt
```

> `requirements.txt` に必要なパッケージがまとめて記載されています。  
> `mcp` は Anthropic 公式の MCP Python SDK です。SQLite は Python 標準ライブラリに含まれるため、追加インストール不要です。

---

### 5. サーバーを起動してみる

```bash
python server.py
```

起動するとターミナルが待機状態になります（MCP は標準入出力で通信するため、単体実行では何も表示されません）。  
`Ctrl + C` で停止できます。

---

### 6. VS Code を再度開くときの注意

ターミナルを新しく開いた場合、仮想環境が無効になっています。毎回以下を実行してから作業してください。

```bash
.venv\Scripts\activate
```

> **ヒント：** VS Code がプロジェクトのインタープリターとして `.venv` を認識している場合、  
> 右下のステータスバーに `Python 3.x.x ('.venv')` と表示されます。  
> 表示されていなければ `Ctrl + Shift + P` →「Python: インタープリターを選択」→ `.venv` を選んでください。

---

### 7. Claude Code の MCP 設定に登録する

Claude Code（VS Code 拡張）のコマンドパレット（`Ctrl+Shift+P`）→「Claude: Open MCP Settings」を開き、以下を追加します。

```json
{
  "memory-mcp": {
    "command": "C:\\Users\\<ユーザー名>\\Documents\\ClaudeTest\\memory-mcp\\.venv\\Scripts\\python.exe",
    "args": [
      "C:\\Users\\<ユーザー名>\\Documents\\ClaudeTest\\memory-mcp\\server.py"
    ]
  }
}
```

> `<ユーザー名>` の部分は自分の Windows ユーザー名に置き換えてください。  
> 設定後、Claude Code を再起動するとツールが有効になります。

---

## 現在の機能一覧

| ツール | 分類 | 概要 |
|---|---|---|
| `save_memory` | 書き込み | 記憶を保存。完全一致なら重複検出して `reference_count` を更新。新規保存時は `related_candidates`・`link_suggestions` を返す |
| `recall_memory` | 読み取り | プロジェクトの記憶を新しい順に取得。`type`・`topic` で絞り込み可 |
| `search_memory` | 読み取り | キーワードで `content`・`summary` を部分一致検索 |
| `link_memory` | リンク | 2つの記憶IDを指定した `link_type` で関連付ける |
| `list_links` | リンク | リンク一覧を取得。`memory_id` で絞り込み可 |
| `get_related_memories` | リンク | 指定記憶に双方向でリンクされた記憶を `direction`・`link_type` 付きで返す |
| `delete_memory` | 削除 | 記憶を削除（関連リンクも自動削除） |
| `delete_link` | 削除 | リンクを削除 |
| `list_duplicate_memories` | 保守 | `project + type + topic + content` が完全一致する重複グループを一覧表示 |
| `list_duplicate_links` | 保守 | `from_memory_id + to_memory_id + link_type` が完全一致する重複リンクを一覧表示 |
| `suggest_related_memories` | 提案 | 入力内容に近い記憶をスコアリングして候補として返す（exact_duplicate / same_topic / same_type / keyword） |

---

## 今後の拡張候補

| 優先度 | 内容 | 概要 |
|---|---|---|
| 高 | `update_memory` | content / summary / type / topic を後から更新するツール |
| 高 | `link_suggestions` の自動採用オプション | `save_memory` に `auto_link: true` パラメーターを追加し、提案リンクを自動作成 |
| 中 | `list_projects` | 記憶が存在するプロジェクト名の一覧を返すツール |
| 中 | `link_type` の自動推定 | スコアリング結果から `related_to` / `supersedes` / `contradicts` を自動判定 |
| 中 | キーワード抽出の精度向上 | MeCab や SudachiPy など形態素解析ライブラリの導入（外部依存が増えるためオプション扱い） |
| 低 | ベクトル検索 | `sqlite-vec` や `faiss` を使った埋め込みベース類似検索 |
| 低 | `export_memories` / `import_memories` | JSON / CSV によるデータ入出力 |
| 低 | `expires_at` カラム | 記憶に有効期限を設定し、期限切れを自動アーカイブ |
