from hashlib import sha256
from secrets import token_urlsafe
from time import monotonic
from unicodedata import normalize

TOKEN_TTL = 30 * 60
REPEAT_WINDOW = 60 * 60
MAX_ACTIVE_TOKENS = 10_000


class FeedbackGuard:
    """Хранит токены и отпечатки сообщений в одном процессе backend."""

    def __init__(self) -> None:
        self._tokens: dict[str, float] = {}
        self._messages: dict[bytes, dict[str, float]] = {}
        self._next_cleanup = 0.0

    def issue_token(self) -> str | None:
        now = monotonic()
        if now >= self._next_cleanup:
            self._tokens = {
                token: expiry for token, expiry in self._tokens.items() if expiry > now
            }
            for fingerprint, attempts in list(self._messages.items()):
                active = {token: expiry for token, expiry in attempts.items() if expiry > now}
                if active:
                    self._messages[fingerprint] = active
                else:
                    del self._messages[fingerprint]
            self._next_cleanup = now + 60

        if len(self._tokens) >= MAX_ACTIVE_TOKENS:
            return None
        token = token_urlsafe(32)
        self._tokens[token] = now + TOKEN_TTL
        return token

    def consume_token(self, token: str) -> bool:
        return self._tokens.pop(token, 0) > monotonic()

    def reserve_message(self, message: str, token: str, trap: str) -> bytes | None:
        normalized = " ".join(normalize("NFKC", message).casefold().split())
        fingerprint = sha256(normalized.encode("utf-8")).digest()
        now = monotonic()
        attempts = {
            key: expiry
            for key, expiry in self._messages.get(fingerprint, {}).items()
            if expiry > now
        }
        # Автозаполнение может задеть ловушку: первое сообщение проходит в любом случае.
        limit = 1 if trap.strip() else 2
        if len(attempts) >= limit:
            return None
        attempts[token] = now + REPEAT_WINDOW
        self._messages[fingerprint] = attempts
        return fingerprint

    def release_message(self, fingerprint: bytes, token: str) -> None:
        if attempts := self._messages.get(fingerprint):
            attempts.pop(token, None)
            if not attempts:
                del self._messages[fingerprint]
