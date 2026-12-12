from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .auth import AdminUser, CurrentUser
from .config import BASE_DIR, settings
from .firebase_auth import (
    credentials_available,
    get_firebase_app,
    is_admin_email,
    mask_key,
    reset_request_token,
    set_request_token,
)
from .nvidia import (
    MODELS,
    MODEL_IDS,
    NvidiaError,
    build_chat_messages,
    stream_completion,
)
from .schemas import (
    ChatCreate,
    ChatOut,
    ChatStreamRequest,
    ChatSummary,
    ModelInfo,
    ProfileOut,
    ProfileUpdate,
    SearchRequest,
    ValidateKeyRequest,
)
from .store import Store, get_store, utcnow
from .tavily import (
    TavilyKeyInvalid,
    TavilyQueryError,
    TavilyUnavailable,
    tavily_client,
)

logging.basicConfig(
    level=getattr(logging, settings.log_level, logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("haku")


async def _expiry_loop(store: Store) -> None:
    while True:
        await asyncio.sleep(300)
        try:
            removed = await asyncio.to_thread(store.delete_expired)
            if removed:
                logger.info("Deleted %s expired chat(s).", removed)
        except Exception:
            logger.exception("Chat expiry sweep failed.")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    store = get_store()
    app.state.store = store
    get_firebase_app()
    store_mode = getattr(store, "mode", "admin")
    logger.info(
        "Auth: Firebase project %s | Firestore credentials: %s | storage: %s (%s)",
        settings.firebase_project_id,
        "yes" if credentials_available() else "no",
        store.name,
        store_mode,
    )

    task: asyncio.Task[None] | None = None
    # Auto-expiry is off by default. A token-backed store also cannot sweep
    # other users' chats without an Admin SDK key, so only run the sweep when
    # a positive TTL is configured and the Admin SDK can see every document.
    can_sweep = settings.chat_ttl_hours > 0 and not (
        store.name == "firestore" and store_mode != "admin"
    )
    if can_sweep:
        try:
            await asyncio.to_thread(store.delete_expired)
        except Exception:
            logger.exception("Startup expiry sweep failed.")
        task = asyncio.create_task(_expiry_loop(store))

    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


app = FastAPI(title="Haku AI API", version="0.2.0", lifespan=lifespan)


@app.middleware("http")
async def firebase_token_context(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """Keep the caller's ID token available to the token-backed Firestore client.

    The token is not trusted here. ``require_user`` verifies it; Firestore
    security rules enforce document ownership for every read and write.
    """
    raw = request.headers.get("Authorization", "")
    scheme, _, token = raw.partition(" ")
    reset = set_request_token(token if scheme.lower() == "bearer" else "")
    try:
        return await call_next(request)
    finally:
        reset_request_token(reset)


app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.frontend_origins),
    allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _profile_with_role(profile: dict[str, Any], email: str, claims: dict[str, Any] | None = None) -> dict[str, Any]:
    data = dict(profile)
    data["is_admin"] = is_admin_email(email or str(data.get("email") or ""), claims)
    return data


def _names_from_user(user: Any, payload: ProfileUpdate | None) -> tuple[str, str]:
    first = (payload.first_name if payload else "").strip()
    last = (payload.last_name if payload else "").strip()
    if not first and not last and user.name:
        parts = str(user.name).split(" ", 1)
        first = parts[0].strip()
        last = parts[1].strip() if len(parts) > 1 else ""
    return first[:80], last[:80]


@app.get("/api/health")
async def health(request: Request) -> dict[str, Any]:
    store: Store = request.app.state.store
    return {
        "status": "ok",
        "storage": store.name,
        "models": len(MODELS),
        "tavily_keys": len(settings.tavily_api_keys),
        "tavily_limit": settings.tavily_monthly_limit,
        "ttl_hours": settings.chat_ttl_hours,
        "auth": "firebase",
        "firebase_project": settings.firebase_project_id,
        "firestore": store.name == "firestore",
        "firestore_mode": getattr(store, "mode", ""),
        "admin_email": settings.admin_emails[0] if settings.admin_emails else "",
    }


@app.get("/api/models", response_model=list[ModelInfo])
async def list_models() -> list[dict[str, str]]:
    return list(MODELS)


# ---------------------------------------------------------------------------
# Auth profile
# ---------------------------------------------------------------------------


@app.post("/api/auth/session", response_model=ProfileOut)
async def auth_session(
    request: Request,
    user: CurrentUser,
    payload: ProfileUpdate | None = None,
) -> dict[str, Any]:
    store: Store = request.app.state.store
    existing = await asyncio.to_thread(store.get_profile, user.uid)
    if payload and (payload.first_name.strip() or payload.last_name.strip()):
        first, last = _names_from_user(user, payload)
    elif existing and (
        str(existing.get("first_name") or "").strip()
        or str(existing.get("last_name") or "").strip()
    ):
        first = str(existing.get("first_name") or "").strip()
        last = str(existing.get("last_name") or "").strip()
    else:
        first, last = _names_from_user(user, None)
    profile = await asyncio.to_thread(
        store.upsert_profile, user.uid, first, last, user.email
    )
    return _profile_with_role(profile, user.email, user.claims)


@app.get("/api/auth/profile", response_model=ProfileOut)
async def get_profile(request: Request, user: CurrentUser) -> dict[str, Any]:
    store: Store = request.app.state.store
    profile = await asyncio.to_thread(store.get_profile, user.uid)
    if profile is None:
        first, last = _names_from_user(user, None)
        profile = await asyncio.to_thread(
            store.upsert_profile, user.uid, first, last, user.email
        )
    return _profile_with_role(profile, user.email, user.claims)


@app.post("/api/auth/profile", response_model=ProfileOut)
async def save_profile(
    request: Request,
    user: CurrentUser,
    payload: ProfileUpdate,
) -> dict[str, Any]:
    store: Store = request.app.state.store
    first, last = _names_from_user(user, payload)
    profile = await asyncio.to_thread(
        store.upsert_profile, user.uid, first, last, user.email
    )
    return _profile_with_role(profile, user.email, user.claims)


# ---------------------------------------------------------------------------
# Chats
# ---------------------------------------------------------------------------


@app.post("/api/chats", response_model=ChatSummary)
async def create_chat(
    payload: ChatCreate,
    request: Request,
    user: CurrentUser,
) -> dict[str, Any]:
    if payload.model not in MODEL_IDS:
        raise HTTPException(
            status_code=400,
            detail={"code": "MODEL_UNKNOWN", "message": "That model is not in the Haku model list."},
        )
    store: Store = request.app.state.store
    title = payload.title.strip() or "New chat"
    return await asyncio.to_thread(
        store.create_chat,
        user.uid,
        user.email,
        title[:120],
        payload.mode,
        payload.model,
    )


@app.get("/api/chats", response_model=list[ChatSummary])
async def list_chats(request: Request, user: CurrentUser) -> list[dict[str, Any]]:
    store: Store = request.app.state.store
    return await asyncio.to_thread(store.list_chats, user.uid)


@app.get("/api/chats/{chat_id}", response_model=ChatOut)
async def get_chat(chat_id: str, request: Request, user: CurrentUser) -> dict[str, Any]:
    store: Store = request.app.state.store
    chat = await asyncio.to_thread(store.get_chat, user.uid, chat_id)
    if chat is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "CHAT_NOT_FOUND", "message": "That chat does not exist."},
        )
    return chat


@app.delete("/api/chats/{chat_id}")
async def delete_chat(chat_id: str, request: Request, user: CurrentUser) -> dict[str, Any]:
    store: Store = request.app.state.store
    deleted = await asyncio.to_thread(store.delete_chat, user.uid, chat_id)
    return {"ok": True, "deleted": deleted}


@app.delete("/api/chats")
async def clear_chats(request: Request, user: CurrentUser) -> dict[str, Any]:
    store: Store = request.app.state.store
    deleted = await asyncio.to_thread(store.clear_chats, user.uid)
    return {"ok": True, "deleted": deleted}


@app.post("/api/chat/stream")
async def chat_stream(
    payload: ChatStreamRequest,
    request: Request,
    user: CurrentUser,
) -> StreamingResponse:
    if payload.model not in MODEL_IDS:
        raise HTTPException(
            status_code=400,
            detail={"code": "MODEL_UNKNOWN", "message": "That model is not in the Haku model list."},
        )
    if not settings.nvidia_api_key:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "AI_KEY_MISSING",
                "message": "The AI provider key is missing. Add it to backend/.env and restart.",
            },
        )

    store: Store = request.app.state.store
    chat = await asyncio.to_thread(store.get_chat, user.uid, payload.chat_id)
    if chat is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "CHAT_NOT_FOUND", "message": "That chat does not exist."},
        )

    await asyncio.to_thread(
        store.add_message,
        payload.chat_id,
        "user",
        payload.content,
        "chat",
    )
    history = await asyncio.to_thread(
        store.get_context,
        payload.chat_id,
        settings.max_history_messages,
    )
    profile = await asyncio.to_thread(store.get_profile, user.uid)
    memory = await asyncio.to_thread(
        store.get_user_memory,
        user.uid,
        payload.chat_id,
        16,
    )
    messages = build_chat_messages(history, payload.fallback_note, profile, memory)

    async def events() -> AsyncIterator[str]:
        parts: list[str] = []
        try:
            yield _sse({"type": "start", "chat_id": payload.chat_id})
            if payload.fallback_note:
                yield _sse({"type": "meta", "note": payload.fallback_note})

            async for delta in stream_completion(payload.model, messages):
                parts.append(delta)
                yield _sse({"type": "delta", "text": delta})

            content = "".join(parts).strip()
            if not content:
                yield _sse({"type": "error", "message": "The model returned an empty answer. Try again."})
                return

            await asyncio.to_thread(
                store.add_message,
                payload.chat_id,
                "assistant",
                content,
                "chat",
                None,
                payload.fallback_note,
            )
            yield _sse({"type": "done", "chat_id": payload.chat_id})
        except asyncio.CancelledError:
            content = "".join(parts).strip()
            if content:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(
                        store.add_message,
                        payload.chat_id,
                        "assistant",
                        content,
                        "chat",
                        None,
                        payload.fallback_note,
                    )
            raise
        except NvidiaError as exc:
            logger.warning("AI stream error: %s", exc)
            yield _sse({"type": "error", "message": exc.user_message})
        except Exception:
            logger.exception("Chat stream failed.")
            yield _sse(
                {
                    "type": "error",
                    "message": "Haku could not finish that answer. Try again in a moment.",
                }
            )

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/search")
async def search(payload: SearchRequest, request: Request, user: CurrentUser) -> dict[str, Any]:
    store: Store = request.app.state.store
    chat = await asyncio.to_thread(store.get_chat, user.uid, payload.chat_id)
    if chat is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "CHAT_NOT_FOUND", "message": "That chat does not exist."},
        )

    visitor_key = payload.tavily_key.strip() if payload.tavily_key else None
    try:
        result = await tavily_client.search(payload.query, api_key=visitor_key)
    except TavilyKeyInvalid as exc:
        raise HTTPException(
            status_code=401,
            detail={"code": "TAVILY_KEY_INVALID", "message": exc.user_message},
        ) from exc
    except TavilyQueryError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "TAVILY_BAD_QUERY", "message": exc.user_message},
        ) from exc
    except TavilyUnavailable as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "TAVILY_UNAVAILABLE", "message": exc.user_message},
        ) from exc
    except Exception as exc:
        logger.exception("Tavily search failed.")
        raise HTTPException(
            status_code=502,
            detail={"code": "TAVILY_ERROR", "message": "Tavily could not answer that search."},
        ) from exc

    answer = str(result["answer"])
    sources = list(result["sources"])  # type: ignore[arg-type]

    await asyncio.to_thread(
        store.add_message,
        payload.chat_id,
        "user",
        payload.query,
        "search",
    )
    message = await asyncio.to_thread(
        store.add_message,
        payload.chat_id,
        "assistant",
        answer,
        "search",
        sources,
        None,
    )
    return {"message": message, "sources": sources}


@app.post("/api/search/validate")
async def validate_tavily_key(
    payload: ValidateKeyRequest,
    user: CurrentUser,
) -> dict[str, Any]:
    valid = await tavily_client.validate_key(payload.api_key.strip())
    return {
        "valid": valid,
        "message": "Your Tavily key works." if valid else "That Tavily key did not work.",
    }


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------


@app.get("/api/admin/status")
async def admin_status(request: Request, user: AdminUser) -> dict[str, Any]:
    store: Store = request.app.state.store
    tavily = await tavily_client.usage()
    profiles = await asyncio.to_thread(store.list_profiles, 50)
    stats = await asyncio.to_thread(store.stats)
    recent_chats = await asyncio.to_thread(store.list_recent_chats, 20)

    for profile in profiles:
        profile["is_admin"] = is_admin_email(str(profile.get("email") or ""))

    ai_keys = []
    for index, key in enumerate(settings.nvidia_api_keys):
        ai_keys.append(
            {
                "index": index,
                "label": f"AI key {index + 1}",
                "masked": mask_key(key),
                "status": "active",
                "dot": "green",
            }
        )
    if not ai_keys:
        ai_keys.append(
            {
                "index": 0,
                "label": "AI key 1",
                "masked": "not configured",
                "status": "missing",
                "dot": "green",
            }
        )

    return {
        "admin": {
            "email": user.email,
            "name": user.name,
            "checked_at": utcnow().isoformat(timespec="seconds").replace("+00:00", "Z"),
        },
        "stats": stats,
        "tavily": tavily,
        "ai_keys": ai_keys,
        "models": len(MODELS),
        "users": profiles,
        "recent_chats": recent_chats,
        "storage": store.name,
        "firestore": store.name == "firestore",
        "firestore_mode": getattr(store, "mode", ""),
    }


DIST_DIR = BASE_DIR.parent / "frontend" / "dist"

if DIST_DIR.exists():
    app.mount("/assets", StaticFiles(directory=DIST_DIR / "assets"), name="frontend-assets")

    @app.get("/", include_in_schema=False)
    async def serve_frontend() -> FileResponse:
        return FileResponse(DIST_DIR / "index.html")

    @app.get("/favicon.svg", include_in_schema=False)
    async def serve_favicon() -> FileResponse:
        return FileResponse(DIST_DIR / "favicon.svg")
else:

    @app.get("/", include_in_schema=False)
    async def serve_root() -> dict[str, str]:
        return {"name": "Haku AI API", "status": "ok", "docs": "/docs"}
