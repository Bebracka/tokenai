import asyncio
import io
import json
import logging
import re
import time
from uuid import UUID

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from . import agents, chat, market, ui
from .config import settings
from .db import transaction
from .knowledge import FILE_LIMIT, parse_file
from .models import Credential
from .openrouter import OpenRouter, configure_logging
from .security import AgentConfig, DomainError, KEY, SECRET, crypto, require_clean

r=Router()
r.message.filter(F.chat.type=="private")
r.callback_query.filter(F.message.chat.type=="private")
orouter=OpenRouter()
log=logging.getLogger(__name__)
parse_slots=asyncio.Semaphore(2)
last_upload={}
last_key_check={}


class Flow(StatesGroup):
    text=State()


def t(lang,en,ru):return ui.tr(lang,en,ru)
def u(value):return UUID(hex=value)
def B(lang,en,ru,data):return (t(lang,en,ru),data)


async def tell(msg,body,keys=None):
    if not body:body="—"
    for pos in range(0,len(body),3750):
        await msg.answer(body[pos:pos+3750],reply_markup=keys if pos+3750>=len(body) else None)


async def delete_message(msg):
    try:
        await msg.delete()
        return True
    except TelegramAPIError:
        return False


async def fail(msg,lang,error):
    a,b=ui.ERRORS.get(str(error),ui.ERRORS["generic"])
    await tell(msg,t(lang,a,b))


async def ask(msg,state,lang,mode,body,back="home",**data):
    await state.set_state(Flow.text)
    await state.set_data({"intent":mode,**data})
    await tell(msg,body,ui.cancel(lang,back))


def prefs_message(lang):
    return t(lang,
      "TokenAi is a private AI lab. New agents start with no personal memories or examples. They use a pretrained model; teaching adds retrieval and guidance, not weight training. Each user pays OpenRouter with their own key.",
      "TokenAi — личная лаборатория ИИ. Новый агент не знает твоих фактов и примеров. Модель уже предобучена: обучение здесь добавляет память и подсказки, а не изменяет её веса. Запросы оплачиваются с твоего ключа OpenRouter.")


def key_notice(lang):
    return t(lang,
      "Create a restricted key at https://openrouter.ai/keys and paste it here. Bot chats are not end-to-end encrypted. I try to delete the message immediately; you can also delete it manually if that fails. The key is encrypted at rest. Never paste other secrets.",
      "Создай ключ с лимитом на https://openrouter.ai/keys и вставь сюда. Переписка с ботом не защищена сквозным шифрованием. Бот попробует сразу удалить сообщение; при сбое удали его вручную. Ключ хранится зашифрованным. Другие секреты не присылай.")


@r.message(CommandStart())
async def start(msg:Message,state:FSMContext):
    lang="en"
    try:
        user=await agents.ensure_user(msg.from_user.id,msg.from_user.language_code);lang=user.language
        if user.restricted:raise DomainError("restricted")
        await state.clear()
        cmd=msg.text.split(maxsplit=1)
        if len(cmd)==2 and re.fullmatch(r"p_[0-9a-f]{32}",cmd[1]):
            await show_profile(msg,user,u(cmd[1][2:]));return
        async with transaction() as db:
            cred=await db.get(Credential,user.id)
        await tell(msg,prefs_message(lang)+"\n\n"+(key_notice(lang) if not cred else ""),ui.home(lang))
        if not cred:
            await ask(msg,state,lang,"key",t(lang,"Paste your OpenRouter key or cancel to browse.","Вставь ключ OpenRouter или нажми «Отмена» для просмотра меню."))
        elif not user.model:
            await ask(msg,state,lang,"model",t(lang,"Enter the model ID from https://openrouter.ai/models", "Введи ID модели с https://openrouter.ai/models"))
    except DomainError as exc:await fail(msg,lang,exc)
    except Exception as exc:
        log.error("start failed (%s)",type(exc).__name__);await fail(msg,lang,DomainError("generic"))


@r.message(Command("menu","cancel"))
async def open_menu(msg,state):
    user=await agents.ensure_user(msg.from_user.id,msg.from_user.language_code)
    await state.clear()
    await tell(msg,t(user.language,"Main menu","Главное меню"),ui.home(user.language))


def paginator(lang,back,action,offset,more):
    rows=[]
    if offset:rows.append(B(lang,"Previous","Назад",action+str(max(0,offset-6))))
    if more:rows.append(B(lang,"Next","Далее",action+str(offset+6)))
    return [rows,[B(lang,"Menu","Меню",back)]]


async def agent_card(msg,user,aid):
    a=await agents.get_agent(user.id,aid)
    await tell(msg,(a.config.get("emoji") or "🤖")+" "+a.name+"\n"+a.config.get("description","")+"\n"+
      t(user.language,"Model: ","Модель: ")+(a.config.get("model") or user.model or "—"),ui.sections(user.language,a))


async def show_model_choices(msg,state,lang,aid=None):
    try:
        catalog=await orouter.models()
        ids=sorted(catalog,key=lambda k:(not k.endswith(":free"),len(k),k))[:8]
    except DomainError:
        ids=[]
    back="cfg:"+aid.hex if aid else "settings"
    if ids:
        await tell(msg,"\n".join(f"{i+1}. {v}" for i,v in enumerate(ids)))
    await ask(msg,state,lang,"model",t(lang,"Send a listed number or enter the exact ID from https://openrouter.ai/models",
                                        "Отправь номер из списка или точный ID с https://openrouter.ai/models"),
              back,aid=aid.hex if aid else None,models=ids)


async def show_profile(msg,user,pid):
    p,v,(users,convos),downloads,rating,n=await market.profile(user.id,pid)
    lang=user.language;h=pid.hex
    text=f'{v.snapshot["name"]}\n{v.snapshot["config"].get("description","")}\n\n{ui.CATS.get(p.category,p.category) if lang=="ru" else p.category} · v{v.number} · {(v.reviewed_at or v.created_at).date()}\n'
    text+=t(lang,"Creator: ","Автор: ")+p.creator_label
    text+="\n"+t(lang,"Unique users / conversations / downloads: ","Пользователи / разговоры / скачивания: ")+f"{users} / {convos} / {downloads}"
    text+="\n"+t(lang,"Rating: ","Оценка: ")+(f"{rating:.2f} ({n})" if n else "—")
    await tell(msg,text,ui.kb([B(lang,"Import copy","Импортировать",f"import:{h}"),B(lang,"Report","Пожаловаться",f"report:{h}")],
                             [(str(i),f"rate:{h}:{i}") for i in range(1,6)],[B(lang,"Marketplace","Маркетплейс","market")]))


async def show_publish(msg,state,user,aid,cat,include=False,selected=None):
    a,rows=await market.shareable(user.id,aid)
    lang=user.language;h=aid.hex;selected=set(selected or [])
    await state.set_data({"intent":"publish","aid":h,"category":cat,"include":include,"selected":list(selected)})
    await state.set_state(Flow.text)
    keys=[[B(lang,("✓ " if include else "○ ")+"System instructions",("✓ " if include else "○ ")+"Системные инструкции","pu:ins")]]
    keys.extend([[(("✓ " if m.id.hex in selected else "○ ")+m.body.replace("\n"," ")[:45],"pu:m:"+m.id.hex)] for m in rows])
    keys.append([B(lang,"Submit for moderation","На модерацию","pu:send"),B(lang,"Cancel","Отмена","agent:"+h)])
    await tell(msg,t(lang,
      f"Publishing exposes the name, description, emoji and only the checked items below. Review every item. Selected knowledge: {len(selected)}/10. No private chats, files or keys are included.",
      f"В публикацию попадут имя, описание, эмодзи и только отмеченные элементы. Проверь, что они не содержат личных данных. Выбрано: {len(selected)}/10. Чаты, файлы и ключи не включаются."),ui.kb(*keys))


async def chat_answer(msg,state,user,aid,text,*,suggest=True):
    lang=user.language
    try:await msg.bot.send_chat_action(msg.chat.id,"typing")
    except TelegramAPIError:pass
    _,mid,response=await chat.send(aid,text,orouter,uid=user.id)
    await tell(msg,response.text,ui.response(lang,aid,mid))
    if suggest:
        cfg=AgentConfig.model_validate((await agents.get_agent(user.id,aid)).config)
        candidate=chat.candidate_for(cfg,text)
        if candidate:
            try:
                m=await agents.add_memory(user.id,aid,"fact",candidate,candidate=True)
                await tell(msg,t(lang,"Save this proposed memory?","Сохранить эту запись в памяти?")+"\n"+m.body,
                 ui.kb([B(lang,"Approve","Одобрить","mm:approve:"+m.id.hex),B(lang,"Reject","Отклонить","mm:delete:"+m.id.hex)]))
            except DomainError:pass


@r.callback_query(F.data)
async def on_callback(q:CallbackQuery,state:FSMContext):
    msg=q.message
    if not isinstance(msg,Message) or msg.chat.type!="private":return
    try:await q.answer()
    except TelegramAPIError:pass
    user=await agents.ensure_user(q.from_user.id,q.from_user.language_code)
    lang=user.language
    try:
        if user.restricted:raise DomainError("restricted")
        parts=q.data.split(":");action=parts[0];uid=user.id
        if action in {"home","settings","create","agents","agent","api","market","board","help","premium","continue"}:
            await state.clear()
        if action=="home":
            await tell(msg,t(lang,"Main menu","Главное меню"),ui.home(lang))
        elif action=="settings":
            async with transaction() as db:has=await db.get(Credential,uid) is not None
            await tell(msg,t(lang,"Key: ","Ключ: ")+("✓" if has else "—")+"\n"+t(lang,"Default model: ","Модель по умолчанию: ")+(user.model or "—"),ui.kb(
              [B(lang,"Add / replace key","Добавить / заменить ключ","key"),B(lang,"Remove key","Удалить ключ","ask:key")],
              [B(lang,"Default model","Модель","model"),("English","lang:en"),("Русский","lang:ru")],[B(lang,"Menu","Меню","home")]))
        elif action=="lang":
            await agents.set_language(uid,parts[1]);await tell(msg,t(parts[1],"Language saved.","Язык изменён."),ui.home(parts[1]))
        elif action=="key":await ask(msg,state,lang,"key",key_notice(lang),"settings")
        elif action=="model":await show_model_choices(msg,state,lang)
        elif action=="create":
            await ask(msg,state,lang,"create",t(lang,"Name your new AI (1–60 characters). Other settings are optional.","Назови своего ИИ (1–60 знаков). Остальные параметры можно настроить позже."))
        elif action=="agents":
            offset=int(parts[1]);rows=await agents.list_agents(uid,offset)
            buttons=[[(a.config.get("emoji","🤖")+" "+a.name,"agent:"+a.id.hex)] for a in rows[:6]]
            await tell(msg,t(lang,"My AI agents","Мои агенты"),ui.kb(*buttons,*paginator(lang,"home","agents:",offset,len(rows)>6)))
        elif action=="agent":await agent_card(msg,user,u(parts[1]))
        elif action in {"chat","continue"}:
            a=await agents.get_agent(uid,u(parts[1]) if action=="chat" else None,activate=True)
            await ask(msg,state,lang,"chat",t(lang,"Chat with ","Чат с ")+a.name+". "+t(lang,"Send a message.","Отправь сообщение."),"agent:"+a.id.hex,aid=a.id.hex)
        elif action=="cfg":
            a=await agents.get_agent(uid,u(parts[1]));h=a.id.hex
            buttons=[[(t(lang,*label),"edit:"+h+":"+k)] for k,label in ui.FIELDS.items()]
            buttons+= [[(t(lang,"Retrieval","Поиск по памяти")+(" ✓" if a.config.get("memory") else " ○"),f"toggle:{h}:memory"),
                        (t(lang,"Memory suggestions","Предложения памяти")+(" ✓" if a.config.get("suggest_memory") else " ○"),f"toggle:{h}:suggest_memory")]]
            summary="\n".join(t(lang,*ui.FIELDS[k])+": "+str(a.config.get(k) or "—")[:400] for k in ui.FIELDS if k!="name")
            await tell(msg,a.name+"\n"+summary,ui.kb(*buttons,[B(lang,"Back","Назад","agent:"+h)]))
        elif action=="toggle":
            aid=u(parts[1]);a=await agents.get_agent(uid,aid)
            if parts[2] not in {"memory","suggest_memory"}:raise DomainError("invalid_input")
            await agents.edit_agent(uid,aid,parts[2],not a.config.get(parts[2],False))
            await agent_card(msg,user,aid)
        elif action=="edit":
            aid=u(parts[1]);await agents.get_agent(uid,aid);field=parts[2]
            if field=="model":await show_model_choices(msg,state,lang,aid)
            else:await ask(msg,state,lang,"edit",t(lang,"Send: ","Введи: ")+t(lang,*ui.FIELDS[field])+t(lang,". Use - to clear optional text.",". Отправь «-», чтобы очистить необязательный текст."),
                           "cfg:"+aid.hex,aid=aid.hex,field=field)
        elif action=="stats":
            a,s=await agents.stats(uid,u(parts[1]))
            legend={"messages":("Messages","Сообщения"),"memories":("Memories","Память"),"documents":("Documents","Документы"),"examples":("Examples","Примеры")}
            body="\n".join(t(lang,*legend[k])+": "+str(v) for k,v in s.items() if k in legend)
            body+=t(lang,"\nCreated: ","\nСоздан: ")+str(a.created_at.date())+t(lang,"\nLast interaction: ","\nПоследний разговор: ")+str(a.last_interaction or "—")
            body+="\n"+"\n".join(f'{v["model"]}: {v["requests"]} req · {v["tokens"] if v["tokens"] is not None else "?"} tokens' for v in s["usage"])
            await tell(msg,body,ui.cancel(lang,"agent:"+a.id.hex))
        elif action=="dup":
            a=await agents.duplicate(uid,u(parts[1]));await agent_card(msg,user,a.id)
        elif action=="export":
            a=u(parts[1]);p=await agents.export_agent(uid,a)
            await msg.answer_document(BufferedInputFile(json.dumps(p,ensure_ascii=False,indent=2).encode(),filename="tokenai-agent.json"),
                                      caption=t(lang,"Private export: settings and knowledge, no credentials or chat history.","Личный экспорт настроек и знаний, без ключей и переписки."))
        elif action=="ask":
            op=parts[1];ident=(":"+parts[2]) if len(parts)>2 else ""
            labels={"reset":("Delete all knowledge, memory and chat history for this agent?","Удалить всю память, знания и историю чатов агента?"),
                "delete":("Permanently delete this private agent? Approved public versions persist unless separately unlisted.","Удалить личного агента? Одобренные публичные версии останутся, пока ты их не снимешь."),
                "key":("Delete your OpenRouter key? Model requests will stop.","Удалить ключ OpenRouter? Запросы остановятся."),
                "memory":("Delete this memory?","Удалить запись?"),"doc":("Delete this document and its chunks?","Удалить документ и его фрагменты?"),
                "unlist":("Unlist all versions? Existing imported copies remain.","Снять все версии с витрины? Уже импортированные копии останутся.") }
            if op=="key":back="settings"
            elif op=="memory":back="mm:view"+ident
            elif op=="doc":back="home"
            else:back="agent"+ident
            await tell(msg,t(lang,*labels[op]),ui.kb([B(lang,"Confirm","Подтвердить","yes:"+op+ident),B(lang,"Cancel","Отмена",back)]))
        elif action=="yes":
            op=parts[1];i=u(parts[2]) if len(parts)>2 else None
            if op=="key":await agents.key_delete(uid)
            elif op in {"reset","delete"}:await agents.destructive(uid,i,op)
            elif op=="memory":await agents.memory_action(uid,i,"delete")
            elif op=="doc":await agents.delete_document(uid,i)
            elif op=="unlist":await market.unlist(uid,i)
            else:raise DomainError("invalid_input")
            await state.clear();await tell(msg,t(lang,"Done.","Готово."),ui.home(lang))
        elif action=="teach":
            a=await agents.get_agent(uid,u(parts[1]));h=a.id.hex
            await tell(msg,t(lang,"Choose what to teach. Explicit entries persist; chats are not copied automatically.","Выбери, чему научить агента. Записи сохраняются; обычная переписка не копируется в память."),
              ui.kb(*[[(t(lang,*ui.KINDS[k]),f"learn:{h}:{k}")] for k in sorted(agents.KINDS)],
                   [B(lang,"Upload document","Загрузить документ","file:"+h),B(lang,"Back","Назад","agent:"+h)]))
        elif action in {"learn","file"}:
            aid=u(parts[1]);await agents.get_agent(uid,aid)
            await ask(msg,state,lang,action,
                t(lang,"Send one TXT, PDF, Markdown or JSON file (max 1 MB).","Пришли один TXT, PDF, Markdown или JSON до 1 МБ.") if action=="file" else
                t(lang,"Send the knowledge or an example. For Q&A, include both question and answer.","Напиши факт, правило или пример. Для вопроса и ответа пришли оба."),
                "teach:"+aid.hex,aid=aid.hex,kind=parts[2] if len(parts)>2 else None)
        elif action in {"mem","docs"}:
            aid=u(parts[1]);await agents.get_agent(uid,aid);off=int(parts[2])
            rows=await (agents.memories(uid,aid,off) if action=="mem" else agents.documents(uid,aid,off))
            keys=[[((m.body if action=="mem" else m.filename)[:43],("mm:view:" if action=="mem" else "ask:doc:")+m.id.hex)] for m in rows[:6]]
            if action=="docs":keys.append([B(lang,"Upload","Загрузить","file:"+aid.hex)])
            await tell(msg,t(lang,"Stored entries","Сохранённые записи") if rows else t(lang,"Nothing here yet.","Здесь пока пусто."),
                        ui.kb(*keys,*paginator(lang,"agent:"+aid.hex,action+":"+aid.hex+":",off,len(rows)>6)))
        elif action=="mm":
            op=parts[1];mid=u(parts[2]);m=await agents.memory_action(uid,mid,"view")
            if op=="edit":
                await ask(msg,state,lang,"memory_edit",t(lang,"Send revised memory text.","Пришли исправленный текст."),"mm:view:"+mid.hex,mid=mid.hex)
            else:
                if op!="view":m=await agents.memory_action(uid,mid,op)
                if op=="delete":
                    await agent_card(msg,user,m.agent_id)
                else:
                    actions=([B(lang,"Approve","Одобрить","mm:approve:"+mid.hex),B(lang,"Reject","Отклонить","mm:delete:"+mid.hex)] if m.kind=="candidate" else
                         [B(lang,"Disable" if m.enabled else "Enable","Выключить" if m.enabled else "Включить","mm:toggle:"+mid.hex),B(lang,"Edit","Изменить","mm:edit:"+mid.hex),
                          B(lang,"Delete","Удалить","ask:memory:"+mid.hex)])
                    await tell(msg,t(lang,*ui.KINDS.get(m.kind,(m.kind,m.kind)))+"\n"+m.body,ui.kb(actions,[B(lang,"Back","Назад","mem:"+m.agent_id.hex+":0")]))
        elif action=="vote":
            await agents.feedback(uid,int(parts[2]),int(parts[1]));await tell(msg,t(lang,"Feedback recorded.","Оценка записана."))
        elif action in {"correct","remember","redo"}:
            aid=u(parts[1]);mid=int(parts[2]);question,answer=await agents.teaching_context(uid,aid,mid)
            if action=="redo":await chat_answer(msg,state,user,aid,question,suggest=False)
            elif action=="remember":
                await ask(msg,state,lang,"remember",t(lang,"Save this exchange as an example? Send YES to save, or cancel.","Запомнить этот обмен как пример? Отправь ДА или нажми «Отмена»."),
                          "agent:"+aid.hex,aid=aid.hex,question=question,answer=answer)
            else:
                await ask(msg,state,lang,"correct",t(lang,"Send the correct answer to teach this agent.","Напиши правильный ответ для этого агента."),
                          "agent:"+aid.hex,aid=aid.hex,question=question)
        elif action=="market":
            await tell(msg,t(lang,"Marketplace categories","Категории маркетплейса"),ui.kb(
                      *[[(ui.CATS[c] if lang=="ru" else c,f"browse:c{i}:0")] for i,c in enumerate(market.CATEGORIES)],
                      [B(lang,"All","Все","browse:all:0"),B(lang,"Menu","Меню","home")]))
        elif action=="board":
            names=[("Most used","По пользователям"),("Most downloaded","По скачиваниям"),("Highest rated","По оценкам"),("Trending · 3 days","В тренде · 3 дня"),
                   ("Popular this week","За 7 дней"),("Popular this month","За 30 дней")]
            await tell(msg,t(lang,"Leaderboard","Рейтинг"),ui.kb(*[[B(lang,*name,"browse:"+s+":0")] for name,s in zip(names,market.SORTS,strict=True)],[B(lang,"Menu","Меню","home")]))
        elif action=="browse":
            scope,off=parts[1],int(parts[2]);cat=market.CATEGORIES[int(scope[1:])] if scope.startswith("c") else None
            rows=await market.browse(uid,cat,scope if scope in market.SORTS else None,off)
            await tell(msg,t(lang,"Approved agents","Одобренные агенты") if rows else t(lang,"No approved listings yet.","Одобренных публикаций пока нет."),
              ui.kb(*[[(v.snapshot["name"],"profile:"+p.id.hex)] for p,v in rows[:6]],*paginator(lang,"market",f"browse:{scope}:",off,len(rows)>6)))
        elif action=="profile":await show_profile(msg,user,u(parts[1]))
        elif action=="import":
            a=await market.import_agent(uid,u(parts[1]));await agent_card(msg,user,a.id)
        elif action=="rate":
            await market.rate(uid,u(parts[1]),int(parts[2]));await tell(msg,t(lang,"Rating saved.","Оценка сохранена."))
        elif action=="report":
            await ask(msg,state,lang,"report",t(lang,"Describe the issue in 5–350 characters.","Опиши проблему: от 5 до 350 знаков."),"profile:"+parts[1],pid=parts[1])
        elif action=="publish":
            a,_=await market.shareable(uid,u(parts[1]));h=a.id.hex
            await tell(msg,t(lang,"Choose a publication category","Выбери категорию публикации"),
             ui.kb(*[[(ui.CATS[c] if lang=="ru" else c,f"pc:{h}:{i}")] for i,c in enumerate(market.CATEGORIES)],
                  [B(lang,"Get share link","Ссылка для друзей","share:"+h),B(lang,"Unlist","Снять с витрины","ask:unlist:"+h)],
                  [B(lang,"Back","Назад","agent:"+h)]))
        elif action=="share":
            pid=await market.linkable(uid,u(parts[1]));me=await msg.bot.me()
            await tell(msg,t(lang,"Approved public listing:","Ссылка на одобренную публикацию:")+"\nhttps://t.me/"+me.username+"?start=p_"+pid.hex)
        elif action=="pc":
            await show_publish(msg,state,user,u(parts[1]),market.CATEGORIES[int(parts[2])])
        elif action=="pu":
            p=await state.get_data()
            if p.get("intent")!="publish":raise DomainError("not_found")
            selected=set(p["selected"]);include=p["include"];aid=u(p["aid"])
            if parts[1]=="ins":include=not include
            elif parts[1]=="m":
                if parts[2] in selected:selected.remove(parts[2])
                elif len(selected)<10:selected.add(parts[2])
                else:raise DomainError("invalid_input")
            elif parts[1]=="send":
                await market.publish(uid,aid,p["category"],include,[u(i) for i in selected]);await state.clear()
                await tell(msg,t(lang,"Version submitted. It is not public until approved.","Версия отправлена. Она появится у других только после одобрения."),ui.cancel(lang,"agent:"+aid.hex));return
            await show_publish(msg,state,user,aid,p["category"],include,selected)
        elif action=="api":
            a=await agents.get_agent(uid);h=a.id.hex
            await tell(msg,t(lang,"API tokens are agent-scoped, expire after 30 days, and use your own OpenRouter credits. Set the active agent by opening its chat.",
                                    "API-токен работает только с выбранным агентом, действует 30 дней и расходует твои средства OpenRouter. Выбери агента, открыв его чат."),
               ui.kb([B(lang,"Create token","Создать токен","token:"+h),B(lang,"Revoke tokens","Отозвать токен","tokens:"+h)],[B(lang,"Menu","Меню","home")]))
        elif action=="token":
            await agents.get_agent(uid,u(parts[1]))
            await ask(msg,state,lang,"token",t(lang,"Enter: requests/minute, requests/day, USD/day (e.g. 3 30 0.25). Tokens are shown once.",
                            "Введи: запросов/минуту, запросов/сутки, USD/сутки (например, 3 30 0.25). Токен показывается один раз."),"api",aid=parts[1])
        elif action=="tokens":
            tokens=await agents.tokens(uid,u(parts[1]))
            await tell(msg,t(lang,"Active tokens (tap to revoke)","Активные токены (нажми для отзыва)"),
             ui.kb(*[[(str(x.id)[:8]+" · "+str(x.expires_at.date()),"revoke:"+x.id.hex)] for x in tokens],[B(lang,"Back","Назад","api")]))
        elif action=="revoke":
            await tell(msg,t(lang,"Revoke this access token?","Отозвать этот токен доступа?"),
               ui.kb([B(lang,"Confirm","Подтвердить","revokeyes:"+parts[1]),B(lang,"Cancel","Отмена","api")]))
        elif action=="revokeyes":
            a=await agents.revoke_token(uid,u(parts[1]));await tell(msg,t(lang,"Token revoked.","Токен отозван."),ui.cancel(lang,"tokens:"+a.hex))
        elif action=="premium":
            await tell(msg,t(lang,"Free: 5 agents, teaching and imports. Premium: 25 agents, publishing and API. No payments: an administrator assigns the tier.",
                                  "Бесплатно: 5 агентов, память, обучение и импорт. Premium: 25 агентов, публикации и API. Оплаты нет: тариф назначает администратор."),ui.home(lang))
        elif action=="help":
            await tell(msg,prefs_message(lang)+"\n\n"+t(lang,
               "Use Teach for persistent knowledge. Recent dialogue and a short extractive summary provide context. Optional semantic indexing may consume OpenRouter credits. Do not send secrets. /menu returns to the menu.",
               "Постоянные знания добавляются через «Обучить». Для контекста используются последние реплики и краткая подборка прошлых сообщений. Опциональный смысловой поиск может расходовать кредиты OpenRouter. Не присылай секреты. /menu возвращает в меню."),ui.home(lang))
        elif action=="review":
            await market.admin_review(uid,u(parts[2]),parts[1]);await admin_panel(msg,uid,0)
        elif action=="adminq":
            await admin_panel(msg,uid,int(parts[1]))
    except DomainError as exc:await fail(msg,lang,exc)
    except Exception as exc:
        log.error("callback failed (%s)",type(exc).__name__);await fail(msg,lang,DomainError("generic"))

class BoundedBytes(io.BytesIO):
    def write(self, data):
        if self.tell()+len(data)>FILE_LIMIT:raise DomainError("document_large")
        return super().write(data)


async def embed_for(uid,texts):
    if not settings().embedding_model:return [None for _ in texts]
    try:
        async with transaction() as db:
            key=await agents.spend_key(db,uid)
        return await orouter.embed(key,texts)
    except DomainError:
        return [None for _ in texts]


async def index_memory(uid,m):
    vectors=await embed_for(uid,[m.body])
    if vectors[0] is not None:
        from sqlalchemy import update
        from .models import Agent, Memory
        async with transaction() as db:
            from sqlalchemy import select
            await db.execute(update(Memory).where(Memory.id==m.id,Memory.body==m.body,Memory.enabled.is_(True),
                Memory.agent_id.in_(select(Agent.id).where(Agent.owner_id==uid))).values(
                embedding=vectors[0],embedding_model=settings().embedding_model))


@r.message(Command("admin"))
async def admin_entry(msg):
    uid=msg.from_user.id
    if not market.is_admin(uid):return
    try:
        fields=msg.text.split()
        if len(fields)==3:
            await market.admin_user(uid,int(fields[2]),fields[1]);await tell(msg,"Updated.")
        else:await admin_panel(msg,uid,0)
    except (DomainError,ValueError) as exc:await fail(msg,"en",exc)


async def admin_panel(msg,uid,offset):
    versions,reports=await market.admin_find(uid,offset)
    await tell(msg,"Moderation queue\nUse /admin premium|free|restrict|allow TELEGRAM_USER_ID to update an account.",
               ui.kb([("Previous",f"adminq:{max(0,offset-6)}"),("Next",f"adminq:{offset+6}")]))
    for v in versions:
        await tell(msg,"Pending v"+str(v.number)+"\n"+json.dumps(v.snapshot,ensure_ascii=False,indent=2),
                    ui.kb([("Approve publicly","review:approve:"+v.id.hex),("Reject","review:reject:"+v.id.hex)]))
    for report in reports:
        await tell(msg,"Report "+report.publication_id.hex+"\n"+report.reason,
                    ui.kb([("Hide listing","review:hide:"+report.id.hex),("Dismiss","review:dismiss:"+report.id.hex)]))


@r.message(Flow.text, F.document)
async def document_msg(msg:Message,state:FSMContext):
    user=await agents.ensure_user(msg.from_user.id,msg.from_user.language_code);lang=user.language
    data=await state.get_data()
    if data.get("intent")!="file":
        await tell(msg,t(lang,"Open Teach → Upload document first.","Сначала открой «Обучить → Загрузить документ»."));return
    progress=None
    try:
        aid=u(data["aid"]);await agents.get_agent(user.id,aid)
        d=msg.document
        if d.file_size is None or d.file_size>FILE_LIMIT:raise DomainError("document_large")
        moment=time.monotonic()
        if len(last_upload)>=1024:
            for k,v in list(last_upload.items()):
                if moment-v>60:del last_upload[k]
            if len(last_upload)>=1024:raise DomainError("rate_limit")
        if moment-last_upload.get(user.id,-60)<8 or parse_slots.locked():raise DomainError("rate_limit")
        last_upload[user.id]=moment
        async with parse_slots:
            progress=await msg.answer(t(lang,"Downloading document…","Загружаю документ…"))
            destination=BoundedBytes()
            await msg.bot.download(d,destination=destination,timeout=12,seek=False)
            await progress.edit_text(t(lang,"Extracting text…","Извлекаю текст…"))
            name,digest,chunks=await parse_file(d.file_name or "file",destination.getvalue())
            if settings().embedding_model:
                await progress.edit_text(t(lang,"Indexing extracted text…","Индексирую извлечённый текст…"))
            vectors=await embed_for(user.id,chunks)
            await agents.save_document(user.id,aid,name,digest,chunks,vectors,settings().embedding_model)
        await state.clear()
        await progress.edit_text(t(lang,f"Saved {len(chunks)} chunks · {sum(v is not None for v in vectors)} semantic vectors.",
                                      f"Сохранено фрагментов: {len(chunks)}. Векторов для смыслового поиска: {sum(v is not None for v in vectors)}."),
                                  reply_markup=ui.cancel(lang,"agent:"+aid.hex))
    except DomainError as exc:
        if progress:await delete_message(progress)
        await fail(msg,lang,exc)
    except Exception as exc:
        log.error("document failed (%s)",type(exc).__name__)
        if progress:await delete_message(progress)
        await fail(msg,lang,DomainError("generic"))


@r.message(F.text)
async def on_text(msg:Message,state:FSMContext):
    raw=msg.text.strip()
    data=await state.get_data();intent=data.get("intent")
    # Attempt deletion before network and database work. Do not echo any original input.
    secret=bool(SECRET.search(raw))
    removed=await delete_message(msg) if secret or intent=="key" and KEY.fullmatch(raw) else True
    lang="en"
    try:
        user=await agents.ensure_user(msg.from_user.id,msg.from_user.language_code);lang=user.language;uid=user.id
        if not removed:
            await tell(msg,t(lang,"I couldn't delete that message. Delete it manually; rotate the key if exposed.",
                                   "Не удалось удалить сообщение. Удали его вручную; если ключ раскрыт, перевыпусти его."))
        if user.restricted:raise DomainError("restricted")
        if intent=="key":
            # Never keep the API key in FSM or in a conversational record.
            elapsed=time.monotonic()
            if len(last_key_check)>=1024:
                for key,then in list(last_key_check.items()):
                    if elapsed-then>60:del last_key_check[key]
                if len(last_key_check)>=1024 and uid not in last_key_check:raise DomainError("rate_limit")
            if elapsed-last_key_check.get(uid,-60)<5:raise DomainError("rate_limit")
            last_key_check[uid]=elapsed
            await agents.key_set(uid,raw,orouter)
            await state.clear()
            await tell(msg,t(lang,"OpenRouter key validated and encrypted.","Ключ OpenRouter проверен и сохранён зашифрованным."))
            if not user.model:await show_model_choices(msg,state,lang)
            else:await tell(msg,t(lang,"Main menu","Главное меню"),ui.home(lang))
            return
        if secret:raise DomainError("secret_input")
        aid=u(data["aid"]) if data.get("aid") else None
        if intent=="chat":
            await chat_answer(msg,state,user,aid,raw);return
        if intent=="create":
            a=await agents.create(uid,raw);await state.clear();await agent_card(msg,user,a.id);return
        if intent=="model":
            mids=data.get("models",[])
            value=mids[int(raw)-1] if raw.isascii() and raw.isdigit() and len(raw)<3 and 1<=int(raw)<=len(mids) else raw
            await agents.set_model(uid,value,orouter,aid)
        elif intent=="edit":
            field=data["field"]
            try:
                value=float(raw.replace(",",".")) if field=="creativity" else int(raw) if field=="response_tokens" else ("" if raw=="-" and field!="name" else raw)
            except ValueError:raise DomainError("invalid_input") from None
            await agents.edit_agent(uid,aid,field,value)
        elif intent in {"learn","correct","remember"}:
            if intent=="learn":kind=data["kind"];body=raw
            elif intent=="correct":
                kind="correction";body=json.dumps({"question":data["question"][:1400],"correct_answer":raw[:2600]},ensure_ascii=False)
            else:
                if raw.upper() not in {"ДА","YES"}:raise DomainError("invalid_input")
                kind="example";body=json.dumps({"question":data["question"][:1400],"answer":data["answer"][:2600]},ensure_ascii=False)
            m=await agents.add_memory(uid,aid,kind,body)
            await index_memory(uid,m)
        elif intent=="memory_edit":
            m=await agents.memory_action(uid,u(data["mid"]),"edit",raw);aid=m.agent_id
            await index_memory(uid,m)
        elif intent=="report":
            await market.report(uid,u(data["pid"]),raw)
        elif intent=="token":
            from decimal import Decimal, InvalidOperation
            try:
                a,b,c=raw.split();rate,day=int(a),int(b);value=Decimal(c)
                if not value.is_finite() or not Decimal("0.001")<=value<=20:raise ValueError
                budget=int(value*1_000_000)
            except (ValueError,InvalidOperation,OverflowError):raise DomainError("invalid_input") from None
            token,row=await agents.issue_token(uid,aid,rate,day,budget)
            await state.clear()
            await tell(msg,t(lang,"Copy this API token now; it won't be shown again. Delete this message once saved.","Скопируй API-токен: повторно он не отобразится. После сохранения удали сообщение.")
                       +"\n\n"+token+"\n\nAgent ID: "+str(row.agent_id)+"\nUTC expiry: "+row.expires_at.isoformat(),
                       ui.cancel(lang,"api"))
            return
        elif intent=="file":
            await tell(msg,t(lang,"Attach a file instead of sending text.","Прикрепи файл вместо сообщения."));return
        elif intent=="publish":
            await tell(msg,t(lang,"Use the publication buttons to choose precisely what to share.","Выбери кнопками, чем поделиться."));return
        else:
            await tell(msg,t(lang,"Open an agent chat or choose an action.","Открой чат агента или выбери действие."),ui.home(lang));return
        await state.clear()
        await tell(msg,t(lang,"Saved.","Сохранено."),ui.cancel(lang,"agent:"+aid.hex) if aid else ui.home(lang))
    except DomainError as exc:await fail(msg,lang,exc)
    except Exception as exc:
        log.error("text operation failed (%s)",type(exc).__name__);await fail(msg,lang,DomainError("generic"))


async def run():
    config=settings()
    crypto()  # Fail startup before handling updates if the encryption keys are invalid.
    if not config.telegram_token.get_secret_value():raise RuntimeError("TELEGRAM_TOKEN is required")
    dispatcher=Dispatcher(storage=MemoryStorage(),events_isolation=SimpleEventIsolation())
    dispatcher.include_router(r)
    bot=Bot(config.telegram_token.get_secret_value())
    await dispatcher.start_polling(bot,allowed_updates=dispatcher.resolve_used_update_types())


if __name__=="__main__":
    configure_logging()
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        log.critical("Bot startup stopped (%s). Check environment variables and service connectivity.",type(exc).__name__)
        raise SystemExit(1) from None
