# SPDX-License-Identifier: GPL-2.0-only
"""Migração da Etapa 3: tabela background_jobs, external_cache e remoção de thumb_path."""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "c3d8e1a4b902"
down_revision = "b7e4c2a9d1f3"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "background_jobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("job_type", sa.String(length=64), nullable=False),
        sa.Column("resource_key", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="idle"),
        sa.Column("running", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("worker_pid", sa.Integer(), nullable=True),
        sa.Column("last_result", sa.String(length=512), nullable=True),
        sa.Column("last_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_run_at", sa.DateTime(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("resource_key"),
    )
    op.create_index(op.f("ix_background_jobs_job_type"), "background_jobs", ["job_type"])
    op.create_index(
        op.f("ix_background_jobs_resource_key"), "background_jobs", ["resource_key"], unique=True
    )
    op.create_index(op.f("ix_background_jobs_status"), "background_jobs", ["status"])
    op.create_index(op.f("ix_background_jobs_running"), "background_jobs", ["running"])
    op.create_index(op.f("ix_background_jobs_user_id"), "background_jobs", ["user_id"])

    op.create_table(
        "external_cache",
        sa.Column("cache_key", sa.String(length=256), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("cache_key"),
    )
    op.create_index(op.f("ix_external_cache_expires_at"), "external_cache", ["expires_at"])

    with op.batch_alter_table("gallery_images", schema=None) as batch_op:
        batch_op.drop_column("thumb_path")


def downgrade():
    with op.batch_alter_table("gallery_images", schema=None) as batch_op:
        batch_op.add_column(sa.Column("thumb_path", sa.String(length=512), nullable=True))

    op.drop_index(op.f("ix_external_cache_expires_at"), table_name="external_cache")
    op.drop_table("external_cache")

    op.drop_index(op.f("ix_background_jobs_user_id"), table_name="background_jobs")
    op.drop_index(op.f("ix_background_jobs_running"), table_name="background_jobs")
    op.drop_index(op.f("ix_background_jobs_status"), table_name="background_jobs")
    op.drop_index(op.f("ix_background_jobs_resource_key"), table_name="background_jobs")
    op.drop_index(op.f("ix_background_jobs_job_type"), table_name="background_jobs")
    op.drop_table("background_jobs")
