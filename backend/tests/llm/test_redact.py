from app.llm.redact import redact, restore


def test_redact_and_restore():
    s = {"passport_no": "E12345678", "id_no": "110101199001011234"}
    out = redact("护照 E12345678，身份证 110101199001011234，再说一次 E12345678", s)
    assert "E12345678" not in out and "110101199001011234" not in out
    assert out.count("[[passport_no]]") == 2
    assert restore(out, s) == "护照 E12345678，身份证 110101199001011234，再说一次 E12345678"


def test_redact_ignores_empty_values():
    assert redact("abc", {"x": ""}) == "abc"
    assert restore("abc [[x]]", {"x": ""}) == "abc [[x]]"


def test_longer_values_are_replaced_first():
    # 一个值是另一个值的子串时，不能把长的那个拆坏
    s = {"short": "E1234", "long": "E12345678"}
    out = redact("号码 E12345678 和 E1234", s)
    assert out == "号码 [[long]] 和 [[short]]"
    assert restore(out, s) == "号码 E12345678 和 E1234"


def test_restore_leaves_unknown_placeholders():
    assert restore("[[unknown]] [[a]]", {"a": "1"}) == "[[unknown]] 1"
