import asyncio
import html
import time
from collections import defaultdict, deque
from decimal import Decimal, InvalidOperation
from io import BytesIO
from typing import Awaitable, Callable, Deque, TypeVar

import qrcode
from eth_utils import is_checksum_address, is_hex_address, to_checksum_address


T = TypeVar("T")


class UserRateLimiter:
    def __init__(self, max_calls: int, window_seconds: int) -> None:
        self.max_calls = max_calls
        self.window_seconds = window_seconds
        self._events: dict[int, Deque[float]] = defaultdict(deque)

    def allow(self, user_id: int) -> bool:
        now = time.time()
        events = self._events[user_id]
        while events and events[0] <= now - self.window_seconds:
            events.popleft()
        if len(events) >= self.max_calls:
            return False
        events.append(now)
        return True


def checksum_address(address: str) -> str:
    candidate = address.strip()
    if not is_hex_address(candidate):
        raise ValueError("Invalid EVM address")
    checksummed = to_checksum_address(candidate)
    body = candidate[2:] if candidate.startswith("0x") else candidate
    is_mixed_case = not (body.islower() or body.isupper())
    if is_mixed_case and not is_checksum_address(candidate):
        raise ValueError("Address checksum is invalid")
    return checksummed


def parse_positive_decimal(value: str) -> Decimal:
    try:
        amount = Decimal(value.strip())
    except InvalidOperation as exc:
        raise ValueError("Invalid amount") from exc
    if amount <= 0:
        raise ValueError("Amount must be positive")
    return amount


def fmt_eth(wei: int) -> str:
    eth = Decimal(wei) / Decimal(10**18)
    return f"{eth.normalize():f}"


def fmt_token(raw_amount: int, decimals: int) -> str:
    value = Decimal(raw_amount) / (Decimal(10) ** decimals)
    return f"{value.normalize():f}"


def esc(text: object) -> str:
    return html.escape(str(text), quote=False)


def qr_png_bytes(data: str) -> BytesIO:
    img = qrcode.make(data)
    output = BytesIO()
    img.save(output, format="PNG")
    output.seek(0)
    output.name = "address.png"
    return output


async def retry_async(
    call: Callable[[], Awaitable[T]],
    on_retry: Callable[[], Awaitable[None]] | None = None,
    attempts: int = 3,
    base_delay: float = 0.75,
) -> T:
    last_exc: Exception | None = None
    for attempt in range(attempts):
        try:
            return await call()
        except Exception as exc:
            last_exc = exc
            if attempt == attempts - 1:
                break
            if on_retry:
                await on_retry()
            await asyncio.sleep(base_delay * (2**attempt))
    raise last_exc or RuntimeError("retry failed")


def decode_revert_reason(exc: Exception) -> str:
    text = str(exc)
    marker = "execution reverted:"
    if marker in text:
        return text.split(marker, 1)[1].strip(" '\"}")
    if "insufficient funds" in text.lower():
        return "Insufficient funds for value plus gas."
    if "replacement transaction underpriced" in text.lower():
        return "Gas price was too low for replacement transaction."
    return text[:500]
