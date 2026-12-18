class PromptBuffer:
    def __init__(self, max_bytes: int):
        self.max_bytes = max_bytes
        self._data = bytearray()

    def append(self, chunk: bytes) -> None:
        if len(self._data) + len(chunk) > self.max_bytes:
            raise OverflowError("Adapterantwort überschreitet das Größenlimit.")
        self._data.extend(chunk)

    def pop(self) -> str | None:
        index = self._data.find(b">")
        if index < 0:
            return None
        remainder = bytes(self._data[index + 1 :])
        if remainder.strip():
            raise ValueError("Mehrere Adapterantworten im Puffer.")
        raw = bytes(self._data[:index])
        self._data.clear()
        return raw.decode(errors="replace").strip()

    def clear(self) -> None:
        self._data.clear()
