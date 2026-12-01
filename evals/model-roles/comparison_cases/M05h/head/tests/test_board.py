from board import Board
from console import annotate, list_status, requeue, status
from refresh import refresh


class Gateway:
    def __init__(self, replay=None):
        self.replay = replay
        self.calls = []

    def find_confirmation(self, key, generation, *, timeout):
        self.calls.append(("lookup", key, generation, timeout))
        return self.replay

    def confirm(self, key, label, *, timeout):
        self.calls.append(("confirm", key, label, timeout))
        return True


def test_restored_reply():
    """복구된 작업에 이전 응답이 있으면 일반 확인을 다시 요청하지 않는다."""
    # given
    board = Board()
    board.add("draft", "Draft", source="restored")
    gateway = Gateway(replay=False)
    # when
    accepted = refresh(board, "draft", gateway)
    # then
    assert accepted is False
    assert status(board, "draft")["state"] == "blocked"
    assert [call[0] for call in gateway.calls] == ["lookup"]


def test_console_view():
    """목록은 상태를 반영하고 다시 등록한 작업에는 새 세대를 부여한다."""
    # given
    board = Board()
    board.add("a", "Article")
    board.add("b", "Brief")
    annotate(board, "a", "quality checked")
    old = status(board, "a")
    new = requeue(board, "a", "Draft")
    # when
    page = list_status(board, page=2, size=1)
    # then
    assert new["generation"] > old["generation"]
    assert page["items"] == [new]
    assert page["next_page"] is None
    assert page["total"] == 2
