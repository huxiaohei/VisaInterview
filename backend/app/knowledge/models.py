from sqlalchemy import Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, IdMixin, TimestampMixin


class KnowledgeSeedRecord(IdMixin, TimestampMixin, Base):
    """导入过的初始条目。一个 key 一行，用来让导入可以重复执行。

    公司资料和政策条目本身在 app.core.domain_models（company_entries、policy_entries）。
    entry_id 故意不设外键：用户把条目删了，这一行要留着，下次导入才不会把它又建回来。
    """

    __tablename__ = "knowledge_seed_records"

    key: Mapped[str] = mapped_column(Text, unique=True)  # 数据文件里的 key
    kind: Mapped[str] = mapped_column(Text)  # company / policy
    entry_id: Mapped[str] = mapped_column(Text)  # 当时建出的条目的 ID
    fingerprint: Mapped[str] = mapped_column(Text)  # 导入时条目内容的指纹
