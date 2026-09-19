"""add plate_solve_attempts table

Revision ID: e71a82f34c99
Revises: 15537c2ee16e
Create Date: 2026-09-19 17:45:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'e71a82f34c99'
down_revision = '15537c2ee16e'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'plate_solve_attempts',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('image_id', sa.Integer(), nullable=True),
        sa.Column('observation_id', sa.Integer(), nullable=True),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('image_path', sa.String(length=512), nullable=False),
        sa.Column('filename', sa.String(length=256), nullable=True),
        sa.Column('method', sa.String(length=32), nullable=False),
        sa.Column('attempt_order', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('status', sa.String(length=64), nullable=False),
        sa.Column('message', sa.String(length=512), nullable=True),
        sa.Column('error_detail', sa.Text(), nullable=True),
        sa.Column('started_at', sa.DateTime(), nullable=False),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
        sa.Column('duration_ms', sa.Integer(), nullable=True),
        sa.Column('exit_code', sa.Integer(), nullable=True),
        sa.Column('remote_id', sa.String(length=128), nullable=True),
        sa.Column('ra', sa.Float(), nullable=True),
        sa.Column('dec', sa.Float(), nullable=True),
        sa.Column('scale_arcsec_per_pixel', sa.Float(), nullable=True),
        sa.Column('orientation_deg', sa.Float(), nullable=True),
        sa.Column('fov_width_deg', sa.Float(), nullable=True),
        sa.Column('fov_height_deg', sa.Float(), nullable=True),
        sa.Column('solution_quality', sa.String(length=128), nullable=True),
        sa.Column('wcs_file', sa.String(length=512), nullable=True),
        sa.Column('result_metadata', sa.JSON(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['image_id'], ['gallery_images.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['observation_id'], ['observations.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_plate_solve_attempts_image_id'), 'plate_solve_attempts', ['image_id'], unique=False)
    op.create_index(op.f('ix_plate_solve_attempts_observation_id'), 'plate_solve_attempts', ['observation_id'], unique=False)
    op.create_index(op.f('ix_plate_solve_attempts_user_id'), 'plate_solve_attempts', ['user_id'], unique=False)
    op.create_index(op.f('ix_plate_solve_attempts_method'), 'plate_solve_attempts', ['method'], unique=False)
    op.create_index(op.f('ix_plate_solve_attempts_status'), 'plate_solve_attempts', ['status'], unique=False)
    op.create_index(op.f('ix_plate_solve_attempts_started_at'), 'plate_solve_attempts', ['started_at'], unique=False)


def downgrade():
    op.drop_index(op.f('ix_plate_solve_attempts_started_at'), table_name='plate_solve_attempts')
    op.drop_index(op.f('ix_plate_solve_attempts_status'), table_name='plate_solve_attempts')
    op.drop_index(op.f('ix_plate_solve_attempts_method'), table_name='plate_solve_attempts')
    op.drop_index(op.f('ix_plate_solve_attempts_user_id'), table_name='plate_solve_attempts')
    op.drop_index(op.f('ix_plate_solve_attempts_observation_id'), table_name='plate_solve_attempts')
    op.drop_index(op.f('ix_plate_solve_attempts_image_id'), table_name='plate_solve_attempts')
    op.drop_table('plate_solve_attempts')
