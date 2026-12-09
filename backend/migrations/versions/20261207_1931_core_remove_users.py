"""core_remove_users

Revision ID: 1d9799af16f8
Revises: de0c240d8cee
Create Date: 2026-12-07 19:31:23.850021

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "1d9799af16f8"
down_revision: str | Sequence[str] | None = "de0c240d8cee"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "cases", sa.Column("applicant_name", sa.Text(), server_default="", nullable=False)
    )
    op.add_column(
        "cases", sa.Column("applicant_department", sa.Text(), server_default="", nullable=False)
    )
    op.add_column(
        "cases", sa.Column("applicant_position", sa.Text(), server_default="", nullable=False)
    )
    op.drop_index(op.f("ix_cases_applicant_id"), table_name="cases")
    op.drop_constraint(op.f("fk_cases_applicant_id_users"), "cases", type_="foreignkey")
    op.drop_column("cases", "applicant_id")
    op.drop_constraint(
        op.f("fk_company_entries_maintainer_id_users"), "company_entries", type_="foreignkey"
    )
    op.drop_column("company_entries", "maintainer_id")
    op.drop_constraint(op.f("fk_example_runs_created_by_users"), "example_runs", type_="foreignkey")
    op.drop_column("example_runs", "created_by")
    op.drop_constraint(op.f("fk_files_uploaded_by_users"), "files", type_="foreignkey")
    op.drop_column("files", "uploaded_by")
    op.drop_index(op.f("ix_notifications_user_id"), table_name="notifications")
    op.drop_constraint(op.f("fk_notifications_user_id_users"), "notifications", type_="foreignkey")
    op.drop_column("notifications", "user_id")
    op.drop_constraint(
        op.f("fk_policy_entries_verified_by_users"), "policy_entries", type_="foreignkey"
    )
    op.drop_column("policy_entries", "verified_by")
    # 引用 users 的列都删掉之后，再删用户相关的表
    op.drop_index(op.f("ix_audit_logs_actor_id"), table_name="audit_logs")
    op.drop_index(op.f("ix_audit_logs_case_id"), table_name="audit_logs")
    op.drop_table("audit_logs")
    op.drop_table("sessions")
    op.drop_index(op.f("ix_consents_user_id"), table_name="consents")
    op.drop_table("consents")
    op.drop_table("users")


def downgrade() -> None:
    raise NotImplementedError("去掉用户和登录是单向改动，不支持回退")
