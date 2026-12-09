"""模型价格，用于记录每次调用的费用（N16）。来源：Anthropic 官方 API 价目（2026-11 查）。

只按标准输入、输出价估算，不区分缓存读写，足够做单个案成本统计。换模型时在这里加一行。
"""

from decimal import Decimal

# 模型 → (每百万输入 token 美元价, 每百万输出 token 美元价)
PRICES: dict[str, tuple[Decimal, Decimal]] = {
    "claude-opus-5-5": (Decimal("4.00"), Decimal("20.00")),
    "claude-fable-5-2": (Decimal("8.00"), Decimal("40.00")),
    "claude-sonnet-5-5": (Decimal("2.00"), Decimal("10.00")),
    "claude-haiku-5-5": (Decimal("0.10"), Decimal("0.50")),
    "claude-opus-4-8": (Decimal("5.00"), Decimal("25.00")),
}

_MILLION = Decimal(1_000_000)


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> Decimal:
    """未知模型返回 0。"""
    if model not in PRICES:
        return Decimal("0")
    price_in, price_out = PRICES[model]
    cost = (price_in * input_tokens + price_out * output_tokens) / _MILLION
    return cost.quantize(Decimal("0.000001"))
