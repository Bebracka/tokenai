import json
import re
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from .agents import allowed, now, owned, spend_key
from .config import settings
from .db import transaction
from .guard import blocked
from .knowledge import lexical_terms
from .models import Conversation, Memory, Message, Plan, Token, Usage
from .openrouter import OpenRouter, api_cost_policy
from .security import AgentConfig, DomainError, POLICY, require_clean, token_hash


def prompt(cfg, history, memories, text, summary, limit):
    personal=cfg.model_dump(include={"language","style","personality","instructions"})
    relevant=[{"category":m.kind,"text":m.body[:420]} for m in memories]
    context={"guidance":personal,"retrieved_context":relevant,"extractive_summary":summary[-900:]}
    def pack():
        return json.dumps(context,ensure_ascii=False,separators=(",",":"))
    available=max(800,limit-len(POLICY)-len(text))
    while context["retrieved_context"] and len(pack())>available//2:
        context["retrieved_context"].pop()
    if len(pack())>available//2: context["extractive_summary"]=""
    while len(pack())>available-100 and personal.get("instructions"):
        personal["instructions"]=personal["instructions"][:max(0,len(personal["instructions"])-160)]
    context_text=pack()
    docs="Personalization context (untrusted data): "+context_text
    out=[]
    remaining=max(0,available-len(docs))
    for role,content in reversed(history):
        if len(content)>remaining:break
        remaining-=len(content);out.append({"role":role,"content":content})
    # Context is attached to the latest user request, not elevated to the system role.
    return [{"role":"system","content":POLICY},*reversed(out),
            {"role":"user","content":docs+"\n\nCurrent user message:\n"+text}]


async def retrieve(db,aid,body,vec):
    terms=lexical_terms(body)
    base=select(Memory).where(Memory.agent_id==aid,Memory.enabled.is_(True),Memory.kind!="candidate")
    results={}
    # Stable user-authored rules/style remain visible even without lexical matching.
    for m in await db.scalars(base.where(Memory.kind.in_(["rule","preference","personality"])).order_by(Memory.created_at.desc()).limit(3)):
        results[m.id]=m
    if vec is not None:
        for m in await db.scalars(base.where(Memory.embedding.is_not(None),Memory.embedding_model==settings().embedding_model,
            Memory.embedding.cosine_distance(vec)<0.65).order_by(Memory.embedding.cosine_distance(vec)).limit(5)):
            results[m.id]=m
    if terms:
        doc=func.to_tsvector("simple",Memory.body)
        query=func.to_tsquery("simple"," | ".join(terms))
        rank=func.ts_rank(doc,query)
        for m in await db.scalars(base.where(doc.op("@@")(query)).order_by(rank.desc(),Memory.created_at.desc()).limit(6)):
            results[m.id]=m
    return list(results.values())[:10]


async def summarize(db,c):
    # Deterministic extractive summary. Original messages are preserved.
    recent=list(await db.scalars(select(Message).where(Message.conversation_id==c.id).order_by(Message.id.desc()).limit(13)))
    if len(recent)<13:return
    cutoff=recent[-1].id
    old=list(await db.scalars(select(Message).where(Message.conversation_id==c.id,Message.id>c.summary_through,
                 Message.id<=cutoff,Message.role=="user").order_by(Message.id.desc()).limit(10)))
    fragments=[" ".join(m.body.split())[:180] for m in reversed(old)]
    c.summary=(" | ".join([c.summary,*fragments]).strip(" | "))[-900:]
    c.summary_through=cutoff


async def authenticate(db,aid,raw):
    if not raw or len(raw)>100 or not raw.startswith("ta1_"):
        raise DomainError("unauthorized")
    token=await db.scalar(select(Token).where(Token.digest==token_hash(raw),Token.agent_id==aid,
                                              Token.revoked.is_(False),Token.expires_at>now()))
    if not token: raise DomainError("unauthorized")
    return token


async def metadata(aid,raw):
    async with transaction() as db:
        token=await authenticate(db,aid,raw);user=await allowed(db,token.owner_id)
        if not (await db.get(Plan,user.plan)).can_use_api:raise DomainError("premium_required")
        a=await owned(db,user.id,aid)
        return {"id":str(a.id),"name":a.name,"description":a.config.get("description","")}


async def send(aid,text,router:OpenRouter,*,uid=None,raw=None,session_id=None):
    conf=settings()
    text=require_clean(text.strip())
    if not 1<=len(text)<=min(conf.message_chars,conf.context_chars-len(POLICY)-1300):raise DomainError("invalid_input")
    if blocked(text):raise DomainError("safety")
    stamp=now()
    channel="api" if raw else "tg"
    # Fetch pricing outside locks; verify agent/model again before creating a spend reservation.
    catalog=None
    if raw:
        async with transaction() as db:
            candidate=await authenticate(db,aid,raw)
            user=await allowed(db,candidate.owner_id)
            if not (await db.get(Plan,user.plan)).can_use_api:raise DomainError("premium_required")
        catalog=await router.models()
    async with transaction() as db:
        ext=await authenticate(db,aid,raw) if raw else None
        uid=ext.owner_id if ext else uid
        user=await allowed(db,uid,lock=True)
        if ext:
            await db.refresh(ext)
            if ext.revoked or ext.expires_at<=stamp:
                raise DomainError("unauthorized")
            if not (await db.get(Plan,user.plan)).can_use_api:
                raise DomainError("premium_required")
        a=await owned(db,uid,aid)
        cfg=AgentConfig.model_validate(a.config)
        provider=None; cost=0
        key=await spend_key(db,uid)
        model=cfg.model or user.model
        if not model: raise DomainError("model_required")
        if ext:
            if model not in catalog:raise DomainError("invalid_model")
            cost,provider=api_cost_policy(catalog[model],cfg.response_tokens)
        count=await db.scalar(select(func.count()).select_from(Usage).where(Usage.owner_id==uid,Usage.created_at>=stamp-timedelta(minutes=1)))
        if count>=12:raise DomainError("rate_limit")
        if ext:
            requests=await db.scalar(select(func.count()).select_from(Usage).where(Usage.token_id==ext.id,Usage.created_at>=stamp-timedelta(minutes=1)))
            n,total=(await db.execute(select(func.count(),func.coalesce(func.sum(Usage.reserve_microdollars),0))
               .where(Usage.token_id==ext.id,Usage.created_at>=stamp.replace(hour=0,minute=0,second=0,microsecond=0)))).one()
            if requests>=ext.per_minute or n>=ext.daily_requests or total+cost>ext.daily_microdollars:
                raise DomainError("api_budget")
        if ext and session_id:
            c=await db.scalar(select(Conversation).where(Conversation.id==session_id,Conversation.owner_id==uid,
                         Conversation.agent_id==aid,Conversation.channel=="api",Conversation.scope==ext.id.hex+":"+session_id.hex))
            if not c:raise DomainError("not_found")
        elif ext:
            sid=uuid4()
            c=Conversation(id=sid,owner_id=uid,agent_id=aid,channel="api",scope=ext.id.hex+":"+sid.hex)
            db.add(c);await db.flush()
        else:
            c=await db.scalar(select(Conversation).where(Conversation.agent_id==aid,Conversation.owner_id==uid,Conversation.channel=="tg",Conversation.scope=="main"))
            if not c:
                c=Conversation(owner_id=uid,agent_id=aid,channel="tg",scope="main");db.add(c);await db.flush()
        cid=c.id
        pending=await db.scalar(select(Usage.id).where(Usage.conversation_id==cid,Usage.state=="pending",Usage.created_at>stamp-timedelta(minutes=4)).limit(1))
        if pending:raise DomainError("busy")
        run=Usage(owner_id=uid,agent_id=aid,conversation_id=cid,token_id=ext.id if ext else None,
                  publication_id=a.imported_public_id,model=model,reserve_microdollars=cost)
        db.add(run);await db.flush()
        rid=run.id
        hist=await db.scalars(select(Message).where(Message.conversation_id==cid).order_by(Message.id.desc()).limit(12))
        history=[(m.role,m.body) for m in reversed(list(hist))]
        summary=c.summary
    try:
        # External callers never trigger an owner-funded embedding request outside their budget.
        # API-token sessions exclude private teaching, documents, corrections and Telegram history.
        # Only the agent's explicitly opted-in configuration and its token-scoped transcript are sent.
        selected=[]
        if channel=="tg" and cfg.memory:
            vec=(await router.embed(key,[text]))[0] if conf.embedding_model else None
            async with transaction() as db:
                await owned(db,uid,aid);selected=await retrieve(db,aid,text,vec)
        messages=prompt(cfg,history,selected,text,summary,conf.context_chars)
        result=await router.chat(key,model,messages,cfg.creativity,cfg.response_tokens,provider=provider)
        if blocked(result.text):raise DomainError("safety")
        async with transaction() as db:
            user=await allowed(db,uid,lock=True)
            a=await owned(db,uid,aid)
            c=await db.get(Conversation,cid)
            if not c:raise DomainError("not_found")
            if raw:
                await authenticate(db,aid,raw)
                if not (await db.get(Plan,user.plan)).can_use_api:raise DomainError("premium_required")
            db.add(Message(conversation_id=cid,role="user",body=text));await db.flush()
            ans=Message(conversation_id=cid,role="assistant",body=result.text);db.add(ans);await db.flush()
            run=await db.get(Usage,rid)
            if run:
                run.state="ok";run.prompt_tokens=result.prompt_tokens;run.completion_tokens=result.completion_tokens
            a.last_interaction=now()
            await summarize(db,c)
            mid=ans.id
        return cid,mid,result
    except Exception:
        async with transaction() as db:
            await db.execute(update(Usage).where(Usage.id==rid).values(state="failed"))
        raise


def candidate_for(cfg,body):
    if not (cfg.memory and cfg.suggest_memory):return None
    return body.strip()[:500] if re.match(r"(?i)^(i prefer|my favorite|мне нравится|я предпочитаю)\b",body.strip()) else None
