from batch import export, retry
from engine import RenderFailure


class Renderer:
    def __init__(self, values):
        self.values = values
        self.calls = []

    def render(self, name):
        self.calls.append(name)
        value = self.values[name]
        if isinstance(value, RenderFailure):
            raise value
        return value


def test_partial_view():
    """일부 문서를 변환하지 못해도 성공한 결과를 반환한다."""
    # given
    renderer = Renderer({"draft": b"A", "index": RenderFailure("unsupported")})
    # when
    view = export(["draft", "index"], renderer).view()
    # then
    assert view["state"] == "partial"
    assert view["artifacts"] == [{"ordinal": 0, "document": "draft", "encoded": "QQ=="}]
    assert view["failures"] == [
        {"ordinal": 1, "document": "index", "reason": "unsupported", "retryable": False},
    ]


def test_first_item_retry():
    """일시적으로 실패한 문서만 다시 변환한다."""
    # given
    renderer = Renderer({"draft": RenderFailure("busy", retryable=True), "index": b"I"})
    first = export(["draft", "index"], renderer)
    fixed = Renderer({"draft": b"D"})
    # when
    view = retry(first, fixed).view()
    # then
    assert fixed.calls == ["draft"]
    assert view["state"] == "complete"
    assert [item["document"] for item in view["artifacts"]] == ["draft", "index"]
