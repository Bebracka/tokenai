from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from .db import transaction
from .models import Agent, Audit, Conversation, Credential, Document, Feedback, Memory, Message, Plan, Token, Usage, User
from .security import AgentConfig, DomainError, KEY, credential_plain, crypto, new_external_token, require_clean, token_hash
from .openrouter import OpenRouter

now=lambda:datetime.now(timezone.utc)
KINDS={"fact","rule","preference","personality","example","correction"}


async def ensure_user(user_id, language):
    async with transaction() as db:
        await db.execute(insert(User).values(id=user_id,language="ru" if (language or "").startswith("ru") else "en").on_conflict_do_nothing())
        return await db.get(User,user_id)


async def allowed(db,uid,*,lock=False):
    q=select(User).where(User.id==uid)
    if lock: q=q.with_for_update()
    user=await db.scalar(q)
    if not user or user.restricted:
        raise DomainError("restricted")
    return user


async def owned(db,uid,aid):
    a=await db.scalar(select(Agent).where(Agent.id==aid,Agent.owner_id==uid))
    if not a:
        raise DomainError("not_found")
    return a


async def spend_key(db,uid):
    row=await db.get(Credential,uid)
    if not row:
        raise DomainError("key_required")
    return credential_plain(row.ciphertext)


async def key_set(uid,key,router:OpenRouter):
    if not KEY.fullmatch(key):
        raise DomainError("invalid_key")
    async with transaction() as db:
        await allowed(db,uid)
    await router.validate(key)
    cipher=crypto().encrypt(key.encode()).decode()
    async with transaction() as db:
        await allowed(db,uid,lock=True)
        await db.execute(insert(Credential).values(user_id=uid,ciphertext=cipher).on_conflict_do_update(index_elements=[Credential.user_id],set_={"ciphertext":cipher}))
        db.add(Audit(actor_id=uid,action="credential_replace",subject=str(uid)))


async def key_delete(uid):
    async with transaction() as db:
        await allowed(db,uid,lock=True)
        await db.execute(delete(Credential).where(Credential.user_id==uid))
        db.add(Audit(actor_id=uid,action="credential_delete",subject=str(uid)))


async def set_model(uid,value,router,aid=None):
    value=await router.validate_model(value)
    async with transaction() as db:
        user=await allowed(db,uid,lock=True)
        if aid:
            a=await owned(db,uid,aid)
            a.config=AgentConfig.model_validate({**a.config,"model":value}).model_dump()
        else:
            user.model=value
    return value


async def set_language(uid,lang):
    async with transaction() as db:
        user=await allowed(db,uid,lock=True)
        user.language="ru" if lang=="ru" else "en"


def clean_name(name):
    name=require_clean(name.strip())
    if not 1<=len(name)<=60:
        raise DomainError("invalid_input")
    return name


async def create_in(db,user,name,config=None,imported=None):
    # Caller must hold the owner's SQL row lock across this count/insert.
    plan=await db.get(Plan,user.plan)
    n=await db.scalar(select(func.count()).select_from(Agent).where(Agent.owner_id==user.id))
    if n>=plan.agent_limit:
        raise DomainError("agent_limit")
    a=Agent(owner_id=user.id,name=clean_name(name),config=(config or AgentConfig()).model_dump(),imported_public_id=imported)
    db.add(a); await db.flush()
    user.active_agent=a.id
    return a


async def create(uid,name):
    async with transaction() as db:
        return await create_in(db,await allowed(db,uid,lock=True),name)


async def list_agents(uid,offset=0):
    async with transaction() as db:
        await allowed(db,uid)
        return list(await db.scalars(select(Agent).where(Agent.owner_id==uid).order_by(Agent.created_at,Agent.id).offset(max(0,offset)).limit(7)))


async def get_agent(uid,aid=None,activate=False):
    async with transaction() as db:
        user=await allowed(db,uid,lock=activate)
        a=await owned(db,uid,aid or user.active_agent)
        if activate:
            user.active_agent=a.id
        return a


async def edit_agent(uid,aid,field,value):
    from pydantic import ValidationError
    async with transaction() as db:
        await allowed(db,uid,lock=True)
        a=await owned(db,uid,aid)
        if field=="name":
            a.name=clean_name(value)
        elif field=="model":
            raise DomainError("invalid_input")
        elif field in AgentConfig.model_fields:
            if isinstance(value,str):
                require_clean(value)
            try:
                a.config=AgentConfig.model_validate({**a.config,field:value}).model_dump()
            except ValidationError:
                raise DomainError("invalid_input") from None
        else:
            raise DomainError("invalid_input")
        return a


async def duplicate(uid,aid):
    async with transaction() as db:
        user=await allowed(db,uid,lock=True)
        a=await owned(db,uid,aid)
        b=await create_in(db,user,a.name[:53]+" (copy)",AgentConfig.model_validate(a.config))
        # Deliberately duplicate configuration only, not conversation or private knowledge.
        return b


async def destructive(uid,aid,action):
    async with transaction() as db:
        user=await allowed(db,uid,lock=True)
        a=await owned(db,uid,aid)
        if action=="delete":
            if user.active_agent==aid: user.active_agent=None
            await db.delete(a)
        elif action=="reset":
            await db.execute(delete(Memory).where(Memory.agent_id==a.id))
            await db.execute(delete(Document).where(Document.agent_id==a.id))
            await db.execute(delete(Conversation).where(Conversation.agent_id==a.id,Conversation.owner_id==uid))
        else:
            raise DomainError("invalid_input")
        db.add(Audit(actor_id=uid,action="agent_"+action,subject=str(a.id)))


async def add_memory(uid,aid,kind,body,*,candidate=False):
    if kind not in KINDS or not 1<=len(body.strip())<=5000:
        raise DomainError("invalid_input")
    body=require_clean(body.strip())
    async with transaction() as db:
        await allowed(db,uid,lock=True); await owned(db,uid,aid)
        count=await db.scalar(select(func.count()).select_from(Memory).where(Memory.agent_id==aid,Memory.kind!="document"))
        if count>=500:
            raise DomainError("memory_limit")
        m=Memory(agent_id=aid,kind="candidate" if candidate else kind,body=body,enabled=not candidate)
        db.add(m); await db.flush()
        return m


async def memories(uid,aid,offset=0,kind=None):
    async with transaction() as db:
        await allowed(db,uid); await owned(db,uid,aid)
        q=select(Memory).where(Memory.agent_id==aid)
        q=q.where(Memory.kind==kind) if kind else q.where(Memory.kind!="document")
        return list(await db.scalars(q.order_by(Memory.created_at.desc(),Memory.id).offset(max(0,offset)).limit(7)))


async def memory_action(uid,mid,action,body=None):
    async with transaction() as db:
        await allowed(db,uid,lock=action!="view")
        m=await db.scalar(select(Memory).join(Agent,Agent.id==Memory.agent_id).where(Memory.id==mid,Agent.owner_id==uid))
        if not m: raise DomainError("not_found")
        if action=="approve" and m.kind=="candidate":
            m.kind="fact";m.enabled=True
        elif action=="toggle" and m.kind!="candidate":
            m.enabled=not m.enabled
        elif action=="edit" and m.kind!="candidate":
            if not body or not 1<=len(body.strip())<=5000: raise DomainError("invalid_input")
            m.body=require_clean(body.strip());m.embedding=None;m.embedding_model=None
        elif action=="delete":
            await db.delete(m)
        elif action!="view":
            raise DomainError("invalid_input")
        return m


async def documents(uid,aid,offset=0):
    async with transaction() as db:
        await allowed(db,uid);await owned(db,uid,aid)
        return list(await db.scalars(select(Document).where(Document.agent_id==aid)
            .order_by(Document.created_at.desc(),Document.id).offset(max(0,offset)).limit(7)))


async def delete_document(uid,did):
    async with transaction() as db:
        await allowed(db,uid,lock=True)
        d=await db.scalar(select(Document).join(Agent,Agent.id==Document.agent_id)
                         .where(Document.id==did,Agent.owner_id==uid))
        if not d: raise DomainError("not_found")
        aid=d.agent_id;await db.delete(d)
        return aid


async def save_document(uid,aid,name,digest,chunks,vectors,embedding_model):
    async with transaction() as db:
        await allowed(db,uid,lock=True);await owned(db,uid,aid)
        if await db.scalar(select(Document.id).where(Document.agent_id==aid,Document.digest==digest)):
            raise DomainError("document_duplicate")
        n=await db.scalar(select(func.count()).select_from(Document).where(Document.agent_id==aid))
        if n>=25:
            raise DomainError("document_limit")
        row=Document(agent_id=aid,filename=name,digest=digest);db.add(row);await db.flush()
        db.add_all([Memory(agent_id=aid,kind="document",body=text,document_id=row.id,embedding=v,
                          embedding_model=embedding_model if v is not None else None) for text,v in zip(chunks,vectors,strict=True)])
        return row


async def teaching_context(uid,aid,rid):
    async with transaction() as db:
        await allowed(db,uid)
        m=await db.scalar(select(Message).join(Conversation,Conversation.id==Message.conversation_id).where(
            Message.id==rid,Message.role=="assistant",Conversation.owner_id==uid,Conversation.agent_id==aid,Conversation.channel=="tg"))
        if not m: raise DomainError("not_found")
        q=await db.scalar(select(Message).where(Message.conversation_id==m.conversation_id,Message.role=="user",Message.id<m.id).order_by(Message.id.desc()).limit(1))
        if not q: raise DomainError("not_found")
        return q.body,m.body


async def feedback(uid,mid,vote):
    async with transaction() as db:
        await allowed(db,uid)
        row=await db.scalar(select(Message.id).join(Conversation,Conversation.id==Message.conversation_id).where(
            Message.id==mid,Message.role=="assistant",Conversation.owner_id==uid,Conversation.channel=="tg"))
        if not row:raise DomainError("not_found")
        await db.execute(insert(Feedback).values(message_id=mid,user_id=uid,vote=vote).on_conflict_do_update(
            index_elements=[Feedback.message_id],set_={"vote":vote}))


async def stats(uid,aid):
    async with transaction() as db:
        await allowed(db,uid);a=await owned(db,uid,aid)
        counts={}
        for name,model,col,extra in [
            ("messages",Message,Message.conversation_id,Message.conversation_id.in_(select(Conversation.id).where(Conversation.agent_id==aid))),
            ("memories",Memory,Memory.agent_id,(Memory.agent_id==aid)&(Memory.kind!="document")),
            ("documents",Document,Document.agent_id,Document.agent_id==aid),
            ("examples",Memory,Memory.agent_id,(Memory.agent_id==aid)&(Memory.kind.in_(["example","correction"]))),
        ]:
            counts[name]=await db.scalar(select(func.count()).select_from(model).where(extra))
        rows=(await db.execute(select(Usage.model,func.count(),func.sum(Usage.prompt_tokens+Usage.completion_tokens)).where(
            Usage.agent_id==aid,Usage.owner_id==uid,Usage.state=="ok").group_by(Usage.model))).all()
        counts["usage"]=[dict(model=m,requests=n,tokens=t) for m,n,t in rows]
        return a,counts


async def export_agent(uid,aid):
    async with transaction() as db:
        await allowed(db,uid);a=await owned(db,uid,aid)
        rows=await db.scalars(select(Memory).where(Memory.agent_id==aid,Memory.kind!="candidate").order_by(Memory.created_at))
        return {"format":1,"name":a.name,"config":a.config,"knowledge":[
            {"type":m.kind,"text":m.body,"enabled":m.enabled} for m in rows]}


async def issue_token(uid,aid,rpm,day,budget):
    if not 1<=rpm<=20 or not 1<=day<=300 or not 1000<=budget<=20_000_000:
        raise DomainError("invalid_input")
    async with transaction() as db:
        user=await allowed(db,uid,lock=True);await owned(db,uid,aid);await spend_key(db,uid)
        if not (await db.get(Plan,user.plan)).can_use_api: raise DomainError("premium_required")
        n=await db.scalar(select(func.count()).select_from(Token).where(Token.agent_id==aid,Token.owner_id==uid,Token.revoked.is_(False),Token.expires_at>now()))
        if n>=5:raise DomainError("token_limit")
        raw=new_external_token()
        row=Token(agent_id=aid,owner_id=uid,digest=token_hash(raw),expires_at=now()+timedelta(days=30),
                  per_minute=rpm,daily_requests=day,daily_microdollars=budget)
        db.add(row);await db.flush()
        db.add(Audit(actor_id=uid,action="api_token_issue",subject=str(row.id)))
        return raw,row


async def tokens(uid,aid):
    async with transaction() as db:
        await allowed(db,uid);await owned(db,uid,aid)
        return list(await db.scalars(select(Token).where(Token.agent_id==aid,Token.owner_id==uid,Token.revoked.is_(False),Token.expires_at>now())))


async def revoke_token(uid,tid):
    async with transaction() as db:
        await allowed(db,uid,lock=True)
        row=await db.scalar(select(Token).where(Token.id==tid,Token.owner_id==uid))
        if not row: raise DomainError("not_found")
        row.revoked=True
        db.add(Audit(actor_id=uid,action="api_token_revoke",subject=str(tid)))
        return row.agent_id
