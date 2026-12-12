from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '81af8805d93f'
down_revision: Union[str, Sequence[str], None] = 'dfa29e7dd518'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_unique_constraint('uq_user_memory_user_key', 'user_memories', ['user_id', 'memory_key'])


def downgrade() -> None:
    op.drop_constraint('uq_user_memory_user_key', 'user_memories', type_='unique')
