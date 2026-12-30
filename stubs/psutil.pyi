class _Memory:
    rss: int

class _VirtualMemory:
    available: int

class Process:
    def memory_info(self) -> _Memory: ...

def virtual_memory() -> _VirtualMemory: ...
def getloadavg() -> tuple[float, float, float]: ...
