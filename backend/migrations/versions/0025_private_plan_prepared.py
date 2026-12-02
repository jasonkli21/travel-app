"""Retain verified preview artifacts for the isolated Travel browser workflow."""

import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

TABLE = "personal_ai_private_plan_prepared"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column(
            "binding_id",
            sa.Uuid(),
            sa.ForeignKey("personal_ai_private_plan_intents.binding_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("owner_id", sa.String(128), nullable=False),
        sa.Column("artifacts", sa.LargeBinary(), nullable=False),
        sa.CheckConstraint(
            "octet_length(artifacts) BETWEEN 1 AND 16384",
            name=op.f("ck_personal_ai_private_plan_prepared_bounded"),
        ),
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM personal_ai_private_plan_prepared)")
    ):
        raise RuntimeError("Retained private plan previews require the current schema.")
    op.drop_table(TABLE)
