"""长期记忆 API：查看、检索、上下文预览、整理、置顶、删除。

设计目标
--------
1. 透明：使用者/监护人/医生都能看到 Agent「记住了什么」、为什么被检索到（score/why）。
2. 可控：支持删除（软删除）、置顶、手动整理，满足个人信息保护的最小必要与可撤回原则。
3. 可演示：`/api/memory/context` 直接返回聊天时真正会进入大模型的记忆上下文。
"""
from __future__ import annotations

import json

from starlette.requests import Request
from starlette.responses import JSONResponse

from . import auth
from . import config
from . import memory
from . import memory_extract


def _json(data, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, media_type="application/json; charset=utf-8")


async def _body(request: Request) -> dict:
    try:
        raw = await request.body()
        return json.loads(raw) if raw else {}
    except (ValueError, json.JSONDecodeError):
        return {}


def _require(request: Request, user_id: str):
    """记忆属于敏感数据：必须登录且已绑定该使用者。"""
    acct = auth.account_from_request(request)
    if not acct:
        return None, _json({"error": "未登录或登录已过期"}, 401)
    if not auth.can_access(acct, user_id):
        return None, _json({"error": "无权访问该使用者的记忆"}, 403)
    return acct, None


def _user_id(request: Request, body: dict | None = None) -> str:
    if body and body.get("user_id"):
        return str(body["user_id"])
    return request.query_params.get("user_id", "")


async def list_memories(request: Request) -> JSONResponse:
    user_id = _user_id(request)
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    _, err = _require(request, user_id)
    if err:
        return err
    query = (request.query_params.get("query") or "").strip()
    limit = max(1, min(int(request.query_params.get("limit", 30)), 200))
    if query:
        items = memory.search(user_id, query, limit=limit, budget_chars=4000)
        for it in items:
            it["snippet"] = memory._clip(it.get("content", ""), 160)
        return _json({"memories": items, "stats": memory.stats(user_id), "query": query})
    items = memory.list_memories(
        user_id,
        kind=request.query_params.get("kind") or None,
        category=request.query_params.get("category") or None,
        limit=limit,
        offset=max(0, int(request.query_params.get("offset", 0))),
    )
    return _json({"memories": items, "stats": memory.stats(user_id), "query": None})


async def get_profile(request: Request) -> JSONResponse:
    user_id = _user_id(request)
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    _, err = _require(request, user_id)
    if err:
        return err
    return _json({
        "profile": memory.profile(user_id),
        "stats": memory.stats(user_id),
        "recent": memory.list_memories(user_id, limit=5),
    })


async def get_context(request: Request) -> JSONResponse:
    user_id = _user_id(request)
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    _, err = _require(request, user_id)
    if err:
        return err
    budget = int(request.query_params.get("budget", config.MEMORY_CONTEXT_CHARS))
    ctx = memory.build_context(user_id, request.query_params.get("q", ""), budget_chars=budget)
    return _json(ctx)


async def search_memory(request: Request) -> JSONResponse:
    body = await _body(request)
    user_id = _user_id(request, body)
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    _, err = _require(request, user_id)
    if err:
        return err
    query = (body.get("query") or "").strip()
    limit = max(1, min(int(body.get("limit", config.MEMORY_SEARCH_LIMIT)), 50))
    items = memory.search(user_id, query, limit=limit, budget_chars=4000)
    return _json({"query": query, "items": items, "count": len(items)})


async def create_memory(request: Request) -> JSONResponse:
    body = await _body(request)
    user_id = _user_id(request, body)
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    _, err = _require(request, user_id)
    if err:
        return err
    content = (body.get("content") or "").strip()
    if not content:
        return _json({"error": "content 不能为空"}, 400)
    item = memory.remember(
        user_id, content,
        kind=body.get("kind") or "episode",
        category=body.get("category") or "note",
        importance=float(body.get("importance", 0.6)),
        source="manual",
        occurred_at=body.get("occurred_at"),
    )
    return _json({"ok": True, "memory": item}, 201)


async def consolidate_memory(request: Request) -> JSONResponse:
    body = await _body(request)
    user_id = _user_id(request, body)
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    _, err = _require(request, user_id)
    if err:
        return err
    months = max(1, min(int(body.get("months", 36)), 120))
    result = memory_extract.consolidate(user_id, months=months)
    return _json({"ok": True, "result": result, "stats": memory.stats(user_id)})


async def pin_memory(request: Request) -> JSONResponse:
    item = memory.get(request.path_params["id"])
    if not item:
        return _json({"error": "记忆不存在"}, 404)
    _, err = _require(request, item["user_id"])
    if err:
        return err
    body = await _body(request)
    updated = memory.pin(item["id"], float(body.get("importance", 1.0)))
    return _json({"ok": True, "memory": updated})


async def delete_memory(request: Request) -> JSONResponse:
    item = memory.get(request.path_params["id"])
    if not item:
        return _json({"error": "记忆不存在"}, 404)
    _, err = _require(request, item["user_id"])
    if err:
        return err
    hard = request.query_params.get("hard") in ("1", "true")
    memory.delete(item["id"], hard=hard)
    return _json({"ok": True, "deleted": item["id"], "hard": hard})


async def timeline_memory(request: Request) -> JSONResponse:
    user_id = _user_id(request)
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    _, err = _require(request, user_id)
    if err:
        return err
    days = max(1, min(int(request.query_params.get("days", 365)), 3650))
    limit = max(1, min(int(request.query_params.get("limit", 100)), 300))
    return _json(memory.timeline(user_id, days=days, limit=limit))


async def memory_log(request: Request) -> JSONResponse:
    user_id = _user_id(request)
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    _, err = _require(request, user_id)
    if err:
        return err
    return _json({"events": memory.log(user_id, int(request.query_params.get("limit", 50)))})


async def forget_stale(request: Request) -> JSONResponse:
    body = await _body(request)
    user_id = _user_id(request, body)
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    _, err = _require(request, user_id)
    if err:
        return err
    archived = memory.archive_stale(
        user_id,
        days=int(body.get("days", 365)),
        threshold=float(body.get("threshold", 0.5)),
    )
    return _json({"ok": True, "archived": archived})


memory_routes = [
    ("/api/memory", list_memories, ["GET"]),
    ("/api/memory", create_memory, ["POST"]),
    ("/api/memory/profile", get_profile, ["GET"]),
    ("/api/memory/context", get_context, ["GET"]),
    ("/api/memory/search", search_memory, ["POST"]),
    ("/api/memory/consolidate", consolidate_memory, ["POST"]),
    ("/api/memory/timeline", timeline_memory, ["GET"]),
    ("/api/memory/log", memory_log, ["GET"]),
    ("/api/memory/forget", forget_stale, ["POST"]),
    ("/api/memory/{id}/pin", pin_memory, ["POST"]),
    ("/api/memory/{id}", delete_memory, ["DELETE"]),
]
