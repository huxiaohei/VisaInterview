"""敏感字段脱敏（N12）：发给模型前把原值换成 [[字段名]]，拿到输出后换回来。"""

import re

_PLACEHOLDER = re.compile(r"\[\[([^\[\]]+)\]\]")


def redact(text: str, sensitive: dict[str, str]) -> str:
    """把每个原值替换为 [[字段名]]。空值忽略；长的值先替换，避免子串把它拆坏。"""
    by_value = {v: k for k, v in sensitive.items() if v}
    if not by_value:
        return text
    values = sorted(by_value, key=len, reverse=True)
    pattern = re.compile("|".join(re.escape(v) for v in values))
    return pattern.sub(lambda m: f"[[{by_value[m.group(0)]}]]", text)


def restore(text: str, sensitive: dict[str, str]) -> str:
    """反向替换。不认识的占位符原样保留。"""

    def _sub(m: re.Match) -> str:
        return sensitive.get(m.group(1)) or m.group(0)

    return _PLACEHOLDER.sub(_sub, text)


# 占位符 [[字段名]] 的最大长度：超过这么长还没闭合的 "[[" 不会是占位符
_MAX_PLACEHOLDER = 64


class StreamRestorer:
    """流式输出的还原：占位符可能被切在两段之间（"[[pass" + "port_no]]"），
    可能是占位符开头的部分先压着，等后面的文字到了再一起还原。"""

    def __init__(self, sensitive: dict[str, str]) -> None:
        self._sensitive = sensitive
        self._pending = ""

    def feed(self, text: str) -> str:
        if not self._sensitive:
            return text
        buf = self._pending + text
        hold = len(buf)
        start = buf.rfind("[[")
        if start != -1 and "]]" not in buf[start:] and len(buf) - start <= _MAX_PLACEHOLDER:
            hold = start
        elif buf.endswith("["):
            hold = len(buf) - 1
        self._pending = buf[hold:]
        return restore(buf[:hold], self._sensitive)

    def flush(self) -> str:
        """输出结束：压着的部分原样还原后放出来。"""
        rest, self._pending = self._pending, ""
        return restore(rest, self._sensitive)
