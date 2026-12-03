"""Provider boundary for read-only coordinator requests."""
from threading import Event
from typing import Protocol


class AnalysisError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class AnalysisProvider(Protocol):
    def capabilities(self) -> dict: ...

    def analyze(self, request: dict, *, cancel: Event) -> dict: ...

    def close(self) -> None: ...
