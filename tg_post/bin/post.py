#!/usr/bin/env python3
"""Пост в Telegram из markdown-файла.

Картинки из ![](path) уходят одним альбомом, **жирный** остаётся жирным.
Чаты задаются id, @username или словом «избранное». Тема форума — chat/id,
как в t.me/radio_danang/37560. Последний аргумент — markdown-файл.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import time
from io import BytesIO
from pathlib import Path

from PIL import Image, UnidentifiedImageError

SAVED = {"избранное", "saved", "me", "self"}
SIDE_SUM_LIMIT = 10000
FILE_LIMIT = 10_000_000


def gunescape(text):
    out = []
    i = 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text):
            out.append(text[i + 1])
            i += 2
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def parse_call_output(raw):
    # gdbus wraps the JSON in single quotes, or in double quotes when the text contains an apostrophe
    raw = raw.strip()
    if (len(raw) >= 5 and raw[0] == "(" and raw[-1] == ")"
            and raw[1] in "'\"" and raw[-3] == raw[1] and raw[-2] == ","):
        return json.loads(gunescape(raw[2:-3]))
    raise RuntimeError("unexpected gnomegram reply")


def call(method, params, timeout=300):
    arg = json.dumps(params, ensure_ascii=False).replace("\\", "\\\\")
    proc = subprocess.run(
        ["gdbus", "call", "--session",
         "--dest", "org.gnomegram.Service",
         "--object-path", "/org/gnomegram/Service",
         "--method", "org.gnomegram.Service.Call",
         method, arg],
        capture_output=True, text=True, timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"gdbus exit {proc.returncode}")
    data = parse_call_output(proc.stdout)
    if isinstance(data, dict) and data.get("@type") == "error":
        raise RuntimeError(data.get("message") or "telegram error")
    return data


def utf16_len(text):
    return len(text.encode("utf-16-le")) // 2


def parse_markdown(text):
    images = []
    lines = []
    seen_text = False
    for line in text.splitlines():
        if line.startswith("![](") and line.endswith(")"):
            images.append(line[4:-1])
            continue
        if not seen_text and not line.strip():
            continue
        seen_text = True
        lines.append(line)
    source = "\n".join(lines).strip("\n")
    parts = []
    entities = []
    i = 0
    while True:
        start = source.find("**", i)
        if start < 0:
            parts.append(source[i:])
            break
        end = source.find("**", start + 2)
        if end < 0:
            parts.append(source[i:])
            break
        parts.append(source[i:start])
        bold = source[start + 2:end]
        offset = utf16_len("".join(parts))
        parts.append(bold)
        entities.append({
            "@type": "textEntity",
            "offset": offset,
            "length": utf16_len(bold),
            "type": {"@type": "textEntityTypeBold"},
        })
        i = end + 2
    return images, "".join(parts), entities


def decode_with_ffmpeg(path):
    # shortcut: HEIC and other files Pillow cannot open, needs ffmpeg
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-frames:v", "1",
         "-f", "image2pipe", "-vcodec", "png", "pipe:1"],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(err or f"ffmpeg failed on {path}")
    return Image.open(BytesIO(proc.stdout))


def load_image(path):
    try:
        image = Image.open(path)
        image.load()
    except UnidentifiedImageError:
        image = decode_with_ffmpeg(path)
    return image.convert("RGB")


def fit_telegram(image):
    width, height = image.size
    if width + height > SIDE_SUM_LIMIT:
        scale = (SIDE_SUM_LIMIT - 10) / (width + height)
        width = max(1, round(width * scale))
        height = max(1, round(height * scale))
        while width + height > SIDE_SUM_LIMIT:
            if width >= height and width > 1:
                width -= 1
            elif height > 1:
                height -= 1
            else:
                break
        image = image.resize((width, height), Image.Resampling.LANCZOS)
    if min(image.size) and max(image.size) / min(image.size) > 20:
        raise RuntimeError(f"{image.size[0]}x{image.size[1]} is too wide for Telegram")
    return image


def save_jpeg(image, dest):
    quality = 85
    while True:
        image.save(dest, "JPEG", quality=quality, optimize=True)
        if dest.stat().st_size <= FILE_LIMIT or quality <= 50:
            break
        quality -= 10
    if dest.stat().st_size > FILE_LIMIT:
        raise RuntimeError(f"{dest.name} is over 10MB")


def forum_topic_id(token, text):
    # the number in t.me/chat/<id> is TDLib forum_topic_id, not a message id
    topic_id = int(text)
    if topic_id <= 0 or topic_id > 2**31 - 1:
        raise RuntimeError(f"{token}: forum topic id must fit in 32 bits")
    return topic_id


def split_target(token):
    raw = token.strip()
    lower = raw.lower()
    for prefix in ("https://", "http://"):
        if lower.startswith(prefix):
            raw = raw[len(prefix):]
            lower = raw.lower()
            break
    for prefix in ("t.me/", "telegram.me/"):
        if lower.startswith(prefix):
            raw = raw[len(prefix):]
            break
    parts = [part for part in raw.strip("/").split("/") if part]
    if len(parts) == 1:
        return parts[0], None
    if (len(parts) == 3 and parts[0].lower() == "c"
            and parts[1].isdigit() and parts[2].isdigit()):
        return "-100" + parts[1], forum_topic_id(token, parts[2])
    if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
        raise RuntimeError(
            f"{token}: link to a post inside a topic; pass {parts[0]}/{parts[1]}"
        )
    if len(parts) == 2 and parts[1].isdigit():
        return parts[0], forum_topic_id(token, parts[1])
    raise RuntimeError(f"{token}: expected chat or chat/topic")


def resolve_chat(token):
    if token.lstrip("-").isdigit():
        return int(token)
    if token.casefold() in SAVED:
        return int(call("me", {})["id"])
    username = token[1:] if token.startswith("@") else token
    chat = call("tdlib", {"@type": "searchPublicChat", "username": username})
    return int(chat["id"])


def formatted(text, entities):
    return {"@type": "formattedText", "text": text, "entities": entities}


def photo_content(path, caption, entities):
    item = {
        "@type": "inputMessagePhoto",
        "photo": {
            "@type": "inputPhoto",
            "photo": {"@type": "inputFileLocal", "path": str(path)},
        },
    }
    if caption:
        item["caption"] = formatted(caption, entities)
    return item


def with_topic(payload, topic_id):
    if topic_id:
        payload["topic_id"] = {
            "@type": "messageTopicForum",
            "forum_topic_id": topic_id,
        }
    return payload


def send_post(chat_id, topic_id, jpegs, caption, entities):
    if not jpegs:
        return call("tdlib", with_topic({
            "@type": "sendMessage",
            "chat_id": chat_id,
            "input_message_content": {
                "@type": "inputMessageText",
                "text": formatted(caption, entities),
            },
        }, topic_id))
    if len(jpegs) == 1:
        return call("tdlib", with_topic({
            "@type": "sendMessage",
            "chat_id": chat_id,
            "input_message_content": photo_content(jpegs[0], caption, entities),
        }, topic_id))
    if len(jpegs) > 10:
        raise RuntimeError("Telegram allows at most 10 photos in one post")
    contents = [
        photo_content(path, caption if i == 0 else "", entities if i == 0 else [])
        for i, path in enumerate(jpegs)
    ]
    return call("tdlib", with_topic({
        "@type": "sendMessageAlbum",
        "chat_id": chat_id,
        "input_message_contents": contents,
    }, topic_id))


def recent_messages(chat_id, topic_id):
    if not topic_id:
        return call("chat.history", {"chat_id": chat_id, "limit": 20})
    # chat.history is the general topic; a forum topic has its own history
    return call("tdlib", {
        "@type": "getForumTopicHistory",
        "chat_id": chat_id,
        "forum_topic_id": topic_id,
        "from_message_id": 0,
        "offset": 0,
        "limit": 20,
    })


def wait_delivered(chat_id, topic_id, sent_ids, caption, timeout=360):
    # sendMessage returns before TDLib reads the files, so the jpegs must stay until this passes
    sent_ids = set(sent_ids)
    deadline = time.time() + timeout
    while time.time() < deadline:
        hist = recent_messages(chat_id, topic_id)
        by_id = {message["id"]: message for message in hist.get("messages") or []}
        for message_id in sent_ids:
            message = by_id.get(message_id)
            if message is None:
                continue
            state = message.get("sending_state") or {}
            if state.get("@type") == "messageSendingStateFailed":
                raise RuntimeError((state.get("error") or {}).get("message") or "send failed")
        for message in hist.get("messages") or []:
            if message.get("sending_state"):
                continue
            content = message.get("content") or {}
            found = (content.get("caption") or content.get("text") or {}).get("text")
            if found == caption:
                return message
        time.sleep(1)
    raise RuntimeError("timed out waiting for Telegram to accept the post")


def prepare(md_path, directory):
    images, caption, entities = parse_markdown(md_path.read_text())
    if not images and not caption:
        raise RuntimeError(f"{md_path} has no text and no images")
    if utf16_len(caption) > 1024:
        raise RuntimeError(f"caption is {utf16_len(caption)} characters, Telegram allows 1024")
    jpegs = []
    for index, rel in enumerate(images, 1):
        source = Path(rel)
        if not source.is_absolute():
            source = md_path.parent / source
        if not source.exists():
            raise FileNotFoundError(source)
        dest = directory / f"{index:02d}.jpg"
        save_jpeg(fit_telegram(load_image(source)), dest)
        jpegs.append(dest)
    return jpegs, caption, entities


def deliver(chat_id, topic_id, jpegs, caption, entities):
    sent = send_post(chat_id, topic_id, jpegs, caption, entities)
    sent_messages = sent.get("messages") or [sent]
    delivered = wait_delivered(
        chat_id, topic_id, [message["id"] for message in sent_messages], caption,
    )
    got = (delivered.get("content") or {}).get("caption") or (delivered.get("content") or {}).get("text") or {}
    if got.get("text") != caption:
        raise RuntimeError("sent caption does not match the markdown text")
    got_bold = [e for e in got.get("entities") or [] if (e.get("type") or {}).get("@type") == "textEntityTypeBold"]
    if len(got_bold) != len(entities):
        raise RuntimeError("bold formatting was not kept")
    where = f"{chat_id}/{topic_id}" if topic_id else str(chat_id)
    print(f"sent {len(sent_messages)} to {where}")


def post(chat_tokens, md_path):
    c = Path.home() / ".cache"
    c.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="tgpost-", dir=c))
    failed = 0
    try:
        jpegs, caption, entities = prepare(Path(md_path), tmp)
        for token in chat_tokens:
            try:
                chat_token, topic_id = split_target(token)
                deliver(resolve_chat(chat_token), topic_id, jpegs, caption, entities)
            except (OSError, RuntimeError, UnidentifiedImageError) as err:
                print(f"{token}: {err}", file=sys.stderr)
                failed += 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return 1 if failed else 0

def self_check():
    images, text, entities = parse_markdown(
        "![](a.png)\n\n**Цена**\n\nещё\n"
    )
    assert images == ["a.png"]
    assert text == "Цена\n\nещё"
    assert entities == [{
        "@type": "textEntity",
        "offset": 0,
        "length": 4,
        "type": {"@type": "textEntityTypeBold"},
    }]
    quoted = '(' + json.dumps('{"note":"can\'t"}') + ',)'
    assert parse_call_output(quoted) == {"note": "can't"}
    plain = "('{\"ok\":true}',)"
    assert parse_call_output(plain) == {"ok": True}
    wide = Image.new("RGB", (8000, 4000), (1, 2, 3))
    fitted = fit_telegram(wide)
    assert sum(fitted.size) <= SIDE_SUM_LIMIT
    assert fitted.getpixel((0, 0)) == (1, 2, 3)
    assert split_target("radio_danang/37560") == ("radio_danang", 37560)
    assert split_target("@radio_danang/37560") == ("@radio_danang", 37560)
    assert split_target("-100123/2") == ("-100123", 2)
    assert split_target("https://t.me/radio_danang/37560") == ("radio_danang", 37560)
    assert split_target("t.me/c/123/37560") == ("-100123", 37560)
    assert split_target("избранное") == ("избранное", None)
    try:
        split_target("radio_danang/37560/99")
    except RuntimeError as err:
        assert "radio_danang/37560" in str(err)
    else:
        raise AssertionError("post link was accepted as a topic")


def main(argv):
    if argv[1:] == ["--check"]:
        self_check()
        return 0
    if len(argv) < 3:
        print("usage: post.py CHAT [CHAT ...] MARKDOWN", file=sys.stderr)
        print("CHAT is a chat id, @username, избранное, or chat/topic", file=sys.stderr)
        return 2
    try:
        return post(argv[1:-1], argv[-1])
    except (OSError, RuntimeError, UnidentifiedImageError) as err:
        print(err, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
