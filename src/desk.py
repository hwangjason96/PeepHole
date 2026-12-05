"""Questions to you on Telegram, and what happens with your answers.

  "Is this Jason?"   [Yes, it's Jason] [No]
      Yes -> that face photo is added to Jason's gallery (recognition learns
             exactly the kind of picture it was unsure about).
  "Let in 10 times. Make them familiar?"   [Add as familiar] [Ignore]
      Add -> you reply with a name -> they move from pending to familiar.

Only messages from YOUR chat (TELEGRAM_CHAT_ID) are accepted; anyone else
who finds the bot is ignored.
"""

import logging
import os
import re
import threading
import time
import uuid

import cv2

import faces

log = logging.getLogger("peephole.desk")
QUESTION_EXPIRES_S = 24 * 3600


def jpeg(image) -> bytes:
    ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 88])
    return data.tobytes() if ok else b""


class Desk:
    def __init__(self, telegram, gallery, pending):
        self.telegram = telegram
        self.gallery = gallery              # the SAME Gallery the face worker uses
        self.pending = pending              # letin.PendingVisitors
        self.questions = {}                 # id -> what we asked
        self.awaiting_name = None           # pending visitor id, while asking a name
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.telegram is not None and self.telegram.enabled

    def _ask(self, image, caption, buttons_for, info) -> None:
        qid = uuid.uuid4().hex[:8]
        info["at"] = time.time()
        message = self.telegram.send_photo(jpeg(image), caption, buttons_for(qid))
        if message:
            info["message_id"] = message.get("message_id") if isinstance(message, dict) else None
            with self._lock:
                self.questions[qid] = info
            log.info("asked on Telegram: %s", caption.splitlines()[0])

    # ---- questions ----------------------------------------------------------
    def ask_maybe(self, name, score, emb, crop) -> None:
        """A face in the unsure band: ask whether it's really `name`."""
        if not self.enabled or crop is None:
            return
        self._ask(crop, f"🤔 Is this {name}?\n(match {score:.2f}: not sure enough to decide)",
                  lambda q: [[(f"Yes, it's {name}", f"y:{q}"), ("No", f"n:{q}")]],
                  {"kind": "maybe", "name": name, "emb": emb, "crop": crop})

    def ask_promote(self, pid, count) -> None:
        """A pending visitor reached the let-in count: make them familiar?"""
        if not self.enabled:
            return
        crop = self.pending.best_crop(pid)
        if crop is None:
            return
        self._ask(crop, f"🚪 This person has been let in {count} times.\n"
                        "Add them as a familiar face?",
                  lambda q: [[("Add as familiar", f"a:{q}"), ("Ignore", f"i:{q}")]],
                  {"kind": "promote", "pid": pid})
        self.pending.mark_asked(pid)

    # ---- answers ------------------------------------------------------------
    def run_forever(self) -> None:
        """Background thread: wait for your button taps and replies."""
        offset = 0
        while True:
            for update in self.telegram.updates(offset):
                offset = update["update_id"] + 1
                try:
                    self._handle(update)
                except Exception:
                    log.exception("could not handle a Telegram update")
            if not self.enabled:
                time.sleep(60)

    def _mine(self, chat) -> bool:
        return str(chat.get("id")) == str(self.telegram.chat_id)

    def _handle(self, update) -> None:
        if "callback_query" in update:                  # a button tap
            cq = update["callback_query"]
            if not self._mine(cq.get("message", {}).get("chat", {})):
                return
            action, _, qid = cq.get("data", "").partition(":")
            with self._lock:
                info = self.questions.pop(qid, None)
            if info is None or time.time() - info["at"] > QUESTION_EXPIRES_S:
                self.telegram.answer_button(cq["id"], "This question has expired.")
                return
            reply = self._answer(action, info)
            self.telegram.answer_button(cq["id"], reply)
            if info.get("message_id"):
                self.telegram.edit_caption(info["message_id"], reply)
        elif "message" in update:                       # a text reply
            msg = update["message"]
            if self._mine(msg.get("chat", {})) and self.awaiting_name:
                self._name_given(msg.get("text", "").strip())

    def _answer(self, action, info) -> str:
        if info["kind"] == "maybe":
            name = info["name"]
            if action == "y":
                self._learn(name, info["emb"], info["crop"], "ask")
                return f"✅ Thanks, added to {name}'s photos."
            return f"👍 OK, not {name}. Nothing learned."
        if action == "a":
            self.awaiting_name = info["pid"]
            self.telegram.send_text("What's their name? Reply with one word "
                                    "(letters, numbers, _ or -).")
            return "Waiting for a name..."
        return "👍 OK, I won't ask about them again."

    def _name_given(self, text) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,30}", text):
            self.telegram.send_text("Please reply with ONE word: letters, numbers, _ or -.")
            return
        pid, self.awaiting_name = self.awaiting_name, None
        embs = self.pending.embeddings(pid)
        self.pending.promote(pid, faces.FACES_DIR, text)
        for e in embs:
            self.gallery.add(text, e)
        self.gallery.save()
        log.info("new familiar person from let-ins: %s (%d photos)", text, len(embs))
        self.telegram.send_text(f"✅ {text} is now familiar ({len(embs)} photos).")

    def _learn(self, name, emb, crop, tag) -> None:
        """Add one confirmed face to a familiar person (gallery + photo file,
        so tools/enroll.py keeps it in future rebuilds)."""
        folder = os.path.join(faces.FACES_DIR, name)
        os.makedirs(folder, mode=0o700, exist_ok=True)
        path = os.path.join(folder, f"{tag}_{time.strftime('%Y%m%d-%H%M%S')}.jpg")
        cv2.imwrite(path, crop, [cv2.IMWRITE_JPEG_QUALITY, 92])
        os.chmod(path, 0o600)
        self.gallery.add(name, emb)
        self.gallery.save()
        log.info("learned a new photo of %s from your answer", name)
