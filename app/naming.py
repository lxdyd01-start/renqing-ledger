"""事件名称规范化，确保历史导入与导出恢复保持同一格式。"""
from __future__ import annotations


def event_occasion(title: str | None) -> str:
    """从事件标题中取出具体事由，去掉重复叠加的“赴某家·”前缀。"""
    value = str(title or "").strip(" ·")
    while value.startswith("赴") and "家·" in value:
        value = value.split("家·", 1)[1].strip(" ·")
    return value or "外出随礼"


def outgoing_event_title(name: str, title: str | None) -> str:
    """生成格式稳定的送出事件标题，可重复调用而不会叠加前缀。"""
    clean_name = str(name or "").strip()
    occasion = event_occasion(title)
    return f"赴{clean_name}家·{occasion}" if clean_name else occasion


def normalize_outgoing_title(title: str | None) -> str:
    """整理数据库中已有的送出事件标题。"""
    value = str(title or "").strip()
    if not value.startswith("赴") or "家·" not in value:
        return value or "外出随礼"
    owner = value[1:].split("家·", 1)[0].strip()
    return outgoing_event_title(owner, value)
