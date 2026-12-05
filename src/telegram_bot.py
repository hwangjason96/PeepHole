"""Send messages and photos to your phone through your Telegram bot.

Needs two settings in ~/.config/peephole/secrets.env:
  TELEGRAM_BOT_TOKEN  from @BotFather (a password for the bot: never share it)
  TELEGRAM_CHAT_ID    who to message (found once with tools/telegram_setup.py)

The token is part of every request URL, and Python error messages include
the URL. So errors are logged by their TYPE only, never their text.
"""

import json
import logging
import os

import requests

log = logging.getLogger("peephole.telegram")
API = "https://api.telegram.org/bot{token}/{method}"


class Telegram:
    def __init__(self, token: str = None, chat_id: str = None):
        self.token = (token or os.environ.get("TELEGRAM_BOT_TOKEN", "")).strip()
        self.chat_id = (chat_id or os.environ.get("TELEGRAM_CHAT_ID", "")).strip()

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    def _call(self, method: str, data: dict, files: dict = None, timeout: float = 30,
              with_chat: bool = True):
        """Returns Telegram's "result" (truthy) on success, None on failure."""
        if not self.enabled:
            return None
        try:
            reply = requests.post(API.format(token=self.token, method=method),
                                  data={**({"chat_id": self.chat_id} if with_chat else {}),
                                        **data},
                                  files=files, timeout=timeout)
            body = reply.json()
            if not body.get("ok"):
                # Telegram's own description is safe to log (it has no token)
                log.warning("Telegram refused %s: %s", method, body.get("description"))
                return None
            return body.get("result", True) or True
        except (requests.RequestException, ValueError) as e:
            log.warning("could not reach Telegram (%s)", type(e).__name__)
            return None

    def send_text(self, text: str):
        return self._call("sendMessage", {"text": text})

    def send_photo(self, jpeg: bytes, caption: str, buttons=None):
        """buttons: rows of (label, data), e.g. [[("Yes", "y:1"), ("No", "n:1")]].
        Tapping a button sends `data` back to us (see updates())."""
        data = {"caption": caption}
        if buttons:
            data["reply_markup"] = json.dumps({"inline_keyboard": [
                [{"text": label, "callback_data": value} for label, value in row]
                for row in buttons]})
        return self._call("sendPhoto", data,
                          files={"photo": ("door.jpg", jpeg, "image/jpeg")})

    def updates(self, offset: int, wait_s: int = 50) -> list:
        """New button taps and messages (long polling: Telegram holds the
        request open until something arrives or wait_s passes)."""
        result = self._call("getUpdates", {"offset": offset, "timeout": wait_s},
                            timeout=wait_s + 15, with_chat=False)
        return result if isinstance(result, list) else []

    def answer_button(self, callback_id: str, text: str) -> None:
        """The small pop-up on your phone after tapping a button."""
        self._call("answerCallbackQuery", {"callback_query_id": callback_id,
                                           "text": text}, with_chat=False)

    def edit_caption(self, message_id: int, caption: str) -> None:
        """Replace a photo's caption (and remove its buttons)."""
        self._call("editMessageCaption", {"message_id": message_id, "caption": caption})
