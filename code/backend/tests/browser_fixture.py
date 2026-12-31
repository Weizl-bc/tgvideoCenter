"""仅供浏览器验收：合成素材、模拟频道，使用项目内临时目录。"""

import asyncio
import io
import math
import subprocess
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import uvicorn
from PIL import Image, ImageDraw

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from localmedia.app import create_app
from localmedia.config import Settings


class BrowserBridge:
    def __init__(self, settings, store):
        self.owned = True

    def poll(self):
        pass

    def state(self):
        return {"owned": self.owned, "running": False, "url": None, "lastSeen": None, "task": None}

    def release(self):
        self.owned = False


class BrowserTelegram:
    records = []
    payloads = {}

    def __init__(self, bridge):
        self.channel_id = "123"
        self.title = "模拟频道"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def messages(self):
        for record in self.records:
            yield record
            await asyncio.sleep(0)

    async def fetch(self, mid):
        record = next((r for r in self.records if r["id"] == mid), None)
        return record, record

    async def transfer(self, record, handle, progress):
        data = self.payloads[record["id"]]
        for offset in range(0, len(data), 65536):
            chunk = data[offset:offset + 65536]
            handle.write(chunk)
            progress(offset + len(chunk), len(data))
            await asyncio.sleep(.02)


def make_picture(index):
    image = Image.new("RGB", (800, 450))
    draw = ImageDraw.Draw(image)
    palette = [(41, 77, 117), (84, 61, 112), (36, 104, 108), (139, 73, 68)][index % 4]
    for y in range(450):
        factor = 0.65 + y / 600
        draw.line((0, y, 800, y), fill=tuple(min(255, int(c * factor + y / 8)) for c in palette))
    draw.ellipse((490, 45, 620, 175), fill=(245, 184, 123))
    for layer in range(4):
        points = [(x, int(230 + layer * 43 + 35 * math.sin(x / (90 + index * 3) + layer))) for x in range(801)]
        draw.polygon(points + [(800, 450), (0, 450)],
                     fill=tuple(max(0, int(c * (0.83 - layer * .13))) for c in palette))
    output = io.BytesIO()
    image.save(output, "JPEG", quality=88)
    return output.getvalue()


def main():
    parent = BACKEND / ".test-tmp"
    parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="browser-", dir=parent) as temp, \
         patch("localmedia.volume._mac_mountpoint", return_value=None):
        root = Path(temp)
        media = root / "media"
        media.mkdir()
        video = root / "synthetic.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24",
                        "-t", "3", "-c:v", "mpeg4", "-q:v", "5", "-y", str(video)], check=True)
        video_data = video.read_bytes()
        for n in range(12):
            (media / f"模拟视频 {n + 1:02}.mp4").write_bytes(video_data)
        for n in range(8):
            (media / f"模拟图片 {n + 1:02}.jpg").write_bytes(make_picture(n))
        BrowserTelegram.records = []
        BrowserTelegram.payloads = {}
        for n in range(125):
            mid = str(2000 + n)
            kind = "photo" if n % 3 == 0 else "video"
            data = make_picture(n) if kind == "photo" else video_data
            BrowserTelegram.payloads[mid] = data
            BrowserTelegram.records.append({"id": mid, "media_id": "m" + mid, "grouped_id": None,
                "sent_at": "2025-01-01T00:00:00+00:00", "caption": f"模拟频道媒体 {n + 1}",
                "kind": kind, "name": None, "expected_bytes": len(data)})
        settings = Settings(media_root=media, runtime=root / "runtime", legacy_root=root / "unused",
                            legacy_enabled=False, auto_scan=False)
        app = create_app(settings, BrowserBridge, BrowserTelegram)
        original = app.router.lifespan_context

        @asynccontextmanager
        async def lifespan(application):
            async with original(application):
                _, _, library, _, jobs, _ = application.state.services
                await asyncio.to_thread(library.scan)
                jobs.submit("browser-fixture-sync", "sync")
                await jobs.task
                yield

        app.router.lifespan_context = lifespan
        uvicorn.run(app, host="127.0.0.1", port=8765, access_log=False, log_level="error")


if __name__ == "__main__":
    main()
