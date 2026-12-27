"""Add distributor_id and is_system to roles for multi-tenant RBAC

Revision ID: 20261227_role_rbac_dist
Revises: 20261227_snap_dist_code
Create Date: 2026-12-27 13:50:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "20261227_role_rbac_dist"
down_revision = "20261227_snap_dist_code"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {c["name"] for c in inspector.get_columns("roles")}

    if "distributor_id" not in cols:
        op.add_column(
            "roles",
            sa.Column(
                "distributor_id",
                sa.Integer(),
                sa.ForeignKey("distributors.id", ondelete="CASCADE"),
                nullable=True,
            ),
        )
        op.create_index("ix_roles_distributor_id", "roles", ["distributor_id"])

    if "is_system" not in cols:
        op.add_column(
            "roles",
            sa.Column("is_system", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        )

    # Mở rộng độ dài name lên 80 và gỡ unique toàn cục (để các NPP khác nhau có thể đặt cùng tên nhóm)
    if bind.dialect.name == "postgresql":
        op.execute(sa.text("ALTER TABLE roles ALTER COLUMN name TYPE VARCHAR(80)"))
        op.execute(sa.text("ALTER TABLE roles DROP CONSTRAINT IF EXISTS roles_name_key"))
        op.execute(
            sa.text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_roles_dist_name_lower "
                "ON roles (COALESCE(distributor_id, 0), LOWER(TRIM(name)))"
            )
        )

    bind.execute(
        sa.text(
            "UPDATE roles SET is_system = TRUE "
            "WHERE LOWER(TRIM(name)) IN ('admin', 'accountant', 'sales', 'warehouse', 'delivery')"
        )
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(sa.text("DROP INDEX IF EXISTS uq_roles_dist_name_lower"))
    op.drop_index("ix_roles_distributor_id", table_name="roles")
    op.drop_column("roles", "is_system")
    op.drop_column("roles", "distributor_id")
