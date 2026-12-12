"""One bounded media worker per distinct live source, shared by viewers."""
import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path

import psutil

from .capabilities import detect_pi_model
from .event_stream import event_session_valid

MAX_BOX = 4 * 1024 * 1024


async def fragments(reader: asyncio.StreamReader) -> AsyncIterator[bytes]:
    pending = bytearray()
    while True:
        header = await reader.readexactly(8)
        size = int.from_bytes(header[:4], "big")
        if size < 8 or len(pending) + size > MAX_BOX:
            raise ValueError("Invalid media fragment size")
        pending.extend(header)
        pending.extend(await reader.readexactly(size - 8))
        if header[4:] in (b"moov", b"mdat"):
            yield bytes(pending)
            pending.clear()


class LiveSource:
    def __init__(self) -> None:
        self.init = b""
        self.viewers: set[asyncio.Queue[bytes]] = set()
        self.idle: asyncio.TimerHandle | None = None
        self.task: asyncio.Task[None] | None = None

    async def run(self, config: dict) -> None:
        process = None
        try:
            process = await asyncio.create_subprocess_exec(
                "/usr/bin/python3", str(Path(__file__).with_name("live_worker.py")),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            assert process.stdin and process.stdout
            process.stdin.write(json.dumps(config).encode())
            await process.stdin.drain()
            process.stdin.close()
            stream = fragments(process.stdout)
            self.init = await asyncio.wait_for(anext(stream), 15)
            self.broadcast(self.init)
            while True:
                self.broadcast(await asyncio.wait_for(anext(stream), 12))
        except (OSError, asyncio.IncompleteReadError, TimeoutError, ValueError):
            pass
        finally:
            self.broadcast(b"")
            if process is not None and process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.communicate()

    def broadcast(self, fragment: bytes) -> None:
        for queue in list(self.viewers):
            if queue.full():
                self.viewers.remove(queue)
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(b"")
            else:
                queue.put_nowait(fragment)

    def subscribe(self, token: str) -> AsyncIterator[bytes]:
        if self.idle:
            self.idle.cancel()
        queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=3)
        self.viewers.add(queue)
        if self.init:
            queue.put_nowait(self.init)

        async def read() -> AsyncIterator[bytes]:
            try:
                check_at = 0.0
                while fragment := await queue.get():
                    now = asyncio.get_running_loop().time()
                    if now >= check_at:
                        if not await asyncio.to_thread(event_session_valid, token):
                            return
                        check_at = now + 10
                    yield fragment
            finally:
                self.viewers.discard(queue)
                if not self.viewers and self.task:
                    self.idle = asyncio.get_running_loop().call_later(15, self.task.cancel)

        return read()


class LivePool:
    def __init__(self) -> None:
        model = detect_pi_model() or ""
        self.limit = 1 if "Raspberry Pi 3" in model else 2 if "Raspberry Pi" in model else 4
        self.ceiling = self.limit
        self.sources: dict[bytes, LiveSource] = {}
        self.spare_samples = 0
        psutil.cpu_percent()

    def adjust(self, cpu: float, available_mb: float, healthy: bool) -> None:
        if available_mb < 96 or cpu >= 95:
            self.limit = 0
        elif cpu >= 80 or available_mb < 192 or not healthy:
            self.limit = min(self.limit, 1)
        elif cpu < 65 and available_mb >= 224:
            self.spare_samples += 1
            if self.spare_samples >= 3:
                self.limit = min(self.ceiling, self.limit + 1)
                self.spare_samples = 0
            return
        self.spare_samples = 0

    def sample(self, healthy: bool) -> dict:
        cpu = psutil.cpu_percent()
        available = psutil.virtual_memory().available // (1024 * 1024)
        self.adjust(cpu, available, healthy)
        return {"cpu_percent": cpu, "available_mb": available, "live_limit": self.limit,
                "live_workers": len(self.sources)}

    def open(self, key: bytes, config: dict, token: str) -> AsyncIterator[bytes] | None:
        if self.limit < 1:
            return None
        source = self.sources.get(key)
        if source is None:
            while len(self.sources) >= self.limit:
                # A focus or layout change may replace every profile. Reclaim
                # an idle worker immediately without disturbing another viewer.
                idle = next((s for s in self.sources.values() if not s.viewers and s.idle), None)
                if idle is None or idle.task is None:
                    return None
                if idle.idle:
                    idle.idle.cancel()
                idle.task.cancel()
                self.sources = {k: s for k, s in self.sources.items() if s is not idle}
            source = LiveSource()
            self.sources[key] = source
            source.task = asyncio.create_task(source.run(config))

            def finished(task: asyncio.Task[None]) -> None:
                if self.sources.get(key) is source:
                    self.sources.pop(key, None)

            source.task.add_done_callback(finished)
        return source.subscribe(token)

    async def close(self) -> None:
        tasks = [source.task for source in self.sources.values() if source.task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
