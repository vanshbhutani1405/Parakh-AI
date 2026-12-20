"""Allow deleting events only inside an authorized interview deletion.

Replaces the events trigger function. UPDATE stays rejected always; DELETE is allowed only while the
transaction has set `parakh.deleting_interview` to the id of the interview that owns the event's session.
The interviews immutability trigger is unchanged. No table or column changes.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-20
"""

from alembic import op

from core import guards

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

S = "parakh"


def upgrade() -> None:
    for statement in guards.install_statements(S):
        op.execute(statement)


def downgrade() -> None:
    for statement in guards.uninstall_statements(S):
        op.execute(statement)
