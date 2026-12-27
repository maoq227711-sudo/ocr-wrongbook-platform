"""统一时间工具模块：基于时区感知 UTC 派生无时区 UTC datetime，消除 Python 3.12+ datetime.utcnow() 弃用告警。"""

from datetime import datetime, timezone


def utcnow_naive() -> datetime:
    """返回与 SQLite/SQLAlchemy DateTime 列完全兼容的 UTC 无时区当前时间。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)
