"""Let each notification channel choose whether messages carry a link to the app (on by default).

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing channels keep today's behaviour: a link whenever an external URL is configured.
    with op.batch_alter_table("notification_channel") as batch_op:
        batch_op.add_column(sa.Column("include_link", sa.Boolean(), nullable=False, server_default=sa.true()))


def downgrade() -> None:
    with op.batch_alter_table("notification_channel") as batch_op:
        batch_op.drop_column("include_link")
