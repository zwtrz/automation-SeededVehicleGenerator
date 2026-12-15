"""Generation-v1 PRNG with independent SHA-256 counter streams."""

import hashlib

DOMAIN = b"automation-seed/generation-v1\0"


def root_seed(text: str) -> bytes:
    return hashlib.sha256(text.encode("utf-8", errors="strict")).digest()


class Stream:
    def __init__(self, root: bytes, name: str, attempt: int = 0) -> None:
        label = name.encode("ascii")
        self.key = hashlib.sha256(
            DOMAIN + root + attempt.to_bytes(4, "big") + len(label).to_bytes(2, "big") + label
        ).digest()
        self.counter = 0

    def _word(self) -> int:
        digest = hashlib.sha256(self.key + self.counter.to_bytes(8, "big")).digest()
        self.counter += 1
        return int.from_bytes(digest[:8], "big")

    def integer(self, minimum: int, maximum: int) -> int:
        span = maximum - minimum + 1
        if not 0 < span <= 2**64:
            raise ValueError("Invalid PRNG range")
        limit = 2**64 - 2**64 % span
        word = self._word()
        while word >= limit:
            word = self._word()
        return minimum + word % span

    def sample(self, minimum: int, maximum: int, edge_biased: bool) -> int:
        if edge_biased and self.integer(1, 4) == 1:
            edge = (maximum - minimum) // 8
            if self.integer(0, 1):
                return self.integer(maximum - edge, maximum)
            return self.integer(minimum, minimum + edge)
        return self.integer(minimum, maximum)
