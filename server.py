"""
memory-mcp/server.py
Claude Code 用 長期記憶 MCP サーバー

SQLite を使って会話をまたいだ記憶を保存・検索・取得する。
"""

import re
import sqlite3
import json
from datetime import datetime, timezone
from pathlib import Path
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp import types

# -----------------------------------------------------------------------
# データベース設定
# -----------------------------------------------------------------------

# server.py と同じディレクトリに memories.db を作成する
DB_PATH = Path(__file__).parent / "memories.db"


def get_conn() -> sqlite3.Connection:
    """DB 接続を返す。Row を辞書として扱えるよう row_factory を設定。"""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """起動時にテーブルを作成する（なければ）。"""
    with get_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS memories (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                project         TEXT    NOT NULL,            -- どのプロジェクトの記憶か
                content         TEXT    NOT NULL,            -- 記憶の本文
                summary         TEXT    NOT NULL DEFAULT '', -- 短い要約
                type            TEXT    NOT NULL DEFAULT 'context', -- 記憶の種類
                topic           TEXT    NOT NULL DEFAULT 'general', -- 記憶のトピック
                created_at      TEXT    NOT NULL,            -- 保存日時（ISO 8601）
                updated_at      TEXT    NOT NULL,            -- 最終更新日時（ISO 8601）
                reference_count INTEGER NOT NULL DEFAULT 1   -- 重複検出時の参照カウント
            )
        """)
        # project と created_at で絞り込むケースが多いのでインデックスを張る
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_project
            ON memories (project)
        """)
        # 記憶同士の関連を管理するテーブル
        conn.execute("""
            CREATE TABLE IF NOT EXISTS memory_links (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                from_memory_id INTEGER NOT NULL,  -- 関連元の記憶 ID
                to_memory_id   INTEGER NOT NULL,  -- 関連先の記憶 ID
                link_type      TEXT    NOT NULL DEFAULT 'related', -- 関連の種類
                created_at     TEXT    NOT NULL,  -- 作成日時（ISO 8601）
                FOREIGN KEY (from_memory_id) REFERENCES memories(id),
                FOREIGN KEY (to_memory_id)   REFERENCES memories(id)
            )
        """)


def migrate_db() -> None:
    """既存 DB に不足カラムを追加する（後方互換マイグレーション）。"""
    with get_conn() as conn:
        existing = {row[1] for row in conn.execute("PRAGMA table_info(memories)")}
        if "type" not in existing:
            conn.execute(
                "ALTER TABLE memories ADD COLUMN type TEXT NOT NULL DEFAULT 'context'"
            )
        if "topic" not in existing:
            conn.execute(
                "ALTER TABLE memories ADD COLUMN topic TEXT NOT NULL DEFAULT 'general'"
            )
        if "updated_at" not in existing:
            # 既存レコードは created_at と同じ値で初期化する
            conn.execute(
                "ALTER TABLE memories ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''"
            )
            conn.execute("UPDATE memories SET updated_at = created_at WHERE updated_at = ''")
        if "reference_count" not in existing:
            conn.execute(
                "ALTER TABLE memories ADD COLUMN reference_count INTEGER NOT NULL DEFAULT 1"
            )


# -----------------------------------------------------------------------
# MCP サーバー初期化
# -----------------------------------------------------------------------

app = Server("memory-mcp")


# -----------------------------------------------------------------------
# ツール一覧の定義
# -----------------------------------------------------------------------

@app.list_tools()
async def list_tools() -> list[types.Tool]:
    """Claude Code に公開するツールを列挙する。"""
    return [
        types.Tool(
            name="save_memory",
            description="プロジェクトに紐づく記憶を SQLite に保存する。",
            inputSchema={
                "type": "object",
                "properties": {
                    "project": {
                        "type": "string",
                        "description": "記憶を紐づけるプロジェクト名"
                    },
                    "content": {
                        "type": "string",
                        "description": "保存したい記憶の本文"
                    },
                    "summary": {
                        "type": "string",
                        "description": "記憶の短い要約（省略時は content 先頭 40 文字から自動生成）",
                        "default": ""
                    },
                    "type": {
                        "type": "string",
                        "description": "記憶の種類（例: context / decision / error / todo）。省略時は 'context'",
                        "default": "context"
                    },
                    "topic": {
                        "type": "string",
                        "description": "記憶のトピック（例: auth / db / ui）。省略時は 'general'",
                        "default": "general"
                    },
                },
                "required": ["project", "content"],
            },
        ),
        types.Tool(
            name="search_memory",
            description="キーワードで記憶を全文検索する。",
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "検索キーワード（部分一致）"
                    },
                    "project": {
                        "type": "string",
                        "description": "絞り込むプロジェクト名（省略時は全プロジェクト）",
                        "default": ""
                    },
                    "type": {
                        "type": "string",
                        "description": "絞り込む記憶の種類（省略時はすべての種類）",
                        "default": ""
                    },
                    "topic": {
                        "type": "string",
                        "description": "絞り込むトピック（省略時はすべてのトピック）",
                        "default": ""
                    },
                    "limit": {
                        "type": "integer",
                        "description": "最大取得件数（デフォルト 10）",
                        "default": 10
                    },
                },
                "required": ["query"],
            },
        ),
        types.Tool(
            name="recall_memory",
            description="プロジェクトの記憶を新しい順に取得する。",
            inputSchema={
                "type": "object",
                "properties": {
                    "project": {
                        "type": "string",
                        "description": "取得するプロジェクト名"
                    },
                    "type": {
                        "type": "string",
                        "description": "絞り込む記憶の種類（省略時はすべての種類）",
                        "default": ""
                    },
                    "topic": {
                        "type": "string",
                        "description": "絞り込むトピック（省略時はすべてのトピック）",
                        "default": ""
                    },
                    "limit": {
                        "type": "integer",
                        "description": "最大取得件数（デフォルト 20）",
                        "default": 20
                    },
                },
                "required": ["project"],
            },
        ),
        types.Tool(
            name="link_memory",
            description="2 つの記憶 ID を関連付けて memory_links テーブルに保存する。",
            inputSchema={
                "type": "object",
                "properties": {
                    "from_memory_id": {
                        "type": "integer",
                        "description": "関連元の記憶 ID"
                    },
                    "to_memory_id": {
                        "type": "integer",
                        "description": "関連先の記憶 ID"
                    },
                    "link_type": {
                        "type": "string",
                        "description": "関連の種類（例: related / contradicts / supersedes）。省略時は 'related'",
                        "default": "related"
                    },
                },
                "required": ["from_memory_id", "to_memory_id"],
            },
        ),
        types.Tool(
            name="list_links",
            description="memory_links テーブルのリンク一覧を返す。memory_id を指定するとその記憶が関与するリンクのみに絞り込める。",
            inputSchema={
                "type": "object",
                "properties": {
                    "memory_id": {
                        "type": "integer",
                        "description": "絞り込む記憶 ID（省略時は全リンクを返す）"
                    },
                    "limit": {
                        "type": "integer",
                        "description": "最大取得件数（デフォルト 50）",
                        "default": 50
                    },
                },
                "required": [],
            },
        ),
        types.Tool(
            name="get_related_memories",
            description="指定した memory_id に関連する記憶を link_type 付きで返す。双方向（from / to どちら側でも）のリンクを検索する。",
            inputSchema={
                "type": "object",
                "properties": {
                    "memory_id": {
                        "type": "integer",
                        "description": "関連記憶を調べたい記憶 ID"
                    },
                    "link_type": {
                        "type": "string",
                        "description": "絞り込む link_type（省略時はすべての種類）",
                        "default": ""
                    },
                },
                "required": ["memory_id"],
            },
        ),
        types.Tool(
            name="delete_memory",
            description="指定した id の記憶を削除する。関連する memory_links も合わせて削除される。",
            inputSchema={
                "type": "object",
                "properties": {
                    "id": {
                        "type": "integer",
                        "description": "削除する記憶の ID"
                    },
                },
                "required": ["id"],
            },
        ),
        types.Tool(
            name="delete_link",
            description="指定した id のリンクを memory_links テーブルから削除する。",
            inputSchema={
                "type": "object",
                "properties": {
                    "id": {
                        "type": "integer",
                        "description": "削除するリンクの ID"
                    },
                },
                "required": ["id"],
            },
        ),
        types.Tool(
            name="list_duplicate_memories",
            description="project + type + topic + content が完全一致する重複記憶のグループ一覧を返す。",
            inputSchema={
                "type": "object",
                "properties": {
                    "project": {
                        "type": "string",
                        "description": "絞り込むプロジェクト名（省略時は全プロジェクト）",
                        "default": ""
                    },
                },
                "required": [],
            },
        ),
        types.Tool(
            name="list_duplicate_links",
            description="from_memory_id + to_memory_id + link_type が完全一致する重複リンクのグループ一覧を返す。",
            inputSchema={
                "type": "object",
                "properties": {},
                "required": [],
            },
        ),
        types.Tool(
            name="suggest_related_memories",
            description=(
                "入力内容に近い既存の記憶を候補として返す。"
                "exact_duplicate（完全一致）> same_topic > same_type > キーワード重複の順でスコアリングし、"
                "スコアが高い順に返す。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "project": {
                        "type": "string",
                        "description": "検索対象のプロジェクト名"
                    },
                    "content": {
                        "type": "string",
                        "description": "比較元となる記憶の本文"
                    },
                    "type": {
                        "type": "string",
                        "description": "比較元の記憶の種類（省略時は 'context'）",
                        "default": "context"
                    },
                    "topic": {
                        "type": "string",
                        "description": "比較元の記憶のトピック（省略時は 'general'）",
                        "default": "general"
                    },
                    "limit": {
                        "type": "integer",
                        "description": "返す最大件数（デフォルト 10）",
                        "default": 10
                    },
                },
                "required": ["project", "content"],
            },
        ),
    ]


# -----------------------------------------------------------------------
# ツールの実装
# -----------------------------------------------------------------------

@app.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    """ツール呼び出しを振り分けて実行する。"""

    if name == "save_memory":
        return _save_memory(arguments)

    if name == "search_memory":
        return _search_memory(arguments)

    if name == "recall_memory":
        return _recall_memory(arguments)

    if name == "link_memory":
        return _link_memory(arguments)

    if name == "list_links":
        return _list_links(arguments)

    if name == "get_related_memories":
        return _get_related_memories(arguments)

    if name == "delete_memory":
        return _delete_memory(arguments)

    if name == "delete_link":
        return _delete_link(arguments)

    if name == "list_duplicate_memories":
        return _list_duplicate_memories(arguments)

    if name == "list_duplicate_links":
        return _list_duplicate_links(arguments)

    if name == "suggest_related_memories":
        return _suggest_related_memories(arguments)

    # 未知のツール名
    return [types.TextContent(type="text", text=f"Unknown tool: {name}")]


# 日本語・英語の代表的な機能語（キーワード抽出時に除外、すべて小文字で登録）
_STOPWORDS: frozenset[str] = frozenset({
    # 日本語助詞・助動詞・接続詞・形式名詞など（ひらがな）
    "は", "が", "を", "に", "で", "と", "の", "も", "や", "か",
    "から", "まで", "より", "など", "という", "について", "として",
    "では", "には", "への", "ので", "のに", "けど", "けれど",
    "する", "した", "して", "される", "された", "ある", "いる", "なる", "れる",
    "この", "その", "あの", "これ", "それ", "あれ", "ため", "こと", "もの",
    "しかし", "また", "さらに", "ただし", "つまり", "すなわち",
    # 英語ストップワード（小文字）
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
    "in", "on", "at", "to", "for", "of", "and", "or", "but", "with",
    "it", "its", "by", "as", "if", "we", "you", "he", "she", "they",
    "not", "no", "so", "do", "did", "has", "have", "had", "will", "can",
})


# 文字種境界パターン: 非ASCII（漢字・カタカナ等）↔ ASCII英数字 の境界で分割する
# 例: 長期記憶MCP → 長期記憶 / MCP、外部MCP → 外部 / MCP
_CHAR_BOUNDARY = re.compile(
    r'(?<=[^\x00-\x7F])(?=[a-zA-Z0-9])'   # 非ASCII → ASCII英数字
    r'|(?<=[a-zA-Z0-9])(?=[^\x00-\x7F])'  # ASCII英数字 → 非ASCII
)


def _extract_keywords(text: str, min_len: int = 2, max_len: int = 20) -> list[str]:
    """テキストからキーワードを抽出する。

    処理ステップ:
    1. 空白・句読点・記号・括弧などで分割
    2. ひらがな連続部分でさらに分割（助詞・活用語尾を切り離す）
    2b. 文字種境界（漢字/カタカナ ↔ ASCII英数字）でさらに分割
    3. 英字を小文字化
    4. 長さフィルタ（min_len 以上 max_len 以下）
    5. ストップワード除去
    6. 順序を保ちつつ重複排除
    """
    # Step 1: 記号・句読点・括弧・空白で分割
    tokens = re.split(
        r'[\s\u3000\u30FB、。，．・:：/／「」【】（）()\[\]＜＞<>\-_＝=+*＋×÷！？!?＊#＃@＠&＆]+',
        text,
    )
    seen: dict[str, None] = {}
    for tok in tokens:
        # Step 2: ひらがな連続部分でさらに分割（助詞・活用語尾の除去）
        sub_tokens = re.split(r'[\u3041-\u3096]+', tok)
        for sub in sub_tokens:
            # Step 2b: 文字種境界（漢字/カタカナ ↔ ASCII）でさらに分割
            parts = _CHAR_BOUNDARY.split(sub)
            for part in parts:
                # Step 3: 英字を小文字化（日本語部分はそのまま）
                part = re.sub(r'[a-zA-Z]+', lambda m: m.group().lower(), part).strip()
                # Step 4: 長さフィルタ
                if len(part) < min_len or len(part) > max_len:
                    continue
                # Step 5: ストップワード除去
                if part in _STOPWORDS:
                    continue
                seen[part] = None  # 順序を保ちつつ重複排除
    return list(seen.keys())


def _auto_summary(content: str, max_len: int = 40) -> str:
    """content の先頭から最大 max_len 文字を切り出して要約を生成する。
    改行・連続空白は半角スペースに正規化し、末尾が途中で切れた場合は '…' を付ける。
    """
    # 改行と連続空白を正規化
    normalized = " ".join(content.split())
    if len(normalized) <= max_len:
        return normalized
    return normalized[:max_len] + "…"


def _save_memory(args: dict) -> list[types.TextContent]:
    """記憶を DB に保存する。
    project + type + topic + content が完全一致する既存レコードがある場合は
    新規保存せず reference_count を +1 して updated_at を更新し、existing_id を返す。
    summary が未指定なら content から自動生成する。
    """
    project   = args["project"]
    content   = args["content"]
    summary   = args.get("summary", "")
    mem_type  = args.get("type", "") or "context"
    mem_topic = args.get("topic", "") or "general"
    if not summary:
        summary = _auto_summary(content)
    now = datetime.now(timezone.utc).isoformat()

    with get_conn() as conn:
        # 重複チェック: project + type + topic + content の完全一致
        existing = conn.execute(
            """
            SELECT id, reference_count
            FROM memories
            WHERE project = ? AND type = ? AND topic = ? AND content = ?
            LIMIT 1
            """,
            (project, mem_type, mem_topic, content),
        ).fetchone()

        if existing:
            existing_id    = existing["id"]
            new_ref_count  = existing["reference_count"] + 1
            conn.execute(
                "UPDATE memories SET reference_count = ?, updated_at = ? WHERE id = ?",
                (new_ref_count, now, existing_id),
            )
            result = {
                "status": "duplicate",
                "existing_id": existing_id,
                "project": project,
                "type": mem_type,
                "topic": mem_topic,
                "summary": summary,
                "reference_count": new_ref_count,
                "updated_at": now,
            }
            return [types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]

        # 新規保存
        cursor = conn.execute(
            """
            INSERT INTO memories
                (project, content, summary, type, topic, created_at, updated_at, reference_count)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (project, content, summary, mem_type, mem_topic, now, now),
        )
        new_id = cursor.lastrowid

    # 新規保存した記憶を除くプロジェクト内の記憶をスコアリングして関連候補を取得
    # score >= 20（same_type 一致 or キーワード2語以上）を候補とし、最大5件返す
    with get_conn() as conn:
        candidate_rows = conn.execute(
            """
            SELECT id, content, summary, type, topic, updated_at, reference_count
            FROM memories
            WHERE project = ? AND id != ?
            """,
            (project, new_id),
        ).fetchall()

    related = _score_candidates(
        candidate_rows, content, mem_type, mem_topic,
        min_score=20,
    )[:5]

    # score >= 50 の候補についてリンク提案を生成（自動リンクは作成しない）
    link_suggestions = [
        {
            "from_memory_id": new_id,
            "to_memory_id":   c["id"],
            "link_type":      "related_to",
        }
        for c in related if c["score"] >= 50
    ]

    result = {
        "status": "saved",
        "id": new_id,
        "project": project,
        "type": mem_type,
        "topic": mem_topic,
        "summary": summary,
        "reference_count": 1,
        "created_at": now,
        "updated_at": now,
        "related_candidates": related,
        "link_suggestions":   link_suggestions,
    }
    return [types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]


def _search_memory(args: dict) -> list[types.TextContent]:
    """content / summary をキーワードで部分一致検索する。type / topic で絞り込み可。"""
    query     = args["query"]
    project   = args.get("project", "")
    mem_type  = args.get("type", "")
    mem_topic = args.get("topic", "")
    limit     = int(args.get("limit", 10))
    like      = f"%{query}%"

    conditions = ["(content LIKE ? OR summary LIKE ?)"]
    params: list = [like, like]

    if project:
        conditions.append("project = ?")
        params.append(project)
    if mem_type:
        conditions.append("type = ?")
        params.append(mem_type)
    if mem_topic:
        conditions.append("topic = ?")
        params.append(mem_topic)

    where = " AND ".join(conditions)
    params.append(limit)
    sql = f"""
        SELECT id, project, content, summary, type, topic, created_at, updated_at, reference_count
        FROM memories
        WHERE {where}
        ORDER BY created_at DESC
        LIMIT ?
    """

    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()

    results = [dict(row) for row in rows]
    return [types.TextContent(type="text", text=json.dumps(results, ensure_ascii=False, indent=2))]


def _recall_memory(args: dict) -> list[types.TextContent]:
    """指定プロジェクトの記憶を新しい順で返す。type / topic で絞り込み可。"""
    project   = args["project"]
    mem_type  = args.get("type", "")
    mem_topic = args.get("topic", "")
    limit     = int(args.get("limit", 20))

    conditions = ["project = ?"]
    params: list = [project]

    if mem_type:
        conditions.append("type = ?")
        params.append(mem_type)
    if mem_topic:
        conditions.append("topic = ?")
        params.append(mem_topic)

    where = " AND ".join(conditions)
    params.append(limit)
    sql = f"""
        SELECT id, project, content, summary, type, topic, created_at, updated_at, reference_count
        FROM memories
        WHERE {where}
        ORDER BY created_at DESC
        LIMIT ?
    """

    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()

    results = [dict(row) for row in rows]
    return [types.TextContent(type="text", text=json.dumps(results, ensure_ascii=False, indent=2))]


def _link_memory(args: dict) -> list[types.TextContent]:
    """2 つの記憶 ID を関連付けて memory_links に保存する。
    両 ID が memories テーブルに存在しない場合はエラーを返す。
    """
    from_id   = int(args["from_memory_id"])
    to_id     = int(args["to_memory_id"])
    link_type = args.get("link_type", "") or "related"
    created_at = datetime.now(timezone.utc).isoformat()

    with get_conn() as conn:
        # 両 ID の存在確認
        existing_ids = {
            row[0] for row in conn.execute(
                "SELECT id FROM memories WHERE id IN (?, ?)", (from_id, to_id)
            )
        }
        missing = []
        if from_id not in existing_ids:
            missing.append(from_id)
        if to_id not in existing_ids:
            missing.append(to_id)
        if missing:
            error = {"status": "error", "message": f"存在しない記憶 ID: {missing}"}
            return [types.TextContent(type="text", text=json.dumps(error, ensure_ascii=False))]

        cursor = conn.execute(
            "INSERT INTO memory_links (from_memory_id, to_memory_id, link_type, created_at) VALUES (?, ?, ?, ?)",
            (from_id, to_id, link_type, created_at),
        )
        new_id = cursor.lastrowid

    result = {
        "status": "linked",
        "id": new_id,
        "from_memory_id": from_id,
        "to_memory_id": to_id,
        "link_type": link_type,
        "created_at": created_at,
    }
    return [types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]


def _list_links(args: dict) -> list[types.TextContent]:
    """memory_links の一覧を返す。memory_id を指定するとそれが関与するリンクのみに絞り込む。"""
    memory_id = args.get("memory_id")
    limit = int(args.get("limit", 50))

    if memory_id is not None:
        memory_id = int(memory_id)
        sql = """
            SELECT id, from_memory_id, to_memory_id, link_type, created_at
            FROM memory_links
            WHERE from_memory_id = ? OR to_memory_id = ?
            ORDER BY created_at DESC
            LIMIT ?
        """
        params: list = [memory_id, memory_id, limit]
    else:
        sql = """
            SELECT id, from_memory_id, to_memory_id, link_type, created_at
            FROM memory_links
            ORDER BY created_at DESC
            LIMIT ?
        """
        params = [limit]

    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()

    results = [dict(row) for row in rows]
    return [types.TextContent(type="text", text=json.dumps(results, ensure_ascii=False, indent=2))]


def _get_related_memories(args: dict) -> list[types.TextContent]:
    """指定した memory_id に双方向でリンクされている記憶を link_type 付きで返す。"""
    memory_id = int(args["memory_id"])
    link_type_filter = args.get("link_type", "")

    # link_type フィルタを動的に組み立て
    lt_condition = "AND ml.link_type = ?" if link_type_filter else ""

    # from 側（memory_id → 関連先）
    sql_from = f"""
        SELECT m.id, m.project, m.content, m.summary, m.type, m.topic, m.created_at,
               ml.link_type, 'outgoing' AS direction
        FROM memory_links ml
        JOIN memories m ON m.id = ml.to_memory_id
        WHERE ml.from_memory_id = ?
        {lt_condition}
    """
    # to 側（関連元 → memory_id）
    sql_to = f"""
        SELECT m.id, m.project, m.content, m.summary, m.type, m.topic, m.created_at,
               ml.link_type, 'incoming' AS direction
        FROM memory_links ml
        JOIN memories m ON m.id = ml.from_memory_id
        WHERE ml.to_memory_id = ?
        {lt_condition}
    """

    with get_conn() as conn:
        params_from: list = [memory_id]
        params_to: list = [memory_id]
        if link_type_filter:
            params_from.append(link_type_filter)
            params_to.append(link_type_filter)

        rows_from = conn.execute(sql_from, params_from).fetchall()
        rows_to   = conn.execute(sql_to,   params_to).fetchall()

    results = [dict(row) for row in rows_from] + [dict(row) for row in rows_to]
    return [types.TextContent(type="text", text=json.dumps(results, ensure_ascii=False, indent=2))]


def _delete_memory(args: dict) -> list[types.TextContent]:
    """指定した id の記憶と、それを参照する memory_links をまとめて削除する。"""
    mem_id = int(args["id"])

    with get_conn() as conn:
        # 存在確認
        row = conn.execute("SELECT id FROM memories WHERE id = ?", (mem_id,)).fetchone()
        if row is None:
            error = {"status": "error", "message": f"存在しない記憶 ID: {mem_id}"}
            return [types.TextContent(type="text", text=json.dumps(error, ensure_ascii=False))]

        # 関連リンクを先に削除（外部キー制約を回避）
        deleted_links = conn.execute(
            "DELETE FROM memory_links WHERE from_memory_id = ? OR to_memory_id = ?",
            (mem_id, mem_id),
        ).rowcount
        conn.execute("DELETE FROM memories WHERE id = ?", (mem_id,))

    result = {
        "status": "deleted",
        "id": mem_id,
        "deleted_links": deleted_links,
    }
    return [types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]


def _delete_link(args: dict) -> list[types.TextContent]:
    """指定した id のリンクを memory_links から削除する。"""
    link_id = int(args["id"])

    with get_conn() as conn:
        row = conn.execute("SELECT id FROM memory_links WHERE id = ?", (link_id,)).fetchone()
        if row is None:
            error = {"status": "error", "message": f"存在しないリンク ID: {link_id}"}
            return [types.TextContent(type="text", text=json.dumps(error, ensure_ascii=False))]

        conn.execute("DELETE FROM memory_links WHERE id = ?", (link_id,))

    result = {"status": "deleted", "id": link_id}
    return [types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]


def _list_duplicate_memories(args: dict) -> list[types.TextContent]:
    """project + type + topic + content が完全一致する重複グループを返す。
    各グループには count（件数）と ids（重複している全 ID のリスト）を含む。
    """
    project = args.get("project", "")

    conditions = ""
    params: list = []
    if project:
        conditions = "WHERE project = ?"
        params.append(project)

    sql = f"""
        SELECT project, type, topic, content, COUNT(*) AS count,
               GROUP_CONCAT(id ORDER BY id) AS ids
        FROM memories
        {conditions}
        GROUP BY project, type, topic, content
        HAVING COUNT(*) > 1
        ORDER BY count DESC
    """

    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()

    results = []
    for row in rows:
        r = dict(row)
        # ids を文字列リストから整数リストへ変換
        r["ids"] = [int(i) for i in r["ids"].split(",")]
        results.append(r)

    return [types.TextContent(type="text", text=json.dumps(results, ensure_ascii=False, indent=2))]


def _list_duplicate_links(args: dict) -> list[types.TextContent]:
    """from_memory_id + to_memory_id + link_type が完全一致する重複グループを返す。
    各グループには count（件数）と ids（重複している全リンク ID のリスト）を含む。
    """
    sql = """
        SELECT from_memory_id, to_memory_id, link_type, COUNT(*) AS count,
               GROUP_CONCAT(id ORDER BY id) AS ids
        FROM memory_links
        GROUP BY from_memory_id, to_memory_id, link_type
        HAVING COUNT(*) > 1
        ORDER BY count DESC
    """

    with get_conn() as conn:
        rows = conn.execute(sql).fetchall()

    results = []
    for row in rows:
        r = dict(row)
        r["ids"] = [int(i) for i in r["ids"].split(",")]
        results.append(r)

    return [types.TextContent(type="text", text=json.dumps(results, ensure_ascii=False, indent=2))]


def _score_candidates(
    rows: list,
    content: str,
    mem_type: str,
    mem_topic: str,
    exclude_ids: set | None = None,
    min_score: int = 1,
) -> list[dict]:
    """rows をスコアリングして min_score 以上の候補をスコア降順で返す。

    スコア内訳:
      +100 exact_duplicate : project + type + topic + content が完全一致
      + 30 same_topic      : topic が一致
      + 20 same_type       : type が一致
      + 10 keyword:<word>  : キーワードが記憶本文に含まれる（1語につき +10）
    """
    keywords = _extract_keywords(content)
    scored: list[dict] = []

    for row in rows:
        r = dict(row)
        if exclude_ids and r["id"] in exclude_ids:
            continue

        score = 0
        reasons: list[str] = []

        if r["type"] == mem_type and r["topic"] == mem_topic and r["content"] == content:
            score += 100
            reasons.append("exact_duplicate")
        if r["topic"] == mem_topic:
            score += 30
            reasons.append("same_topic")
        if r["type"] == mem_type:
            score += 20
            reasons.append("same_type")

        content_lower = r["content"].lower()
        for kw in keywords:
            if kw in content_lower:
                score += 10
                reasons.append(f"keyword:{kw}")

        if score >= min_score:
            scored.append({
                "id":              r["id"],
                "summary":         r["summary"],
                "type":            r["type"],
                "topic":           r["topic"],
                "content":         r["content"],
                "reference_count": r["reference_count"],
                "updated_at":      r["updated_at"],
                "score":           score,
                "match_reasons":   reasons,
            })

    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored


def _suggest_related_memories(args: dict) -> list[types.TextContent]:
    """入力 content に近い既存記憶をスコアリングして返す。重複候補は必ず先頭に来る（score ≥ 100）。"""
    project   = args["project"]
    content   = args["content"]
    mem_type  = args.get("type", "") or "context"
    mem_topic = args.get("topic", "") or "general"
    limit     = int(args.get("limit", 10))

    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, project, content, summary, type, topic,
                   created_at, updated_at, reference_count
            FROM memories
            WHERE project = ?
            """,
            (project,),
        ).fetchall()

    scored = _score_candidates(rows, content, mem_type, mem_topic, min_score=1)
    return [types.TextContent(
        type="text",
        text=json.dumps(scored[:limit], ensure_ascii=False, indent=2),
    )]


# -----------------------------------------------------------------------
# エントリーポイント
# -----------------------------------------------------------------------

async def main() -> None:
    """標準入出力経由で MCP サーバーを起動する。"""
    init_db()     # テーブルがなければ作成
    migrate_db()  # 既存 DB に不足カラムを追加
    async with stdio_server() as streams:
        await app.run(
            streams[0],  # stdin
            streams[1],  # stdout
            app.create_initialization_options(),
        )


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
