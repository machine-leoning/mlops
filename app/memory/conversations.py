from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Conversation, Message


class ConversationNotFound(Exception):
    pass


async def create_conversation(session: AsyncSession, namespace: str, user_id: str, tenant_id: str | None,
                              title: str | None = None) -> Conversation:
    conv = Conversation(namespace=namespace, user_id=user_id, tenant_id=tenant_id, title=title)
    session.add(conv)
    await session.commit()
    await session.refresh(conv)
    return conv


async def get_conversation(session: AsyncSession, conversation_id: UUID, namespace: str, user_id: str,
                           for_update: bool = False) -> Conversation:
    q = select(Conversation).where(
        Conversation.id == conversation_id, Conversation.namespace == namespace, Conversation.user_id == user_id
    )
    if for_update:
        q = q.with_for_update()
    conv = await session.scalar(q)
    if conv is None:
        raise ConversationNotFound(str(conversation_id))
    return conv


async def list_conversations(session: AsyncSession, namespace: str, user_id: str, limit: int = 50) -> list[Conversation]:
    rows = await session.scalars(
        select(Conversation).where(Conversation.namespace == namespace, Conversation.user_id == user_id)
        .order_by(Conversation.updated_at.desc()).limit(limit)
    )
    return list(rows.all())


async def get_history(session: AsyncSession, conversation_id: UUID, namespace: str, user_id: str,
                      limit: int = 50) -> list[Message]:
    if not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200")
    await get_conversation(session, conversation_id, namespace, user_id)
    rows = await session.scalars(
        select(Message).where(Message.conversation_id == conversation_id).order_by(Message.seq.desc()).limit(limit)
    )
    return list(reversed(rows.all()))


async def append_completed_turn(session: AsyncSession, conversation_id: UUID, namespace: str, user_id: str,
                                user_text: str, assistant_text: str, request_id: UUID | None) -> tuple[Message, Message]:
    if not user_text.strip() or not assistant_text.strip():
        raise ValueError("both messages of a completed turn must be non-empty")
    conv = await get_conversation(session, conversation_id, namespace, user_id, for_update=True)
    last = await session.scalar(select(func.coalesce(func.max(Message.seq), 0)).where(Message.conversation_id == conv.id))
    u = Message(conversation_id=conv.id, seq=last + 1, role="user", content=user_text, request_id=request_id)
    a = Message(conversation_id=conv.id, seq=last + 2, role="assistant", content=assistant_text, request_id=request_id)
    session.add_all([u, a])
    conv.updated_at = func.now()
    await session.commit()
    return u, a
