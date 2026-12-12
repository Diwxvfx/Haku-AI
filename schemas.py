from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Mode = Literal["chat", "search"]


class Source(BaseModel):
    title: str
    url: str


class ModelInfo(BaseModel):
    id: str
    name: str
    provider: str


class MessageOut(BaseModel):
    id: str
    role: Literal["user", "assistant"]
    content: str
    mode: Mode
    sources: list[Source] = Field(default_factory=list)
    note: str | None = None
    created_at: str


class ChatSummary(BaseModel):
    id: str
    title: str
    mode: Mode
    model: str
    created_at: str
    updated_at: str
    expires_at: str
    message_count: int = 0


class ChatOut(ChatSummary):
    messages: list[MessageOut] = Field(default_factory=list)


class ChatCreate(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    mode: Mode = "chat"
    model: str = Field(min_length=1, max_length=200)


class ChatStreamRequest(BaseModel):
    chat_id: str = Field(min_length=1, max_length=120)
    model: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=200_000)
    fallback_note: str | None = Field(default=None, max_length=300)


class SearchRequest(BaseModel):
    chat_id: str = Field(min_length=1, max_length=120)
    query: str = Field(min_length=1, max_length=8_000)
    model: str = Field(min_length=1, max_length=200)
    tavily_key: str | None = Field(default=None, max_length=200)


class ValidateKeyRequest(BaseModel):
    api_key: str = Field(min_length=1, max_length=200)


class ProfileUpdate(BaseModel):
    first_name: str = Field(default="", max_length=80)
    last_name: str = Field(default="", max_length=80)


class ProfileOut(BaseModel):
    uid: str
    first_name: str = ""
    last_name: str = ""
    full_name: str = ""
    email: str = ""
    created_at: str
    updated_at: str
    last_seen_at: str
    chat_count: int = 0
    message_count: int = 0
    is_admin: bool = False
