"""bank answers, shipment details, monthly usage

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("workspaces", schema=None) as batch_op:
        batch_op.add_column(sa.Column("share_answers", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch_op.add_column(sa.Column("monthly_cases", sa.Integer(), nullable=True))
    with op.batch_alter_table("cases", schema=None) as batch_op:
        batch_op.add_column(sa.Column("shipment", sa.JSON(), nullable=True))
        batch_op.create_index("ix_cases_recent", ["workspace_id", "updated_at"], unique=False)
    with op.batch_alter_table("examinations", schema=None) as batch_op:
        batch_op.create_index("ix_examinations_latest", ["case_id", "created_at"], unique=False)

    op.create_table(
        "bank_answers",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("workspace_id", sa.String(length=32), nullable=False),
        sa.Column("case_id", sa.String(length=32), nullable=False),
        sa.Column("bank_key", sa.String(length=120), nullable=False),
        sa.Column("bank_name", sa.String(length=200), nullable=False),
        sa.Column("outcome", sa.String(length=20), nullable=False),
        sa.Column("answered_on", sa.Date(), nullable=False),
        sa.Column("reasons", sa.JSON(), nullable=False),
        sa.Column("also_true", sa.JSON(), nullable=False),
        sa.Column("score", sa.JSON(), nullable=True),
        sa.Column("user_name", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("case_id"),
    )
    with op.batch_alter_table("bank_answers", schema=None) as batch_op:
        batch_op.create_index("ix_bank_answers_bank", ["bank_key", "workspace_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_bank_answers_workspace_id"), ["workspace_id"], unique=False)

    op.create_table(
        "case_usage",
        sa.Column("workspace_id", sa.String(length=32), nullable=False),
        sa.Column("month", sa.String(length=7), nullable=False),
        sa.Column("case_id", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("workspace_id", "month", "case_id"),
    )


def downgrade() -> None:
    op.drop_table("case_usage")
    op.drop_table("bank_answers")
    with op.batch_alter_table("examinations", schema=None) as batch_op:
        batch_op.drop_index("ix_examinations_latest")
    with op.batch_alter_table("cases", schema=None) as batch_op:
        batch_op.drop_index("ix_cases_recent")
        batch_op.drop_column("shipment")
    with op.batch_alter_table("workspaces", schema=None) as batch_op:
        batch_op.drop_column("monthly_cases")
        batch_op.drop_column("share_answers")
