from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "a7c3e1f2b9d0"
down_revision: Union[str, Sequence[str], None] = "81af8805d93f"
branch_labels = None
depends_on = None


def _ts(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=nullable)


def upgrade() -> None:
    op.add_column("conversations", sa.Column("namespace", sa.String(64), server_default="default", nullable=False))
    op.add_column("conversations", sa.Column("tenant_id", sa.String(100), nullable=True))
    op.add_column("conversations", sa.Column("title", sa.String(200), nullable=True))

    op.add_column("messages", sa.Column("seq", sa.Integer(), nullable=True))
    op.add_column("messages", sa.Column("request_id", pg.UUID(as_uuid=True), nullable=True))
    op.execute(
        """
        UPDATE messages m SET seq = s.rn FROM (
            SELECT id, row_number() OVER (
                PARTITION BY conversation_id
                ORDER BY created_at, CASE role WHEN 'user' THEN 0 ELSE 1 END, id) AS rn
            FROM messages) s
        WHERE m.id = s.id
        """
    )
    op.alter_column("messages", "seq", nullable=False)
    op.create_unique_constraint("uq_messages_conversation_seq", "messages", ["conversation_id", "seq"])

    op.add_column("user_memories", sa.Column("namespace", sa.String(64), server_default="default", nullable=False))
    op.add_column("user_memories", sa.Column("source", sa.String(32), server_default="api", nullable=False))
    op.add_column("user_memories", sa.Column("indexed_version", sa.Integer(), nullable=True))
    op.drop_constraint("uq_user_memory_user_key", "user_memories", type_="unique")
    op.alter_column("user_memories", "memory_key", type_=sa.String(64))
    op.create_unique_constraint(
        "uq_user_memory_ns_user_key", "user_memories", ["namespace", "user_id", "memory_key"]
    )

    op.drop_index("ix_requests_conversation_id", table_name="requests")
    op.drop_table("requests")

    op.create_table(
        "agent_requests",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("namespace", sa.String(64), server_default="default", nullable=False),
        sa.Column(
            "conversation_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("tenant_id", sa.String(100)),
        sa.Column("idempotency_key", sa.String(200)),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("input_text", sa.Text(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("stop_reason", sa.String(64)),
        sa.Column("error", sa.Text()),
        sa.Column("config_name", sa.String(64), nullable=False),
        sa.Column("config_version", sa.String(64), nullable=False),
        sa.Column("prompt_version", sa.String(64), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("index_version", sa.String(64)),
        sa.Column("manifest", pg.JSONB()),
        sa.Column("answer_text", sa.Text()),
        sa.Column("answer_is_partial", sa.Boolean(), nullable=False),
        sa.Column("sources", pg.JSONB()),
        sa.Column("llm_calls", sa.Integer(), nullable=False),
        sa.Column("llm_retries", sa.Integer(), nullable=False),
        sa.Column("tool_calls", sa.Integer(), nullable=False),
        sa.Column("tokens_in", sa.Integer(), nullable=False),
        sa.Column("tokens_out", sa.Integer(), nullable=False),
        sa.Column("tokens_estimated", sa.Boolean(), nullable=False),
        sa.Column("cost_usd", sa.Float()),
        sa.Column("cost_note", sa.String(200)),
        sa.Column("queue_ms", sa.Float()),
        sa.Column("ttft_ms", sa.Float()),
        sa.Column("duration_ms", sa.Float()),
        sa.Column("trace_id", sa.String(32)),
        _ts("started_at"),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint(
            "namespace", "user_id", "conversation_id", "idempotency_key", "attempt", name="uq_agent_request_idem"
        ),
    )
    op.create_index("ix_agent_requests_conversation_id", "agent_requests", ["conversation_id"])
    op.create_index(
        "uq_agent_request_running_per_conversation",
        "agent_requests",
        ["conversation_id"],
        unique=True,
        postgresql_where=sa.text("status = 'running'"),
    )

    op.create_table(
        "tool_calls",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "request_id", pg.UUID(as_uuid=True), sa.ForeignKey("agent_requests.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("initiator", sa.String(16), nullable=False),
        sa.Column("arguments", pg.JSONB()),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("error_code", sa.String(64)),
        sa.Column("result", pg.JSONB()),
        sa.Column("duration_ms", sa.Float()),
        _ts("created_at"),
    )
    op.create_index("ix_tool_calls_request_id", "tool_calls", ["request_id"])

    op.create_table(
        "llm_calls",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "request_id", pg.UUID(as_uuid=True), sa.ForeignKey("agent_requests.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("prompt_version", sa.String(64), nullable=False),
        sa.Column("params", pg.JSONB()),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("finish_reason", sa.String(32)),
        sa.Column("tokens_in", sa.Integer()),
        sa.Column("tokens_out", sa.Integer()),
        sa.Column("tokens_estimated", sa.Boolean(), nullable=False),
        sa.Column("ttft_ms", sa.Float()),
        sa.Column("duration_ms", sa.Float()),
        sa.Column("provider_queue_ms", sa.Float()),
        sa.Column("provider_total_ms", sa.Float()),
        sa.Column("cost_usd", sa.Float()),
        sa.Column("context_snapshot", pg.JSONB()),
        _ts("created_at"),
    )
    op.create_index("ix_llm_calls_request_id", "llm_calls", ["request_id"])

    op.create_table(
        "ticket_proposals",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("namespace", sa.String(64), server_default="default", nullable=False),
        sa.Column(
            "conversation_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("request_id", pg.UUID(as_uuid=True)),
        sa.Column("payload", pg.JSONB(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("superseded_by", pg.UUID(as_uuid=True)),
        sa.Column("confirmation_key", sa.String(200)),
        sa.Column("external_idempotency_key", sa.String(200), nullable=False),
        sa.Column("ticket_id", sa.String(32)),
        sa.Column("ticket", pg.JSONB()),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text()),
        _ts("created_at"),
        _ts("updated_at"),
    )
    op.create_index("ix_ticket_proposals_conversation_id", "ticket_proposals", ["conversation_id"])
    op.create_index("ix_ticket_proposals_user_id", "ticket_proposals", ["user_id"])

    op.create_table(
        "confirmation_keys",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("namespace", sa.String(64), nullable=False),
        sa.Column("user_id", sa.String(100), nullable=False),
        sa.Column("key", sa.String(200), nullable=False),
        sa.Column("proposal_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        _ts("created_at"),
        sa.UniqueConstraint("namespace", "user_id", "key", name="uq_confirmation_key"),
    )

    op.create_table(
        "kb_documents",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("collection", sa.String(100), nullable=False),
        sa.Column("document_id", sa.String(100), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("tenant_id", sa.String(100)),
        sa.Column("source_kind", sa.String(32), nullable=False),
        sa.Column("chunks", sa.Integer(), nullable=False),
        sa.Column("index_version", sa.String(64), nullable=False),
        _ts("indexed_at"),
        sa.UniqueConstraint("collection", "document_id", "version", name="uq_kb_doc_version"),
    )


def downgrade() -> None:
    op.drop_table("kb_documents")
    op.drop_table("confirmation_keys")
    op.drop_index("ix_ticket_proposals_user_id", table_name="ticket_proposals")
    op.drop_index("ix_ticket_proposals_conversation_id", table_name="ticket_proposals")
    op.drop_table("ticket_proposals")
    op.drop_index("ix_llm_calls_request_id", table_name="llm_calls")
    op.drop_table("llm_calls")
    op.drop_index("ix_tool_calls_request_id", table_name="tool_calls")
    op.drop_table("tool_calls")
    op.drop_index("uq_agent_request_running_per_conversation", table_name="agent_requests")
    op.drop_index("ix_agent_requests_conversation_id", table_name="agent_requests")
    op.drop_table("agent_requests")

    op.create_table(
        "requests",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("conversation_id", sa.UUID(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("user_id", sa.String(length=100), nullable=False, server_default=""),
        sa.Column("request_type", sa.String(length=50), nullable=False, server_default="ticket_creation"),
        sa.Column("payload", sa.JSON(), nullable=False, server_default="{}"),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key"),
    )
    op.create_index("ix_requests_conversation_id", "requests", ["conversation_id"], unique=False)

    op.drop_constraint("uq_user_memory_ns_user_key", "user_memories", type_="unique")
    op.alter_column("user_memories", "memory_key", type_=sa.String(255))
    op.create_unique_constraint("uq_user_memory_user_key", "user_memories", ["user_id", "memory_key"])
    op.drop_column("user_memories", "indexed_version")
    op.drop_column("user_memories", "source")
    op.drop_column("user_memories", "namespace")

    op.drop_constraint("uq_messages_conversation_seq", "messages", type_="unique")
    op.drop_column("messages", "request_id")
    op.drop_column("messages", "seq")

    op.drop_column("conversations", "title")
    op.drop_column("conversations", "tenant_id")
    op.drop_column("conversations", "namespace")
