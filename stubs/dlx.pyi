from collections.abc import Callable, Iterator, Sequence

class DLX:
    PRIMARY: int
    SECONDARY: int
    header: int
    N: list[int]
    R: list[int]
    S: list[int]
    def __init__(self, columns: Sequence[tuple[int, int]]) -> None: ...
    def appendRow(self, row: Sequence[int]) -> int: ...
    def solve[T](self, columnselector: Callable[[DLX, T], int], columnselectoruserdata: T) -> Iterator[list[int]]: ...
