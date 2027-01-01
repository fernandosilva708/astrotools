"""Adiciona updated_at em observações/imagens e tabela sync_tokens.

Revision ID: f1a2b3c4d5e6
Revises: e5f6a7b8c9d0
"""

from alembic import op
import sqlalchemy as sa

revision = "f1a2b3c4d5e6"
down_revision = "e5f6a7b8c9d0"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("observations") as batch:
        batch.add_column(sa.Column("updated_at", sa.DateTime(), nullable=True))
        batch.create_index("ix_observations_updated_at", ["updated_at"])
    with op.batch_alter_table("gallery_images") as batch:
        batch.add_column(sa.Column("updated_at", sa.DateTime(), nullable=True))
        batch.create_index("ix_gallery_images_updated_at", ["updated_at"])
    op.create_table(
        "sync_tokens",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_sync_tokens_user_id", "sync_tokens", ["user_id"])
    op.create_index("ix_sync_tokens_token_hash", "sync_tokens", ["token_hash"], unique=True)


def downgrade():
    op.drop_table("sync_tokens")
    with op.batch_alter_table("gallery_images") as batch:
        batch.drop_column("updated_at")
    with op.batch_alter_table("observations") as batch:
        batch.drop_column("updated_at")
