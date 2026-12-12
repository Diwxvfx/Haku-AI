from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .config import settings

logger = logging.getLogger(__name__)

KEY_ERROR_STATUSES = {401, 402, 403, 429, 432, 433}
USAGE_CACHE_SECONDS = 120


class TavilyError(Exception):
    code = "TAVILY_ERROR"

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.user_message = message


class TavilyUnavailable(TavilyError):
    code = "TAVILY_UNAVAILABLE"


class TavilyKeyInvalid(TavilyError):
    code = "TAVILY_KEY_INVALID"


class TavilyQueryError(TavilyError):
    code = "TAVILY_BAD_QUERY"


def _fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def _mask(key: str) -> str:
    value = (key or "").strip()
    if len(value) <= 8:
        return "••••"
    return f"••••{value[-6:]}"


def _reset_at(now: datetime | None = None) -> str:
    current = now or datetime.now(timezone.utc)
    year = current.year + (1 if current.month == 12 else 0)
    month = 1 if current.month == 12 else current.month + 1
    return datetime(year, month, 1, tzinfo=timezone.utc).isoformat(
        timespec="seconds"
    ).replace("+00:00", "Z")


class TavilyClient:
    def __init__(
        self,
        keys: list[str] | tuple[str, ...] | None = None,
        state_path: Path | None = None,
        monthly_limit: int | None = None,
        credit_cost: int | None = None,
    ) -> None:
        self.keys = list(keys if keys is not None else settings.tavily_api_keys)
        self.state_path = state_path or settings.tavily_state_path
        self.monthly_limit = monthly_limit or settings.tavily_monthly_limit
        self.credit_cost = credit_cost or settings.tavily_credit_cost
        self._state = self._load_state()
        self._usage_cache: dict[str, object] | None = None
        self._usage_cache_at: datetime | None = None

    # ------------------------------------------------------------------
    # Rotation state
    # ------------------------------------------------------------------

    def _blank_key(self, key: str) -> dict[str, object]:
        return {
            "fingerprint": _fingerprint(key),
            "used": 0,
            "exhausted": False,
            "last_error": None,
            "last_used_at": None,
        }

    def _load_state(self) -> dict[str, object]:
        state: dict[str, object] = {
            "period": datetime.now(timezone.utc).strftime("%Y-%m"),
            "active": 0 if self.keys else None,
            "keys": [self._blank_key(key) for key in self.keys],
        }
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if "keys" in raw and isinstance(raw["keys"], list):
                    state.update(
                        {
                            "period": str(raw.get("period") or state["period"]),
                            "active": raw.get("active"),
                            "keys": raw["keys"],
                        }
                    )
                elif "index" in raw:
                    state["active"] = int(raw.get("index", 0))
        except Exception:
            pass

        self._sync_keys(state)
        self._state = state
        self._reset_if_needed(state, save=False)
        self._save_state()
        return state

    def _sync_keys(self, state: dict[str, object]) -> None:
        existing = {
            str(item.get("fingerprint")): item
            for item in state.get("keys", [])  # type: ignore[union-attr]
            if isinstance(item, dict)
        }
        keys = []
        for key in self.keys:
            fingerprint = _fingerprint(key)
            item = existing.get(fingerprint)
            keys.append(dict(item) if item else self._blank_key(key))
        state["keys"] = keys

        if not keys:
            state["active"] = None
        else:
            active = state.get("active")
            if not isinstance(active, int) or active < 0 or active >= len(keys):
                state["active"] = self._next_non_exhausted(0, keys)
            if state["active"] is None:
                state["active"] = self._next_non_exhausted(0, keys)

    def _save_state(self) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.state_path.with_suffix(".tmp")
            temp.write_text(
                json.dumps(self._state, indent=2),
                encoding="utf-8",
            )
            temp.replace(self.state_path)
        except Exception:
            logger.warning("Could not persist the Tavily rotation state.", exc_info=True)

    def _key_state(self, index: int) -> dict[str, object]:
        return self._state["keys"][index]  # type: ignore[index]

    def _is_exhausted(self, index: int) -> bool:
        item = self._key_state(index)
        return bool(item.get("exhausted")) or int(item.get("used", 0)) >= self.monthly_limit

    def _next_non_exhausted(
        self,
        start: int,
        keys: list[dict[str, object]] | None = None,
    ) -> int | None:
        items = keys if keys is not None else self._state["keys"]  # type: ignore[assignment]
        if not items:
            return None
        for offset in range(len(items)):
            index = (start + offset) % len(items)
            item = items[index]
            if not item.get("exhausted") and int(item.get("used", 0)) < self.monthly_limit:
                return index
        return None

    def _reset_if_needed(self, state: dict[str, object] | None = None, save: bool = True) -> None:
        target = state or self._state
        period = datetime.now(timezone.utc).strftime("%Y-%m")
        if str(target.get("period")) != period:
            for item in target.get("keys", []):  # type: ignore[union-attr]
                item["used"] = 0
                item["exhausted"] = False
                item["last_error"] = None
            target["period"] = period
            target["active"] = self._next_non_exhausted(0, target.get("keys", []))  # type: ignore[arg-type]
            if save:
                self._save_state()

        for index in range(len(target.get("keys", []))):  # type: ignore[arg-type]
            if int(target["keys"][index].get("used", 0)) >= self.monthly_limit:
                target["keys"][index]["exhausted"] = True

        # The required order is strict: key 1 until it is used up, then key 2,
        # then key 3, then key 4. Always resume at the lowest usable key.
        target["active"] = self._next_non_exhausted(
            0, target.get("keys", [])  # type: ignore[arg-type]
        )
        if save and target is self._state:
            self._save_state()

    def _mark_exhausted(self, index: int, reason: str | None) -> None:
        item = self._key_state(index)
        item["exhausted"] = True
        item["last_error"] = reason
        current = self._state.get("active")
        if current == index:
            self._state["active"] = self._next_non_exhausted(index + 1)
        self._save_state()

    def status(self) -> dict[str, object]:
        self._reset_if_needed()
        keys: list[dict[str, object]] = []
        active = self._state.get("active")
        for index, key in enumerate(self.keys):
            item = self._key_state(index)
            used = int(item.get("used", 0))
            exhausted = self._is_exhausted(index)
            is_active = (
                isinstance(active, int)
                and active == index
                and not exhausted
            )
            if exhausted:
                status = "exhausted"
                dot = "red"
            elif is_active:
                status = "active"
                dot = "number"
            else:
                status = "queued"
                dot = "orange"
            keys.append(
                {
                    "index": index,
                    "label": f"Key {index + 1}",
                    "masked": _mask(key),
                    "used": min(used, self.monthly_limit),
                    "limit": self.monthly_limit,
                    "remaining": max(0, self.monthly_limit - used),
                    "status": status,
                    "dot": dot,
                    "last_error": item.get("last_error"),
                    "last_used_at": item.get("last_used_at"),
                }
            )

        all_exhausted = bool(keys) and all(key["status"] == "exhausted" for key in keys)
        return {
            "keys": keys,
            "active": active,
            "all_exhausted": all_exhausted,
            "period": self._state.get("period"),
            "limit": self.monthly_limit,
            "remaining": sum(int(key["remaining"]) for key in keys),
            "resets_at": _reset_at(),
        }

    # ------------------------------------------------------------------
    # Tavily requests
    # ------------------------------------------------------------------

    async def _request(self, api_key: str, query: str, max_results: int) -> dict[str, object]:
        payload = {
            "query": query,
            "search_depth": settings.tavily_search_depth,
            "include_answer": "advanced",
            "include_raw_content": False,
            "include_usage": True,
            "max_results": max_results,
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(70.0, connect=15.0)) as client:
                response = await client.post(
                    f"{settings.tavily_base_url}/search",
                    json=payload,
                    headers=headers,
                )
        except httpx.HTTPError as exc:
            raise TavilyUnavailable("Tavily could not be reached.") from exc

        if response.status_code >= 400:
            if response.status_code in KEY_ERROR_STATUSES:
                raise TavilyKeyInvalid(
                    "That Tavily key did not work. Check it and try again.",
                    response.status_code,
                )
            if response.status_code == 400:
                raise TavilyQueryError(
                    "Tavily could not understand that search query.",
                    response.status_code,
                )
            raise TavilyUnavailable(
                f"Tavily returned an error ({response.status_code}).",
                response.status_code,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise TavilyUnavailable("Tavily returned an unreadable response.") from exc

        answer = str(data.get("answer") or "").strip()
        results = data.get("results") or []
        sources: list[dict[str, str]] = []

        for item in results:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            if not url:
                continue
            title = str(item.get("title") or "").strip() or urlparse(url).netloc
            sources.append({"title": title, "url": url})

        if not answer and sources:
            lines = "\n".join(f"- [{source['title']}]({source['url']})" for source in sources[:6])
            answer = (
                "Tavily did not return a written summary. These are the most relevant pages it found:"
                f"\n\n{lines}"
            )

        if not answer:
            raise TavilyUnavailable("Tavily returned no answer and no sources.")

        result: dict[str, object] = {"answer": answer, "sources": sources[:8]}
        usage = data.get("usage")
        if isinstance(usage, dict):
            credits = usage.get("credits")
            if isinstance(credits, (int, float)) and credits > 0:
                result["_credits"] = int(credits)
        return result

    async def search(self, query: str, api_key: str | None = None) -> dict[str, object]:
        if api_key:
            return await self._request(api_key, query, settings.tavily_max_results)

        if not self.keys:
            raise TavilyUnavailable(
                "No Tavily keys are configured. Add TAVILY_API_KEY_1..4 to backend/.env."
            )

        self._reset_if_needed()
        active = self._state.get("active")
        if active is None:
            raise TavilyUnavailable(
                "All Tavily keys have reached their monthly limit. "
                f"They reset on {_reset_at()}."
            )

        failures: list[str] = []
        start = int(active)

        for offset in range(len(self.keys)):
            index = (start + offset) % len(self.keys)
            if self._is_exhausted(index):
                continue
            try:
                result = await self._request(
                    self.keys[index],
                    query,
                    settings.tavily_max_results,
                )
            except TavilyQueryError:
                raise
            except TavilyKeyInvalid as exc:
                failures.append(f"key #{index + 1} ({exc.status})")
                logger.warning(
                    "Tavily key #%s failed (%s); marking it red and rotating.",
                    index + 1,
                    exc.status,
                )
                self._mark_exhausted(index, f"HTTP {exc.status}")
                continue
            except TavilyUnavailable as exc:
                failures.append(f"key #{index + 1} ({exc.status})")
                logger.warning(
                    "Tavily key #%s was unavailable; trying the next key.", index + 1
                )
                self._state["active"] = self._next_non_exhausted(index + 1)
                self._save_state()
                continue

            item = self._key_state(index)
            cost = int(result.pop("_credits", self.credit_cost) or self.credit_cost)
            item["used"] = int(item.get("used", 0)) + max(1, cost)
            item["last_used_at"] = datetime.now(timezone.utc).isoformat(
                timespec="seconds"
            ).replace("+00:00", "Z")
            item["last_error"] = None
            if int(item["used"]) >= self.monthly_limit:
                item["exhausted"] = True
                self._state["active"] = self._next_non_exhausted(index + 1)
                logger.info(
                    "Tavily key #%s reached its monthly limit; rotating.", index + 1
                )
            else:
                self._state["active"] = index
            self._save_state()
            logger.info(
                "Tavily search succeeded with key #%s (%s/%s used).",
                index + 1,
                item["used"],
                self.monthly_limit,
            )
            return result

        logger.warning("All Tavily keys failed or were exhausted: %s", ", ".join(failures))
        raise TavilyUnavailable(
            "All Tavily keys are unavailable or have reached their monthly limit. "
            f"They reset on {_reset_at()}."
        )

    async def validate_key(self, api_key: str) -> bool:
        try:
            await self._request(api_key, "Haku AI", 1)
            return True
        except TavilyError:
            return False

    # ------------------------------------------------------------------
    # Live usage from Tavily
    # ------------------------------------------------------------------

    async def _usage_for_key(self, key: str, index: int) -> dict[str, object]:
        local = self._key_state(index)
        local_used = int(local.get("used", 0))
        result: dict[str, object] = {
            "index": index,
            "label": f"Key {index + 1}",
            "masked": _mask(key),
            "used": local_used,
            "limit": self.monthly_limit,
            "remaining": max(0, self.monthly_limit - local_used),
            "status": "queued",
            "dot": "orange",
            "source": "local",
            "plan": None,
            "last_error": local.get("last_error"),
            "last_used_at": local.get("last_used_at"),
        }
        headers = {"Authorization": f"Bearer {key}"}
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=10.0)) as client:
                response = await client.get(
                    f"{settings.tavily_base_url}/usage",
                    headers=headers,
                )
        except httpx.HTTPError:
            return result

        if response.status_code in KEY_ERROR_STATUSES:
            self._mark_exhausted(index, f"HTTP {response.status_code}")
            result["status"] = "exhausted"
            result["dot"] = "red"
            return result
        if response.status_code >= 400:
            return result

        try:
            data = response.json()
        except ValueError:
            return result

        key_data = data.get("key") or {}
        account = data.get("account") or {}
        used = key_data.get("usage")
        limit = key_data.get("limit")
        if not isinstance(used, int):
            return result

        effective_limit = limit if isinstance(limit, int) and limit > 0 else self.monthly_limit
        if isinstance(limit, int) and limit > 0:
            effective_limit = limit
        # Tavily is the source of truth. Sync the local rotation counter so a
        # key that was already used outside Haku is not over-spent.
        local["used"] = max(local_used, used)
        if int(local["used"]) >= effective_limit:
            local["exhausted"] = True
            if self._state.get("active") == index:
                self._state["active"] = self._next_non_exhausted(index + 1)
        result.update(
            {
                "used": used,
                "limit": effective_limit,
                "remaining": max(0, effective_limit - used),
                "source": "tavily",
                "plan": account.get("current_plan"),
                "account_usage": account.get("plan_usage"),
                "account_limit": account.get("plan_limit"),
                "search_usage": key_data.get("search_usage"),
            }
        )
        if used >= effective_limit:
            local["exhausted"] = True
            result["status"] = "exhausted"
            result["dot"] = "red"
        return result

    async def usage(self, max_age_seconds: int = USAGE_CACHE_SECONDS) -> dict[str, object]:
        self._reset_if_needed()
        now = datetime.now(timezone.utc)
        if (
            self._usage_cache is not None
            and self._usage_cache_at is not None
            and (now - self._usage_cache_at).total_seconds() < max_age_seconds
        ):
            return self._usage_cache

        if not self.keys:
            payload: dict[str, object] = {
                "keys": [],
                "active": None,
                "all_exhausted": False,
                "limit": self.monthly_limit,
                "remaining": 0,
                "resets_at": _reset_at(),
                "checked_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
            }
            self._usage_cache = payload
            self._usage_cache_at = now
            return payload

        results = await asyncio.gather(
            *(
                self._usage_for_key(key, index)
                for index, key in enumerate(self.keys)
            )
        )
        active = self._state.get("active")
        for item in results:
            index = int(item["index"])
            exhausted = self._is_exhausted(index)
            if exhausted:
                item["status"] = "exhausted"
                item["dot"] = "red"
            elif isinstance(active, int) and active == index:
                item["status"] = "active"
                item["dot"] = "number"
            else:
                item["status"] = "queued"
                item["dot"] = "orange"

        payload = {
            "keys": results,
            "active": active,
            "all_exhausted": all(item["status"] == "exhausted" for item in results),
            "limit": self.monthly_limit,
            "remaining": sum(int(item["remaining"]) for item in results),
            "resets_at": _reset_at(),
            "checked_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
        }
        self._usage_cache = payload
        self._usage_cache_at = now
        self._save_state()
        return payload


tavily_client = TavilyClient()
