class _Point:
    def __mul__(self, by: int) -> _Point: ...
    def x(self) -> int: ...

class _Curve:
    generator: _Point
    order: int

SECP160r1: _Curve
