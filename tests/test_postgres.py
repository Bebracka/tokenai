import asyncio
import os

import httpx
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError
from tokenai import agents, api, chat, market, models
from tokenai.db import db_engine, transaction
from tokenai.openrouter import Answer
from tokenai.security import DomainError

pytestmark=[pytest.mark.asyncio,pytest.mark.skipif(os.getenv("TOKENAI_INTEGRATION")!="1",reason="Run scripts/run_postgres_tests.py with disposable pgvector database.")]


class FakeRouter:
    def __init__(self):self.calls=[]
    async def validate(self,key):pass
    async def models(self):return {"vendor/text":{"context_length":10000,"pricing":{"prompt":"0.000001","completion":"0.000002"}}}
    async def validate_model(self,value):
        if value not in await self.models():raise DomainError("invalid_model")
        return value
    async def embed(self,key,texts):return [None for _ in texts]
    async def chat(self,key,model,messages,temp,output,provider=None):
        self.calls.append((key,model,messages,provider))
        return Answer("Simulated by test transport",10,8)


@pytest.fixture
async def dispose():
    yield
    await db_engine().dispose()


async def setup_user(uid,lang="en"):
    await agents.ensure_user(uid,lang)
    async with transaction() as db:
        await db.execute(update(models.User).where(models.User.id==uid).values(model="vendor/text"))
    await agents.key_set(uid,"sk-or-v1-"+(str(uid)+"B"*64),FakeRouter())


async def test_concurrent_agent_limit_and_tenant_isolation(dispose):
    await setup_user(101)
    await setup_user(102)
    created=await asyncio.gather(*(agents.create(101,f"Agent {i}") for i in range(7)),return_exceptions=True)
    assert len([a for a in created if isinstance(a,models.Agent)])==5
    assert len([a for a in created if isinstance(a,DomainError) and str(a)=="agent_limit"])==2
    a=created[0]
    with pytest.raises(DomainError,match="not_found"):await agents.add_memory(102,a.id,"fact","foreign")
    router=FakeRouter()
    await agents.add_memory(101,a.id,"fact","Meowland's capital is Whiskerville")
    await chat.send(a.id,"What is Meowland’s capital?",router,uid=101)
    assert "Whiskerville" in router.calls[-1][2][-1]["content"]
    other=await agents.create(102,"Other")
    await chat.send(other.id,"What is Meowland’s capital?",router,uid=102)
    assert "Whiskerville" not in router.calls[-1][2][-1]["content"]
    assert len(router.calls[-1][2])==2
    with pytest.raises(DomainError,match="not_found"): await chat.send(a.id,"wrong user",router,uid=102)
    await chat.send(a.id,"Second message",router,uid=101)
    assert len(router.calls[-1][2])==4


async def test_vector_feedback_and_document_cascade(dispose):
    await setup_user(103)
    a=await agents.create(103,"Retriever")
    v=[1.0]+[0.0]*1535
    doc=await agents.save_document(103,a.id,"n.txt","a"*64,["Semantic test"],[v],"test/embed")
    from tokenai.config import settings
    settings().embedding_model="test/embed"
    try:
        async with transaction() as db:
            rows=await chat.retrieve(db,a.id,"nolexicalmatch",v)
            assert [x.body for x in rows]==["Semantic test"]
        settings().embedding_model=""
        _,mid,_=await chat.send(a.id,"This is a user question",FakeRouter(),uid=103)
        await agents.feedback(103,mid,1)
        assert (await agents.teaching_context(103,a.id,mid))[0]=="This is a user question"
        await agents.delete_document(103,doc.id)
        async with transaction() as db:
            assert (await db.scalar(select(func.count()).select_from(models.Memory).where(models.Memory.agent_id==a.id)))==0
    finally:
        settings().embedding_model=""


async def test_public_immutable_moderated_copy_and_rank(dispose):
    await setup_user(104);await setup_user(105)
    a=await agents.create(104,"Public name")
    with pytest.raises(DomainError,match="premium_required"): await market.publish(104,a.id,"Science",False,[])
    await market.admin_user(999,104,"premium")
    keep=await agents.add_memory(104,a.id,"fact","Shareable fact")
    await agents.add_memory(104,a.id,"preference","PRIVATE INFORMATION")
    v=await market.publish(104,a.id,"Science",False,[keep.id])
    assert not await market.browse(105,"Science")
    await market.admin_review(999,v.id,"approve")
    item=await market.profile(105,v.publication_id)
    assert item[1].snapshot["knowledge"]==[{"kind":"fact","body":"Shareable fact"}]
    with pytest.raises(DBAPIError):
        async with transaction() as db:
            row=await db.get(models.Version,v.id);row.snapshot={"tamper":True}
    b=await market.import_agent(105,v.publication_id)
    assert b.owner_id==105 and b.id!=a.id and b.config["model"] is None
    router=FakeRouter()
    await chat.send(b.id,"Shareable fact?",router,uid=105)
    await market.rate(105,v.publication_id,5)
    assert (await market.profile(105,v.publication_id))[3]==1
    assert (await market.browse(105,sort="rated"))[0][0].id==v.publication_id
    await market.unlist(104,a.id)
    assert not await market.browse(105,"Science")
    assert (await agents.get_agent(105,b.id)).id==b.id


async def test_api_sessions_revocation_budget_and_telegram_separation(dispose,monkeypatch):
    await setup_user(106)
    await market.admin_user(999,106,"premium")
    a=await agents.create(106,"API agent")
    await agents.add_memory(106,a.id,"fact","TOP PRIVATE MEMORY")
    router=FakeRouter();monkeypatch.setattr(api,"router",router)
    await chat.send(a.id,"PRIVATE TELEGRAM TEXT",router,uid=106)
    raw,tok=await agents.issue_token(106,a.id,3,2,30000)
    raw2,tok2=await agents.issue_token(106,a.id,3,2,30000)
    other=await agents.create(106,"Other agent")
    headers={"Authorization":"Bearer "+raw}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app),base_url="http://test") as client:
        path=f"/api/v1/agents/{a.id}"
        assert (await client.get(path,headers=headers)).status_code==200
        assert (await client.get(f"/api/v1/agents/{other.id}",headers=headers)).status_code==401
        first=await client.post(path+"/chat",headers=headers,json={"message":"Any private information?"})
        assert first.status_code==200,first.text
        sid=first.json()["session_id"]
        inp=router.calls[-1][2]
        assert "PRIVATE TELEGRAM" not in str(inp) and "TOP PRIVATE MEMORY" not in str(inp)
        assert (await client.post(path+"/chat",headers={"Authorization":"Bearer "+raw2},json={"message":"test","session_id":sid})).status_code==404
        assert (await client.post(path+"/chat",headers=headers,json={"message":"continue","session_id":sid})).status_code==200
        assert (await client.post(path+"/chat",headers=headers,json={"message":"too many","session_id":sid})).status_code==429
        usage=await client.get(path+"/usage",headers=headers)
        assert usage.status_code==200 and usage.json()["attempts"]==2
        assert (await client.delete(path+"/token",headers=headers)).json()=={"revoked":True}
        assert (await client.get(path,headers=headers)).status_code==401


async def test_aiogram_onboarding_create_teach_chat_and_delete_key_message(dispose,monkeypatch):
    from aiogram import Bot, Dispatcher
    from aiogram.client.session.base import BaseSession
    from aiogram.fsm.storage.memory import MemoryStorage,SimpleEventIsolation
    from aiogram.methods import AnswerCallbackQuery, DeleteMessage, SendChatAction, SendMessage
    from aiogram.types import Update
    from tokenai import bot

    class Session(BaseSession):
        def __init__(self):super().__init__();self.out=[]
        async def close(self):pass
        async def stream_content(self,*a,**k):
            if False:yield b""
        async def make_request(self,bot_ref,method,timeout=None):
            self.out.append(method)
            if isinstance(method,(AnswerCallbackQuery, DeleteMessage, SendChatAction)):return True
            if isinstance(method,SendMessage):
                from aiogram.types import Message
                return Message.model_validate({"message_id":1000+len(self.out),"date":1700000000,
                  "chat":{"id":107,"type":"private"},"text":method.text},context={"bot":bot_ref})
            raise AssertionError(type(method).__name__)

    session=Session()
    dispatcher=Dispatcher(storage=MemoryStorage(),events_isolation=SimpleEventIsolation())
    dispatcher.include_router(bot.r)
    bot_ref=Bot("123456789:FAKE_TEST_TOKEN_WITHOUT_NETWORK",session=session)
    fake=FakeRouter();monkeypatch.setattr(bot,"orouter",fake)
    who={"id":107,"is_bot":False,"first_name":"Demo","language_code":"ru"}
    count=0

    async def inbound(text=None,action=None):
        nonlocal count
        count+=1
        msg={"message_id":count,"date":1700000000,"chat":{"id":107,"type":"private"},"from":who,"text":text or "menu"}
        payload={"update_id":count,"message":msg} if action is None else {
            "update_id":count,"callback_query":{"id":str(count),"from":who,"chat_instance":"test","message":msg,"data":action}}
        await dispatcher.feed_update(bot_ref,Update.model_validate(payload,context={"bot":bot_ref}))

    await inbound("/start")
    await inbound("sk-or-v1-"+"T"*64)
    assert any(isinstance(x,DeleteMessage) for x in session.out)
    await inbound("vendor/text")
    await inbound(action="create")
    await inbound("Кошачий советник")
    a=(await agents.list_agents(107))[0]
    await inbound(action="learn:"+a.id.hex+":fact")
    await inbound("Meowland — страна котов")
    await inbound(action="chat:"+a.id.hex)
    await inbound("Что такое Meowland?")
    assert any(isinstance(x,SendMessage) and x.text=="Simulated by test transport" for x in session.out)
    assert "страна котов" in fake.calls[-1][2][-1]["content"]
    assert all("sk-or-v1-" not in x.text for x in session.out if isinstance(x,SendMessage))
