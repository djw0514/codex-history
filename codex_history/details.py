"""Opt-in local image and tool inspection. Never fetch remote URLs or execute commands."""

import base64
from dataclasses import dataclass
from io import BytesIO
import json
from pathlib import Path
import sqlite3

from .storage import _events, read_db
from .privacy import redact

MAX_IMAGE_BYTES = 24 * 1024 * 1024


@dataclass(frozen=True)
class ImageRef:
    label: str
    source: str

    def thumbnail(self, size):
        from PIL import Image, ImageOps
        if self.source.startswith("data:image/"):
            header, _, encoded = self.source.partition(",")
            if not header.endswith(";base64") or len(encoded) > MAX_IMAGE_BYTES * 4 // 3:
                raise ValueError("图片编码不受支持或附件大于 24 MiB。")
            raw = base64.b64decode(encoded, validate=True)
        else:
            path = Path(self.source)
            if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
                raise ValueError("仅可预览本机图片。")
            if path.suffix.lower() not in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"):
                raise ValueError("不支持的图片格式。")
            with path.open("rb") as stream:
                raw = stream.read(MAX_IMAGE_BYTES + 1)
        if len(raw) > MAX_IMAGE_BYTES:
            raise ValueError("附件大于 24 MiB。")
        with Image.open(BytesIO(raw), formats=["PNG", "JPEG", "WEBP", "GIF", "BMP"]) as image:
            if image.width * image.height > 40_000_000:
                raise ValueError("图片超过 4000 万像素，无法安全预览。")
            image.thumbnail(size)
            return ImageOps.exif_transpose(image).convert("RGBA")


def _items(record):
    found = False
    if not record.get("legacy"):
        try:
            with read_db("thread_history", record["dbdir"]) as db:
                for raw, in db.execute(
                    "SELECT item_json FROM thread_items WHERE thread_id=? "
                    "AND item_type NOT IN ('agentMessage','reasoning') ORDER BY rollout_ordinal",
                    (record["id"],),
                ):
                    try:
                        item = json.loads(raw)
                    except (ValueError, TypeError, RecursionError):
                        continue
                    if isinstance(item, dict):
                        found = True
                        yield item
        except (OSError, sqlite3.Error):
            pass
    if not found and record.get("file"):
        for kind, item in _events(record["file"], record["id"]):
            if kind == "response_item" and item.get("type") in ("function_call", "custom_tool_call"):
                yield {"type": "functionCall", "tool": item.get("name"), "status": "旧版记录"}
            elif kind == "event_msg" and item.get("type") == "user_message":
                images = item.get("images") or []
                local = item.get("local_images") or []
                if isinstance(images, list) and isinstance(local, list):
                    yield {"type": "userMessage", "content": [
                        *({"type": "image", "url": image} for image in images),
                        *({"type": "localImage", "path": path} for path in local),
                    ]}


def inspect_items(record):
    if record.get("snapshot"):
        from .archives import read_entry
        return [], read_entry(record).get("tools", []), []
    images, tools, files = [], [], []
    for item in _items(record):
        kind = item.get("type")
        if kind == "userMessage" and isinstance(item.get("content"), list):
            for element in item["content"]:
                if not isinstance(element, dict) or element.get("type") not in ("image", "localImage"):
                    continue
                ref = element.get("url") or element.get("path") or element.get("image_url")
                if isinstance(ref, str):
                    images.append(_image(ref, len(images)))
        elif kind == "imageView" and isinstance(item.get("path"), str):
            images.append(_image(item["path"], len(images)))
        elif kind == "imageGeneration" and isinstance(item.get("result"), str):
            ref = item["result"]
            images.append(_image(ref if ref.startswith("data:") else "data:image/png;base64," + ref,
                                 len(images)))
        elif kind in ("commandExecution", "mcpToolCall", "dynamicToolCall", "fileChange",
                      "webSearch", "collabAgentToolCall", "functionCall", "hookPrompt"):
            fields = [str(kind), str(item.get("status") or "")]
            for name in ("server", "tool", "command", "query", "cwd", "exitCode", "durationMs"):
                if item.get(name) is not None:
                    fields.append(f"{name}  {str(item[name])[:2000]}")
            if kind == "fileChange" and isinstance(item.get("changes"), list):
                for change in item["changes"]:
                    if isinstance(change, dict) and isinstance(change.get("path"), str):
                        filename = redact(change["path"])
                        fields.append(filename)
                        if item.get("status") == "completed":
                            files.append(filename)
            tools.append(redact("\n".join(filter(None, fields))))
    return images, tools, list(dict.fromkeys(files))


def _image(source, index):
    local = not source.startswith(("data:", "https:", "http:"))
    label = Path(source).name if local else "消息图片"
    return ImageRef(f"{index + 1}  {label[:95]}", source)
