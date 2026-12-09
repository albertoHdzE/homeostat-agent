"""Delivery: one Telegram message per result.

The top of the message is a plain-text digest sized for the HK9 watch, which
shows about 256 bytes of a notification (measured 2026-12-08). The rest is
formatted HTML for reading in Telegram on the phone. Telegram strips the HTML
tags from the notification, so the watch sees only plain text.

Settings come from .env: TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.
"""
from __future__ import annotations

import html
import json
import os
import urllib.error
import urllib.parse
import urllib.request
import time
import uuid
from typing import Iterable, List, Optional, Sequence

WATCH_DIGEST_BYTES = int(os.getenv("HOMEOSTAT_WATCH_DIGEST_BYTES", "240"))
TELEGRAM_MAX_CHARS = 4096
SEPARATOR = "━━━━━━━━━━━━"


def esc(text: str) -> str:
    return html.escape(str(text or ""), quote=False)


def _nbytes(text: str) -> int:
    return len(text.encode("utf-8"))


def fit_digest(header: str, lines: Sequence[str],
               budget: int = WATCH_DIGEST_BYTES) -> str:
    """Header plus as many digest lines as fit in `budget` UTF-8 bytes.
    A line that does not fit is shortened with '…' when worthwhile; lines
    left out are counted in a final '+N more' line."""
    lines = [" ".join(str(l).split()) for l in lines if str(l).strip()]
    header = " ".join(header.split())
    out = [header] if header else []
    used = _nbytes(header) if header else -1   # -1: no newline before line 1
    for n, line in enumerate(lines):
        remaining = len(lines) - n - 1
        more = f"\n+{remaining} more on phone" if remaining else ""
        room = budget - used - 1 - _nbytes(more)  # 1 = newline
        if _nbytes(line) <= room:
            out.append(line)
            used += 1 + _nbytes(line)
            continue
        if room >= 24:   # worth a shortened line
            cut = line
            while _nbytes(cut + "…") > room:
                cut = cut[:-1]
            out.append(cut.rstrip() + "…")
            used += 1 + _nbytes(out[-1])
            remaining_after = len(lines) - n - 1
            if remaining_after:
                out.append(f"+{remaining_after} more on phone")
        else:
            out.append(f"+{len(lines) - n} more on phone")
        break
    return "\n".join(out)


def compose(digest: str, blocks: Iterable[str]) -> List[str]:
    """Digest first, then HTML blocks, packed into as few messages as fit.
    Each block must be self-contained HTML (tags closed inside the block)."""
    messages: List[str] = []
    current = esc(digest) + "\n" + SEPARATOR
    pieces: List[str] = []
    for block in blocks:
        block = block.strip()
        if block:
            pieces.extend(_split_block(block, TELEGRAM_MAX_CHARS - 100))
    for piece in pieces:
        if len(current) + 2 + len(piece) > TELEGRAM_MAX_CHARS:
            messages.append(current)
            current = piece
        else:
            current += "\n\n" + piece
    messages.append(current)
    return messages


def _split_block(block: str, limit: int) -> List[str]:
    """Split an oversized block at line boundaries, never inside a tag pair:
    every line of a block is self-contained HTML except <pre> sections, which
    are re-opened and closed around each chunk."""
    if len(block) <= limit:
        return [block]
    chunks: List[str] = []
    current = ""
    in_pre = False
    for line in block.split("\n"):
        opens, closes = line.count("<pre>"), line.count("</pre>")
        candidate = (current + "\n" + line) if current else line
        if len(candidate) + (6 if in_pre else 0) > limit and current:
            chunks.append(current + ("</pre>" if in_pre else ""))
            current = ("<pre>" if in_pre else "") + line
        else:
            current = candidate
        while len(current) > limit:          # a single giant line
            cut = limit - (6 if in_pre or opens > closes else 0)
            chunks.append(current[:cut] + ("</pre>" if in_pre or opens > closes else ""))
            current = ("<pre>" if in_pre or opens > closes else "") + current[cut:]
        if opens > closes:
            in_pre = True
        elif closes > opens:
            in_pre = False
    if current:
        chunks.append(current)
    return chunks


class Telegram:
    def __init__(self, token: Optional[str] = None, chat_id: Optional[str] = None):
        self.token = (token or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip().strip("'\"")
        self.chat_id = (chat_id or os.getenv("TELEGRAM_CHAT_ID") or "").strip().strip("'\"")

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat_id)

    def _post(self, method: str, data: bytes, content_type: str) -> dict:
        # The token is part of the URL: never let it reach logs or errors.
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{self.token}/{method}",
            data=data, headers={"Content-Type": content_type})
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                if e.code == 429 or e.code >= 500:      # rate limit / server trouble
                    if attempt < 3:
                        time.sleep(2 * (attempt + 1))
                        continue
                return self._http_error(method, e)
            except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
                # Dropped or reset connection: transient, try again.
                if attempt < 3:
                    time.sleep(2 * (attempt + 1))
                    continue
                reason = getattr(e, "reason", e)
                raise RuntimeError(f"Telegram {method} failed: {type(reason).__name__}") from None
        raise RuntimeError(f"Telegram {method} failed")

    @staticmethod
    def _http_error(method: str, e) -> dict:
        try:
            detail = json.load(e).get("description", "")
        except Exception:
            detail = ""
        raise RuntimeError(f"Telegram {method} failed: HTTP {e.code} {detail}") from None

    def send_html(self, text: str, silent: bool = False) -> None:
        data = urllib.parse.urlencode({
            "chat_id": self.chat_id, "text": text, "parse_mode": "HTML",
            "link_preview_options": json.dumps({"is_disabled": True}),
            "disable_notification": json.dumps(silent),
        }).encode()
        try:
            self._post("sendMessage", data, "application/x-www-form-urlencoded")
        except RuntimeError as e:
            if "can't parse entities" not in str(e):
                raise
            # Malformed HTML from upstream: fall back to plain text rather
            # than losing the answer.
            plain = urllib.parse.urlencode({
                "chat_id": self.chat_id, "text": html.unescape(_strip_tags(text)),
                "disable_notification": json.dumps(silent)}).encode()
            self._post("sendMessage", plain, "application/x-www-form-urlencoded")

    def send_document(self, filename: str, content: str, caption: str = "",
                      silent: bool = False) -> None:
        boundary = uuid.uuid4().hex
        parts = []
        for name, value in (("chat_id", self.chat_id), ("caption", caption[:1000]),
                            ("disable_notification", json.dumps(silent))):
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n')
        head = (f'--{boundary}\r\nContent-Disposition: form-data; name="document"; '
                f'filename="{filename}"\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n')
        body = "".join(parts).encode() + head.encode() + content.encode("utf-8") + \
            f"\r\n--{boundary}--\r\n".encode()
        self._post("sendDocument", body, f"multipart/form-data; boundary={boundary}")

    def deliver(self, digest: str, blocks: Iterable[str],
                attachments: Sequence[tuple] = ()) -> int:
        """Send the digest+blocks message(s), then any (filename, text)
        attachments. Returns the number of messages sent.

        The watch shows the newest notification, silent or not. So when the
        answer needs several messages or carries a file, those go first
        (silently) and the digest alone goes last: it is always what the
        watch shows, and it sits at the bottom of the chat."""
        messages = compose(digest, blocks)
        extras = len(messages) > 1 or bool(attachments)
        for m in messages:
            self.send_html(m, silent=extras)
        for filename, content in attachments:
            self.send_document(filename, content, silent=True)
        if extras and digest.strip():
            self.send_html(esc(digest))
            return len(messages) + len(attachments) + 1
        return len(messages) + len(attachments)


def _strip_tags(text: str) -> str:
    import re
    return re.sub(r"</?[a-zA-Z][^>]*>", "", text)
