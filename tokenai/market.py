from datetime import timedelta
from uuid import UUID

from sqlalchemy import and_, distinct, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from .agents import allowed, create_in, now, owned
from .config import settings
from .db import transaction
from .guard import blocked
from .models import Agent, Audit, Import, Memory, Plan, Publication, Rating, Report, Usage, User, Version
from .security import AgentConfig, DomainError, require_clean

CATEGORIES=("Programming","Education","Business","Science","Entertainment","Writing","Productivity","Languages","Other")
SORTS=("used","downloads","rated","trending","week","month")
SHARE_KINDS={"fact","rule","example"}


async def shareable(uid,aid):
    async with transaction() as db:
        user=await allowed(db,uid);a=await owned(db,uid,aid)
        if not (await db.get(Plan,user.plan)).can_publish:raise DomainError("premium_required")
        rows=await db.scalars(select(Memory).where(Memory.agent_id==aid,Memory.kind.in_(SHARE_KINDS),Memory.enabled.is_(True))
            .order_by(Memory.created_at.desc(),Memory.id).limit(30))
        return a,list(rows)


async def publish(uid,aid,cat,include_instructions,memory_ids):
    if cat not in CATEGORIES or len(memory_ids)>10:raise DomainError("invalid_input")
    async with transaction() as db:
        user=await allowed(db,uid,lock=True);a=await owned(db,uid,aid)
        if not (await db.get(Plan,user.plan)).can_publish:raise DomainError("premium_required")
        cfg=AgentConfig.model_validate(a.config)
        rows=list(await db.scalars(select(Memory).where(Memory.agent_id==aid,Memory.kind.in_(SHARE_KINDS),
                  Memory.enabled.is_(True),Memory.id.in_(memory_ids)).order_by(Memory.created_at,Memory.id)))
        if len(rows)!=len(set(memory_ids)):raise DomainError("not_found")
        # No model, conversation, private documents, private preferences or account metadata.
        copied={"description":cfg.description,"emoji":cfg.emoji}
        if include_instructions:copied["instructions"]=cfg.instructions
        snap={"name":a.name,"config":copied,"knowledge":[{"kind":m.kind,"body":m.body} for m in rows]}
        import json
        blob=require_clean(json.dumps(snap,ensure_ascii=False))
        if len(blob)>12000 or blocked(blob):raise DomainError("safety")
        pub=await db.scalar(select(Publication).where(Publication.agent_id==aid,Publication.creator_id==uid))
        if pub is None:
            from secrets import token_hex
            pub=Publication(agent_id=aid,creator_id=uid,category=cat,creator_label="Creator "+token_hex(3))
            db.add(pub);await db.flush()
        if pub.hidden:raise DomainError("publication_hidden")
        if pub.category!=cat:raise DomainError("category_locked")
        if await db.scalar(select(Version.id).where(Version.publication_id==pub.id,Version.review=="pending")):
            raise DomainError("already_pending")
        last=await db.scalar(select(func.max(Version.number)).where(Version.publication_id==pub.id))
        v=Version(publication_id=pub.id,number=(last or 0)+1,snapshot=snap)
        db.add(v);await db.flush()
        db.add(Audit(actor_id=uid,action="publication_submit",subject=str(v.id)))
        return v


def approved_query():
    latest=select(Version.publication_id,func.max(Version.number).label("number")).where(Version.review=="approved").group_by(Version.publication_id).subquery()
    return (select(Publication,Version).join(latest,latest.c.publication_id==Publication.id)
            .join(Version,and_(Version.publication_id==latest.c.publication_id,Version.number==latest.c.number))
            .join(User,User.id==Publication.creator_id).where(Publication.hidden.is_(False),User.restricted.is_(False)))


async def browse(uid,category=None,sort=None,offset=0):
    async with transaction() as db:
        await allowed(db,uid)
        q=approved_query()
        if category and category in CATEGORIES:q=q.where(Publication.category==category)
        unique=select(func.count(distinct(Usage.owner_id))).where(Usage.publication_id==Publication.id,Usage.state=="ok",Usage.owner_id!=Publication.creator_id)
        if sort in {"week","month","trending"}:
            unique=unique.where(Usage.created_at>=now()-timedelta(days={"week":7,"month":30,"trending":3}[sort]))
        users=unique.correlate(Publication).scalar_subquery()
        imports=select(func.count()).select_from(Import).where(Import.publication_id==Publication.id,Import.user_id!=Publication.creator_id).correlate(Publication).scalar_subquery()
        score=select((func.coalesce(func.sum(Rating.stars),0)+15.0)/(func.count()+5)).where(Rating.publication_id==Publication.id).correlate(Publication).scalar_subquery()
        q=q.order_by(*({"downloads":[imports.desc()],"rated":[score.desc()],"used":[users.desc()],
                       "trending":[users.desc(),imports.desc()],"week":[users.desc()],"month":[users.desc()]}.get(sort,[])),
                     Version.reviewed_at.desc(),Publication.id)
        return list((await db.execute(q.offset(max(0,offset)).limit(7))).all())


async def profile(uid,pid):
    async with transaction() as db:
        await allowed(db,uid)
        row=(await db.execute(approved_query().where(Publication.id==pid))).one_or_none()
        if not row:raise DomainError("not_found")
        p,v=row
        usage=(await db.execute(select(func.count(distinct(Usage.owner_id)),func.count(distinct(Usage.conversation_id))).where(
            Usage.publication_id==pid,Usage.state=="ok",Usage.owner_id!=p.creator_id))).one()
        downloads=await db.scalar(select(func.count()).select_from(Import).where(Import.publication_id==pid,Import.user_id!=p.creator_id))
        rating,n=(await db.execute(select(func.avg(Rating.stars),func.count()).where(Rating.publication_id==pid))).one()
        return p,v,usage,downloads,rating,n


async def import_agent(uid,pid):
    async with transaction() as db:
        user=await allowed(db,uid,lock=True)
        row=(await db.execute(approved_query().where(Publication.id==pid))).one_or_none()
        if not row:raise DomainError("not_found")
        p,v=row
        # Avoid self-import/rating and one repeatedly counted download.
        if p.creator_id==uid:raise DomainError("own_listing")
        if await db.scalar(select(Agent.id).where(Agent.owner_id==uid,Agent.imported_public_id==pid).limit(1)):
            raise DomainError("already_imported")
        a=await create_in(db,user,v.snapshot["name"],AgentConfig.model_validate(v.snapshot["config"]),imported=p.id)
        db.add_all([Memory(agent_id=a.id,kind=x["kind"],body=x["body"]) for x in v.snapshot["knowledge"]])
        await db.execute(insert(Import).values(publication_id=pid,user_id=uid).on_conflict_do_nothing())
        return a


async def rate(uid,pid,stars):
    if not 1<=stars<=5:raise DomainError("invalid_input")
    async with transaction() as db:
        await allowed(db,uid,lock=True)
        row=(await db.execute(approved_query().where(Publication.id==pid))).one_or_none()
        if not row:raise DomainError("not_found")
        p,v=row
        if p.creator_id==uid:raise DomainError("own_listing")
        used=await db.scalar(select(Usage.id).where(Usage.owner_id==uid,Usage.publication_id==pid,Usage.state=="ok").limit(1))
        if not used:raise DomainError("must_use_first")
        await db.execute(insert(Rating).values(publication_id=pid,user_id=uid,stars=stars)
                         .on_conflict_do_update(index_elements=[Rating.publication_id,Rating.user_id],set_={"stars":stars}))


async def report(uid,pid,reason):
    clean=require_clean(reason.strip())
    if not 5<=len(clean)<=350:raise DomainError("invalid_input")
    async with transaction() as db:
        await allowed(db,uid,lock=True)
        if not (await db.execute(approved_query().where(Publication.id==pid))).one_or_none():
            raise DomainError("not_found")
        n=await db.scalar(select(func.count()).select_from(Report).where(Report.reporter_id==uid,Report.created_at>=now()-timedelta(days=1)))
        if n>=8:raise DomainError("rate_limit")
        await db.execute(insert(Report).values(publication_id=pid,reporter_id=uid,reason=clean).on_conflict_do_nothing())


def is_admin(uid):
    return uid in settings().admin_ids


async def admin_find(uid,offset=0):
    if not is_admin(uid):raise DomainError("restricted")
    async with transaction() as db:
        versions=list(await db.scalars(select(Version).where(Version.review=="pending").order_by(Version.created_at,Version.id).offset(max(0,offset)).limit(6)))
        reports=list(await db.scalars(select(Report).where(Report.status=="open").order_by(Report.created_at,Report.id).offset(max(0,offset)).limit(6)))
        return versions,reports


async def admin_review(uid,vid,action):
    if not is_admin(uid):raise DomainError("restricted")
    async with transaction() as db:
        if action in {"approve","reject"}:
            v=await db.scalar(select(Version).where(Version.id==vid).with_for_update())
            if not v or v.review!="pending":raise DomainError("not_found")
            p=await db.get(Publication,v.publication_id)
            if p.hidden:raise DomainError("publication_hidden")
            v.review="approved" if action=="approve" else "rejected";v.reviewed_at=now()
        elif action in {"dismiss","hide"}:
            r=await db.scalar(select(Report).where(Report.id==vid).with_for_update())
            if not r or r.status!="open":raise DomainError("not_found")
            if action=="hide":
                row=await db.get(Publication,r.publication_id)
                row.hidden=True
            r.status="closed"
        else:raise DomainError("invalid_input")
        db.add(Audit(actor_id=uid,action=action,subject=str(vid)))


async def unlist(uid,aid):
    async with transaction() as db:
        await allowed(db,uid,lock=True);await owned(db,uid,aid)
        p=await db.scalar(select(Publication).where(Publication.agent_id==aid,Publication.creator_id==uid).with_for_update())
        if not p:raise DomainError("not_found")
        p.hidden=True
        db.add(Audit(actor_id=uid,action="publication_unlist",subject=str(p.id)))


async def admin_user(uid,target,action):
    if not is_admin(uid) or action not in {"free","premium","restrict","allow"} or target==uid and action=="restrict":
        raise DomainError("restricted")
    async with transaction() as db:
        user=await db.scalar(select(User).where(User.id==target).with_for_update())
        if not user:raise DomainError("not_found")
        if action in {"free","premium"}:user.plan=action
        else:user.restricted=action=="restrict"
        db.add(Audit(actor_id=uid,action=action,subject=str(target)))


async def linkable(uid,aid):
    async with transaction() as db:
        user=await allowed(db,uid);await owned(db,uid,aid)
        if not (await db.get(Plan,user.plan)).can_publish:raise DomainError("premium_required")
        row=(await db.execute(approved_query().where(Publication.agent_id==aid,Publication.creator_id==uid))).one_or_none()
        if not row:raise DomainError("not_found")
        return row[0].id
