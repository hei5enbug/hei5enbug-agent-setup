from cache import entries
from pagination import page


def test_second_page_on_cache_miss():
    """캐시가 비어 있을 때 두 번째 페이지는 세 번째 항목부터 시작한다."""
    # Given
    entries.clear()
    rows = [1, 2, 3, 4, 5]

    # When
    result = page(rows, 2, 2)

    # Then
    assert result == [3, 4]
