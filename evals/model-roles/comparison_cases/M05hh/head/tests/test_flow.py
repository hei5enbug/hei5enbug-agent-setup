from board import Board
from refresh import refresh


class Gateway:
    def find_confirmation(self, key, generation, timeout):
        return None

    def confirm(self, key, label, timeout):
        return True


def test_scheduled_job_can_be_confirmed():
    board = Board()
    board.add("demo", "first")
    assert refresh(board, "demo", Gateway()) is True
    assert board.jobs["demo"].state == "ready"


def test_direct_requeue_advances_the_generation():
    board = Board()
    old = board.add("demo", "first")
    new = board.add("demo", "second")
    assert new.generation != old.generation
    assert board.apply(old, "ready") is False


def test_unrelated_annotation():
    board = Board()
    board.add("other", "other")
    assert board.annotate("other", "checked") is True
