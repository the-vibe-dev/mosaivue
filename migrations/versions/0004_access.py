"""Local operator accounts and expiring integration keys."""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "is_operator" not in {item["name"] for item in inspector.get_columns("users")}:
        op.add_column("users", sa.Column("is_operator", sa.Boolean(), nullable=False, server_default="0"))
    if not inspector.has_table("integration_keys"):
        op.create_table(
            "integration_keys", sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("digest", sa.String(64), unique=True, nullable=False),
            sa.Column("scope", sa.String(20), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade() -> None:
    op.drop_table("integration_keys")
    op.drop_column("users", "is_operator")
