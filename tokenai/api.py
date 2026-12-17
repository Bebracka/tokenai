from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from .chat import authenticate, metadata, send
from .agents import allowed, now, revoke_token
from .models import Plan, Usage
from .db import transaction
from .openrouter import OpenRouter, configure_logging
from .security import DomainError
from sqlalchemy import func, select, text

configure_logging()
app=FastAPI(title="TokenAi API",version="0.1.0",description="Premium, expiring, agent-scoped tokens. Independent sessions. No anonymous inference.")
bearer=HTTPBearer(auto_error=False)
Credentials=Annotated[HTTPAuthorizationCredentials|None,Depends(bearer)]
router=OpenRouter()


class RequestCap:
    """Bound even chunked requests; reject before FastAPI parses the JSON body."""
    def __init__(self,app,limit):
        self.app,self.limit=app,limit

    async def __call__(self,scope,receive,send):
        if scope["type"]!="http" or scope.get("method")!="POST":
            return await self.app(scope,receive,send)
        chunks=[];size=0
        while True:
            message=await receive()
            if message["type"]=="http.disconnect":return
            b=message.get("body", b"");size+=len(b)
            if size>self.limit:
                return await JSONResponse({"error":"body_too_large"},413)(scope,receive,send)
            chunks.append(b)
            if not message.get("more_body"):break
        first=True
        async def replay():
            nonlocal first
            if first:
                first=False
                return {"type":"http.request","body":b"".join(chunks),"more_body":False}
            return await receive()
        return await self.app(scope,replay,send)


app.add_middleware(RequestCap,limit=40000)


class ChatIn(BaseModel):
    model_config=ConfigDict(extra="forbid")
    message:str=Field(min_length=1,max_length=8000)
    session_id:UUID|None=None


class ChatOut(BaseModel):
    session_id:UUID
    reply:str
    prompt_tokens:int|None
    completion_tokens:int|None


@app.exception_handler(DomainError)
async def domain_error(_:Request,e:DomainError):
    key=str(e)
    status={"unauthorized":401,"restricted":403,"premium_required":403,"not_found":404,"safety":422,
            "invalid_input":422,"rate_limit":429,"api_budget":429,"busy":409,"provider_limit":429,
            "credits":402,"invalid_key":503,"key_required":503,"model_required":503,"api_pricing":409,
            "secret_input":422}.get(key,502)
    return JSONResponse({"error":key},status,headers={"Cache-Control":"no-store",**({"WWW-Authenticate":"Bearer"} if status==401 else {})})


@app.exception_handler(RequestValidationError)
async def invalid_request(_:Request,__:RequestValidationError):
    return JSONResponse({"error":"invalid_input"},422,headers={"Cache-Control":"no-store"})


@app.get("/healthz")
async def health():
    try:
        async with transaction() as db:
            await db.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse({"status":"unavailable"},503)
    return {"status":"ok"}


def token(creds):
    if not creds or not creds.credentials.startswith("ta1_") or len(creds.credentials)>100:
        raise DomainError("unauthorized")
    return creds.credentials


@app.get("/api/v1/agents/{agent_id}")
async def get_agent(agent_id:UUID,credentials:Credentials):
    return JSONResponse(await metadata(agent_id,token(credentials)),headers={"Cache-Control":"no-store"})


@app.post("/api/v1/agents/{agent_id}/chat",response_model=ChatOut)
async def chat(agent_id:UUID,payload:ChatIn,credentials:Credentials):
    cid,_,answer=await send(agent_id,payload.message,router,raw=token(credentials),session_id=payload.session_id)
    return JSONResponse(ChatOut(session_id=cid,reply=answer.text,prompt_tokens=answer.prompt_tokens,
                                completion_tokens=answer.completion_tokens).model_dump(mode="json"),headers={"Cache-Control":"no-store"})


@app.get("/api/v1/agents/{agent_id}/usage")
async def usage(agent_id:UUID,credentials:Credentials):
    async with transaction() as db:
        row=await authenticate(db,agent_id,token(credentials))
        user=await allowed(db,row.owner_id)
        if not (await db.get(Plan,user.plan)).can_use_api:raise DomainError("premium_required")
        day=now().replace(hour=0,minute=0,second=0,microsecond=0)
        n,cost,prompt,completion=(await db.execute(select(
            func.count(),func.coalesce(func.sum(Usage.reserve_microdollars),0),
            func.sum(Usage.prompt_tokens),func.sum(Usage.completion_tokens)).where(
                Usage.token_id==row.id,Usage.created_at>=day))).one()
        return JSONResponse({"utc_day":day.date().isoformat(),"attempts":n,"request_limit":row.daily_requests,
            "reserved_micro_usd":int(cost),"budget_micro_usd":row.daily_microdollars,
            "reported_prompt_tokens":prompt,"reported_completion_tokens":completion},headers={"Cache-Control":"no-store"})


@app.delete("/api/v1/agents/{agent_id}/token")
async def revoke_current(agent_id:UUID,credentials:Credentials):
    async with transaction() as db:
        row=await authenticate(db,agent_id,token(credentials))
    await revoke_token(row.owner_id,row.id)
    return JSONResponse({"revoked":True},headers={"Cache-Control":"no-store"})
