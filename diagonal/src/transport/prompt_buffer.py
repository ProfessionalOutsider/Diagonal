class PromptBuffer:
    def __init__(self, max_bytes: int):
        self.max_bytes = max_bytes
        self._data = bytearray()
        self.resync_required = False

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

    def mark_timeout(self) -> None:
        self.clear()
        self.resync_required = True

    def reset(self) -> None:
        self.clear()
        self.resync_required = False

    def ensure_ready(self) -> None:
        if self.resync_required:
            raise ValueError("Adapter muss nach einem Timeout neu verbunden werden.")


def reject_pending_input(is_readable, read_chunk, max_bytes: int = 64 * 1024) -> None:
    total = 0
    while is_readable():
        chunk = read_chunk()
        if not chunk:
            raise ValueError("Adapterverbindung während der Antwortprüfung getrennt.")
        total += len(chunk)
        if total > max_bytes or chunk.strip():
            raise ValueError("Unerwartete Adapterdaten vor dem nächsten Kommando.")
