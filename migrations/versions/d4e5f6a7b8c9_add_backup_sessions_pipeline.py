# SPDX-License-Identifier: GPL-2.0-only
"""Pipeline de cópia em duas fases: tabela ``backup_sessions`` e colunas de
verificação/integridade em ``gallery_images`` (sha256, upload_status, etc.).

O backfill é barato e não calcula sha256 (caro demais para 6000+ ficheiros):
``upload_status`` é derivado do ``backup_status`` existente e ``file_size`` /
``file_mtime`` vêm de ``stat()``. O sha256 passa a ser calculado nas novas
importações e durante a verificação remota.
"""

import os
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "d4e5f6a7b8c9"
down_revision = "a1b2c3d4e5f6"
branch_labels = None
depends_on = None

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def upgrade():
    op.create_table(
        "backup_sessions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="running"),
        sa.Column("triggered_by", sa.String(length=16), nullable=False, server_default="ui"),
        sa.Column("source_path", sa.String(length=512), nullable=True),
        sa.Column("remote_dest", sa.String(length=512), nullable=True),
        sa.Column("total_files", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("copied_files", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("copied_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("verified_files", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rclone_exit_code", sa.Integer(), nullable=True),
        sa.Column("error_sample", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_backup_sessions_started_at"), "backup_sessions", ["started_at"])
    op.create_index(op.f("ix_backup_sessions_status"), "backup_sessions", ["status"])
    op.create_index(op.f("ix_backup_sessions_user_id"), "backup_sessions", ["user_id"])

    with op.batch_alter_table("gallery_images", schema=None) as batch_op:
        batch_op.add_column(sa.Column("sha256", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("file_size", sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column("file_mtime", sa.DateTime(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "upload_status",
                sa.String(length=16),
                nullable=False,
                server_default="pending",
            )
        )
        batch_op.add_column(sa.Column("upload_session_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("remote_path", sa.String(length=512), nullable=True))
        batch_op.add_column(sa.Column("uploaded_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("verified_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("purged_at", sa.DateTime(), nullable=True))
        batch_op.create_foreign_key(
            "fk_gallery_images_upload_session_id",
            "backup_sessions",
            ["upload_session_id"],
            ["id"],
            ondelete="SET NULL",
        )

    op.create_index(op.f("ix_gallery_images_sha256"), "gallery_images", ["sha256"])
    op.create_index(op.f("ix_gallery_images_upload_status"), "gallery_images", ["upload_status"])
    op.create_index(
        op.f("ix_gallery_images_upload_session_id"),
        "gallery_images",
        ["upload_session_id"],
    )
    # I3: um mesmo conteúdo nunca duplica por utilizador; índice parcial para
    # não bloquear linhas antigas sem sha256 calculado.
    op.create_index(
        "uq_gallery_images_user_sha256",
        "gallery_images",
        ["user_id", "sha256"],
        unique=True,
        sqlite_where=sa.text("sha256 IS NOT NULL"),
    )

    # Backfill barato: estado de upload derivado do backup_status antigo.
    bind = op.get_bind()
    bind.execute(
        sa.text("UPDATE gallery_images SET upload_status = 'uploaded' WHERE backup_status = 1")
    )

    # Backfill de tamanho/mtime via stat() (barato); sha256 fica NULL e é
    # calculado nas próximas importações/verificações.
    rows = bind.execute(sa.text("SELECT id, filepath FROM gallery_images")).fetchall()
    updates: list[dict[str, object]] = []
    for row_id, filepath in rows:
        if not filepath:
            continue
        candidate = Path(str(filepath))
        if not candidate.is_absolute():
            candidate = PROJECT_ROOT / candidate
        try:
            stat_result = candidate.stat()
        except OSError:
            continue
        mtime = datetime.fromtimestamp(stat_result.st_mtime, tz=UTC).replace(tzinfo=None)
        updates.append(
            {
                "size": stat_result.st_size,
                "mtime": mtime.isoformat(sep=" ", timespec="seconds"),
                "id": row_id,
            }
        )
    if updates:
        bind.execute(
            sa.text(
                "UPDATE gallery_images SET file_size = :size, file_mtime = :mtime WHERE id = :id"
            ),
            updates,
        )


def downgrade():
    op.drop_index("uq_gallery_images_user_sha256", table_name="gallery_images")
    op.drop_index(op.f("ix_gallery_images_upload_session_id"), table_name="gallery_images")
    op.drop_index(op.f("ix_gallery_images_upload_status"), table_name="gallery_images")
    op.drop_index(op.f("ix_gallery_images_sha256"), table_name="gallery_images")

    with op.batch_alter_table("gallery_images", schema=None) as batch_op:
        batch_op.drop_constraint("fk_gallery_images_upload_session_id", type_="foreignkey")
        batch_op.drop_column("purged_at")
        batch_op.drop_column("verified_at")
        batch_op.drop_column("uploaded_at")
        batch_op.drop_column("remote_path")
        batch_op.drop_column("upload_session_id")
        batch_op.drop_column("upload_status")
        batch_op.drop_column("file_mtime")
        batch_op.drop_column("file_size")
        batch_op.drop_column("sha256")

    op.drop_index(op.f("ix_backup_sessions_user_id"), table_name="backup_sessions")
    op.drop_index(op.f("ix_backup_sessions_status"), table_name="backup_sessions")
    op.drop_index(op.f("ix_backup_sessions_started_at"), table_name="backup_sessions")
    op.drop_table("backup_sessions")
