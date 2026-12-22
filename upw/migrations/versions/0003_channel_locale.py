"""Add a language to each notification channel, initialised with its owner's account language.

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("notification_channel") as batch_op:
        batch_op.add_column(sa.Column("locale", sa.String(length=10), nullable=True))
    op.execute('UPDATE notification_channel SET locale = '
               '(SELECT locale FROM "user" WHERE "user".id = notification_channel.user_id)')
    op.execute("UPDATE notification_channel SET locale = 'en' WHERE locale IS NULL")
    with op.batch_alter_table("notification_channel") as batch_op:
        batch_op.alter_column("locale", existing_type=sa.String(length=10), nullable=False)


def downgrade() -> None:
    with op.batch_alter_table("notification_channel") as batch_op:
        batch_op.drop_column("locale")
