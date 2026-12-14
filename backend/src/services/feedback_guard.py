from dataclasses import dataclass
from hashlib import sha256
from secrets import token_urlsafe
from time import monotonic
from unicodedata import normalize
from uuid import uuid4

TOKEN_TTL = 30 * 60
REPEAT_WINDOW = 60 * 60
MAX_ACTIVE_TOKENS = 10_000


@dataclass(frozen=True)
class FeedbackToken:
    form_id: str
    issued_at: float


class FeedbackGuard:
    """Хранит токены и отпечатки сообщений в одном процессе backend."""

    def __init__(self) -> None:
        self._tokens: dict[str, FeedbackToken] = {}
        self._messages: dict[bytes, dict[str, float]] = {}
        self._next_cleanup = 0.0

    def issue_token(self) -> tuple[str, str] | None:
        now = monotonic()
        if now >= self._next_cleanup:
            self._tokens = {
                token: form for token, form in self._tokens.items() if form.issued_at + TOKEN_TTL > now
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
        form_id = uuid4().hex
        self._tokens[token] = FeedbackToken(form_id, now)
        return token, form_id

    def consume_token(self, token: str) -> tuple[str, int] | None:
        form = self._tokens.pop(token, None)
        now = monotonic()
        if form is None or form.issued_at + TOKEN_TTL <= now:
            return None
        return form.form_id, int((now - form.issued_at) * 1000)

    def reserve_message(self, message: str, token: str, honeypot_filled: bool) -> tuple[bytes | None, int]:
        normalized = " ".join(normalize("NFKC", message).casefold().split())
        fingerprint = sha256(normalized.encode("utf-8")).digest()
        now = monotonic()
        attempts = {
            key: expiry
            for key, expiry in self._messages.get(fingerprint, {}).items()
            if expiry > now
        }
        # Автозаполнение может задеть ловушку: первое сообщение проходит в любом случае.
        limit = 1 if honeypot_filled else 2
        recent_matches = len(attempts)
        if recent_matches >= limit:
            return None, recent_matches
        attempts[token] = now + REPEAT_WINDOW
        self._messages[fingerprint] = attempts
        return fingerprint, recent_matches

    def release_message(self, fingerprint: bytes, token: str) -> None:
        if attempts := self._messages.get(fingerprint):
            attempts.pop(token, None)
            if not attempts:
                del self._messages[fingerprint]
