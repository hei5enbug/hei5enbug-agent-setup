import pytest

from pagination import page


@pytest.mark.parametrize("number, expected", [(1, [1, 2]), (2, [3, 4]), (3, [5]), (4, [])])
def test_page_boundary(number, expected):
    """첫 페이지부터 마지막 페이지까지 항목이 빠지지 않고 범위를 넘으면 빈 목록을 돌려준다."""
    # Given
    rows = [1, 2, 3, 4, 5]

    # When
    result = page(rows, number, 2)

    # Then
    assert result == expected
