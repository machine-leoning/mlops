from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'dfa29e7dd518'
down_revision: Union[str, Sequence[str], None] = 'e59fb30f6c39'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('requests', sa.Column('user_id', sa.String(length=100), nullable=False))
    op.add_column('requests', sa.Column('request_type', sa.String(length=50), nullable=False))
    op.add_column('requests', sa.Column('payload', sa.JSON(), nullable=False))


def downgrade() -> None:
    op.drop_column('requests', 'payload')
    op.drop_column('requests', 'request_type')
    op.drop_column('requests', 'user_id')
