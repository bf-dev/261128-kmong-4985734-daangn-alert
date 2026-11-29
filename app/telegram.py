"""Telegram delivery: one photo card per new listing, with the post link.

The card mirrors the layout the customer is used to from their previous bot:
header (새 상품 알림 / 키워드 / detect time), [당근마켓], title, price, region,
post time with "(N분 전)", and the original link. Two inline buttons: the post
link and a copy-to-clipboard button.
"""
import html
import io
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from . import config

API = "https://api.telegram.org/bot{token}/{method}"
KST = timezone(timedelta(hours=9))
_send_lock = threading.Lock()
_last_send = 0.0


class TelegramError(Exception):
    pass


class TelegramRateLimit(TelegramError):
    """HTTP 429 / Too Many Requests. Retryable: it says how long to wait, not that the listing
    or the bot is bad. Callers must not consume a retry budget for it."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


def _fmt_dt(dt: datetime) -> str:
    d = dt.astimezone(KST)
    return f"{d.year}. {d.month:02d}. {d.day:02d}. {d.hour:02d}:{d.minute:02d}:{d.second:02d}"


def _fmt_rel(dt: datetime, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    sec = max(0, int((now - dt).total_seconds()))
    if sec < 60:
        return "방금 전"
    if sec < 3600:
        return f"{sec // 60}분 전"
    if sec < 86400:
        return f"{sec // 3600}시간 전"
    return f"{sec // 86400}일 전"


def fmt_price(price: int | None) -> str:
    return f"{price:,}원" if price else "가격 미정"


def build_caption(article: dict[str, Any], keyword: str, detected_at: datetime) -> str:
    title = article["title"] or "(제목 없음)"
    if len(title) > 120:
        title = title[:117] + "..."
    created = article.get("created_dt")
    lines = [
        "🔔 <b>새 상품 알림</b>",
        f"🔎 키워드: {html.escape(keyword)}",
        f"🕐 {_fmt_dt(detected_at)}",
        "",
        "🥕 <b>[당근마켓]</b>",
        "",
        f"👤 {html.escape(title)}",
        f"💰 {fmt_price(article.get('price'))}",
    ]
    if article.get("region"):
        lines.append(f"📍 {html.escape(article['region'])}")
    if created:
        lines.append(f"🕐 게시 {_fmt_dt(created)} ({_fmt_rel(created, detected_at)})")
    lines.append(f"🔗 원본 링크: {html.escape(article['url'])}")
    return "\n".join(lines)[:1024]


def build_keyboard(url: str) -> list[list[dict[str, Any]]]:
    return [
        [{"text": "게시글 열기", "url": url}],
        [{"text": "링크 복사", "copy_text": {"text": url}}],
    ]


def _call(method: str, timeout: int = 25, files: dict | None = None, **params: Any) -> dict[str, Any]:
    token = config.TELEGRAM_BOT_TOKEN
    if not token:
        raise TelegramError("TELEGRAM_BOT_TOKEN is not set")
    url = API.format(token=token, method=method)
    if "reply_markup" in params and not isinstance(params["reply_markup"], str):
        params["reply_markup"] = json.dumps(params["reply_markup"], ensure_ascii=False)
    r = requests.post(url, data=params, files=files, timeout=timeout)
    try:
        body = r.json()
    except ValueError:
        raise TelegramError(f"HTTP {r.status_code}: {r.text[:200]}")
    if not body.get("ok"):
        code = body.get("error_code")
        desc = str(body.get("description") or "")
        if code == 429 or "too many requests" in desc.lower():
            retry_after = None
            params = body.get("parameters") or {}
            try:
                retry_after = float(params.get("retry_after"))
            except (TypeError, ValueError):
                import re
                m = re.search(r"retry after (\d+)", desc, re.I)
                retry_after = float(m.group(1)) if m else None
            raise TelegramRateLimit(f"{code}: {desc}", retry_after=retry_after)
        raise TelegramError(f"{code}: {desc}")
    return body["result"]


def _pace() -> None:
    """Never more than ~2 messages/second to the same chat, and space photos out."""
    global _last_send
    with _send_lock:
        wait = 0.6 - (time.time() - _last_send)
        if wait > 0:
            time.sleep(wait)
        _last_send = time.time()


def _photo_bytes(url: str) -> bytes | None:
    if not url:
        return None
    try:
        r = requests.get(url, timeout=15, headers={"User-Agent": config.USER_AGENT})
        if r.status_code != 200 or not r.content:
            return None
        if len(r.content) > 12 * 1024 * 1024:
            return None
        data = r.content
    except requests.RequestException:
        return None
    try:
        from PIL import Image  # local import: a missing Pillow must not stop text alerts
        im = Image.open(io.BytesIO(data))
        im = im.convert("RGB")
        im.thumbnail((1280, 1280))
        out = io.BytesIO()
        im.save(out, format="JPEG", quality=88, optimize=True)
        return out.getvalue()
    except Exception:
        return None


def send_alert(article: dict[str, Any], keyword: str, chat_id: str | None = None,
               with_photo: bool = True) -> dict[str, Any]:
    """Send one listing card. Returns {'message_id':..., 'photo': bool}."""
    target = chat_id or config.TELEGRAM_CHAT_ID
    if not target:
        raise TelegramError("no chat id configured")
    detected = datetime.now(timezone.utc)
    caption = build_caption(article, keyword, detected)
    keyboard = build_keyboard(article["url"])
    _pace()
    if with_photo:
        photo = _photo_bytes(article.get("thumbnail", ""))
        if photo:
            try:
                res = _call(
                    "sendPhoto",
                    chat_id=target,
                    files={"photo": ("photo.jpg", photo, "image/jpeg")},
                    caption=caption,
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": keyboard},
                )
                return {"message_id": res.get("message_id"), "photo": True, "detected_at": detected}
            except TelegramRateLimit:
                # Rate limited, not a photo problem: never fall through to a second API call.
                raise
            except TelegramError as exc:
                # copy_text buttons are Bot API 7.11+; a 400 on markup retries once without them.
                if "button" in str(exc).lower() or "copy" in str(exc).lower():
                    simple = {"inline_keyboard": [[{"text": "게시글 열기", "url": article["url"]}]]}
                    res = _call("sendPhoto", chat_id=target,
                                files={"photo": ("photo.jpg", photo, "image/jpeg")}, caption=caption,
                                parse_mode="HTML", reply_markup={"inline_keyboard": simple["inline_keyboard"]})
                    return {"message_id": res.get("message_id"), "photo": True, "detected_at": detected}
                # Any other photo failure falls through to a text card.
    try:
        res = _call("sendMessage", chat_id=target, text=caption, parse_mode="HTML",
                    disable_web_page_preview=False, reply_markup={"inline_keyboard": keyboard})
        return {"message_id": res.get("message_id"), "photo": False, "detected_at": detected}
    except TelegramError as exc:
        if "button" in str(exc).lower() or "copy" in str(exc).lower():
            simple = [[{"text": "게시글 열기", "url": article["url"]}]]
            res = _call("sendMessage", chat_id=target, text=caption, parse_mode="HTML",
                        reply_markup={"inline_keyboard": simple})
            return {"message_id": res.get("message_id"), "photo": False, "detected_at": detected}
        raise


def send_text(text: str, chat_id: str | None = None) -> dict[str, Any]:
    target = chat_id or config.TELEGRAM_CHAT_ID
    if not target:
        raise TelegramError("no chat id configured")
    _pace()
    return _call("sendMessage", chat_id=target, text=text[:4000], parse_mode="HTML")


def get_me() -> dict[str, Any]:
    return _call("getMe", timeout=15)


def set_commands() -> None:
    try:
        _call("setMyCommands", timeout=15, commands=json.dumps(
            [{"command": "start", "description": "알림 봇 상태 확인"}]))
    except TelegramError:
        pass
