import logging
import math
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from typing import Protocol

import httpx

from .config import settings
from .security import DomainError, model_id, redact

API = "https://openrouter.ai/api/v1"
_catalog: tuple[float, dict] = (0, {})


@dataclass(frozen=True)
class Answer:
    text: str
    prompt_tokens: int | None
    completion_tokens: int | None


class EmbeddingProvider(Protocol):
    async def embed(self, key: str, texts: list[str]) -> list[list[float] | None]: ...


def configure_logging():
    # HTTP client debug logs can expose Telegram URL tokens. Never enable them in production.
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    for name in ("httpx", "httpcore", "aiogram.event", "sqlalchemy.engine"):
        logging.getLogger(name).setLevel(logging.WARNING)


class OpenRouter:
    def __init__(self, client: httpx.AsyncClient | None = None):
        self.client = client

    async def request(self, method, path, *, key=None, payload=None):
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        try:
            if self.client:
                res = await self.client.request(method, API + path, headers=headers, json=payload)
            else:
                async with httpx.AsyncClient(timeout=settings().openrouter_timeout, follow_redirects=False) as c:
                    res = await c.request(method, API + path, headers=headers, json=payload)
        except httpx.HTTPError:
            raise DomainError("provider_down") from None
        if res.status_code in {401,403}:
            raise DomainError("invalid_key")
        if res.status_code == 402:
            raise DomainError("credits")
        if res.status_code == 429:
            raise DomainError("provider_limit")
        if not res.is_success:
            raise DomainError("provider_down")
        try:
            obj = res.json()
            if not isinstance(obj, dict) or obj.get("error"):
                raise ValueError
            return obj
        except ValueError:
            raise DomainError("provider_down") from None

    async def validate(self, key):
        data = (await self.request("GET", "/key", key=key)).get("data")
        if not isinstance(data, dict):
            raise DomainError("invalid_key")

    async def models(self):
        global _catalog
        if time.monotonic() - _catalog[0] < 300 and _catalog[1]:
            return _catalog[1]
        data = (await self.request("GET", "/models")).get("data")
        if not isinstance(data, list):
            raise DomainError("provider_down")
        found = {}
        for m in data:
            if not isinstance(m, dict) or not isinstance(m.get("id"),str):
                continue
            arch = m.get("architecture") or {}
            if "text" in arch.get("input_modalities", ["text"]) and "text" in arch.get("output_modalities", ["text"]):
                found[m["id"]] = m
        if not found:
            raise DomainError("provider_down")
        _catalog = (time.monotonic(), found)
        return found

    async def validate_model(self, value):
        value = model_id(value)
        if value not in await self.models():
            raise DomainError("invalid_model")
        return value

    async def chat(self, key, model, messages, temperature, max_tokens, provider=None):
        body = {"model":model,"messages":messages,"temperature":temperature,"max_tokens":max_tokens}
        if provider:
            body["provider"] = provider
        r = await self.request("POST","/chat/completions",key=key,payload=body)
        try:
            text = r["choices"][0]["message"]["content"]
            if not isinstance(text,str) or not text.strip():
                raise ValueError
        except (KeyError, IndexError, TypeError, ValueError):
            raise DomainError("empty_response") from None
        u=r.get("usage")
        def count(k):
            n=u.get(k) if isinstance(u,dict) else None
            return n if isinstance(n,int) and 0<=n<=100000000 else None
        return Answer(redact(text.strip())[:14000],count("prompt_tokens"),count("completion_tokens"))

    async def embed(self, key, texts):
        model = settings().embedding_model
        if not model or not texts:
            return [None for _ in texts]
        try:
            r=await self.request("POST","/embeddings",key=key,payload={"model":model,"input":texts})
            out=[None for _ in texts]
            for row in r.get("data", []):
                v,i=row["embedding"],row["index"]
                if 0<=i<len(out) and len(v)==1536 and all(isinstance(x,(int,float)) and math.isfinite(x) for x in v) and any(v):
                    out[i]=v
            return out
        except (DomainError,KeyError,TypeError,ValueError):
            return [None for _ in texts]


def api_cost_policy(model: dict, max_tokens: int):
    """Conservative estimate in integer micro-USD with provider routing price ceilings."""
    p=model.get("pricing") or {}
    try:
        prompt, completion = (Decimal(str(p[x])) for x in ("prompt","completion"))
        fixed = [Decimal(str(p.get(k,"0"))) for k in ("request","image","audio","web_search","internal_reasoning")]
        length=int(model["context_length"])
        if any(not a.is_finite() or a<0 for a in [prompt,completion,*fixed]) or any(fixed) or not 1<=length<=2_000_000:
            raise ValueError
        if (model.get("supported_parameters") and "max_tokens" not in model["supported_parameters"]):
            raise ValueError
        upper = max(1,int(((prompt*length+completion*max_tokens)*1_000_000).to_integral_value(rounding=ROUND_CEILING)))
        if upper > 1_000_000_000:
            raise ValueError
        return upper, {"require_parameters":True,"max_price":{"prompt":float(prompt*1_000_000),"completion":float(completion*1_000_000),"request":0}}
    except (ValueError,TypeError,KeyError,InvalidOperation,OverflowError):
        raise DomainError("api_pricing") from None
