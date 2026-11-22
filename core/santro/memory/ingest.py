"""Folder ingest: watch ``settings.ingest.folders``, chunk documents, index them semantically.

* Formats: Markdown/text, PDF (pypdf), DOCX (python-docx) and common code/config files.
* Chunks are ~800 tokens with ~100 tokens of overlap, split on paragraph/line boundaries.
* Incremental: a file is re-indexed only when its content hash changes; deleted files are
  removed from the index. Hashes live in ``kv_state`` (namespace ``ingest``).
* watchdog runs in its own thread; events are debounced into the asyncio loop.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import structlog

from santro.api.errors import SantroError
from santro.api.schemas import Settings
from santro.memory.semantic import IndexItem, SemanticIndex
from santro.storage.kv import KeyValueStore

log = structlog.get_logger(__name__)

CHUNK_TOKENS = 800
OVERLAP_TOKENS = 100
CHARS_PER_TOKEN = 4
MAX_FILE_BYTES = 10 * 1024 * 1024
DEBOUNCE_S = 2.0

TEXT_SUFFIXES = frozenset({".md", ".markdown", ".txt", ".rst", ".org", ".csv", ".log"})
CODE_SUFFIXES = frozenset(
    {".py", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".java", ".kt", ".go", ".rs", ".c", ".h",
     ".cpp", ".hpp", ".cs", ".rb", ".php", ".swift", ".sh", ".ps1", ".sql", ".toml", ".yaml",
     ".yml", ".json", ".html", ".css", ".scss", ".vue", ".svelte", ".lua", ".r", ".ipynb"}
)  # fmt: skip
SUPPORTED_SUFFIXES = TEXT_SUFFIXES | CODE_SUFFIXES | {".pdf", ".docx"}
SKIP_DIRS = frozenset(
    {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".ruff_cache",
     ".pytest_cache", "dist", "build", "target", ".idea", ".vscode", ".next", ".cache"}
)  # fmt: skip


# ----------------------------------------------------------------------------- extraction


def is_supported(path: Path) -> bool:
    return path.suffix.lower() in SUPPORTED_SUFFIXES and not any(
        part in SKIP_DIRS or (part.startswith(".") and part not in (".", ".."))
        for part in path.parts
    )


def extract_text(path: Path) -> str:
    """Plain text of a supported file (blocking; call in a worker thread)."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        return "\n\n".join((page.extract_text() or "").strip() for page in reader.pages)
    if suffix == ".docx":
        import docx

        document = docx.Document(str(path))
        return "\n\n".join(p.text for p in document.paragraphs if p.text.strip())
    return path.read_text(encoding="utf-8", errors="ignore")


def chunk_text(
    text: str, *, chunk_tokens: int = CHUNK_TOKENS, overlap_tokens: int = OVERLAP_TOKENS
) -> list[str]:
    """Split into ~``chunk_tokens`` pieces on paragraph/line boundaries, overlapping by
    ~``overlap_tokens``. Very long lines are hard-split."""
    size = chunk_tokens * CHARS_PER_TOKEN
    overlap = overlap_tokens * CHARS_PER_TOKEN
    pieces: list[str] = []
    for block in text.replace("\r\n", "\n").split("\n"):
        while len(block) > size:
            pieces.append(block[:size])
            block = block[size - overlap :]
        pieces.append(block)
    chunks: list[str] = []
    current: list[str] = []
    length = 0
    for piece in pieces:
        if length + len(piece) + 1 > size and current:
            chunk = "\n".join(current).strip()
            if chunk:
                chunks.append(chunk)
            tail: list[str] = []
            tail_len = 0
            for line in reversed(current):
                if tail_len + len(line) + 1 > overlap:
                    break
                tail.insert(0, line)
                tail_len += len(line) + 1
            current, length = tail, tail_len
        current.append(piece)
        length += len(piece) + 1
    final = "\n".join(current).strip()
    if final:
        chunks.append(final)
    return chunks


def file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def chunk_id(path: Path, index: int) -> str:
    digest = hashlib.sha1(str(path).encode(), usedforsecurity=False).hexdigest()[:16]
    return f"chk_{digest}_{index}"


def iter_files(root: Path) -> Iterator[Path]:
    if not root.is_dir():
        return
    for path in root.rglob("*"):
        try:
            if path.is_file() and is_supported(path.relative_to(root)):
                yield path
        except OSError:
            continue


def _list_files(root: Path) -> list[Path]:
    return list(iter_files(root))


def _vanished(keys: list[str], roots: list[Path]) -> list[str]:
    """Indexed files that no longer exist or are outside every configured folder."""
    return [
        key
        for key in keys
        if not any(Path(key).is_relative_to(root) for root in roots) or not Path(key).exists()
    ]


# ----------------------------------------------------------------------------- ingestor


class Ingestor:
    def __init__(
        self,
        *,
        index: SemanticIndex,
        kv: KeyValueStore,
        settings: Callable[[], Settings],
    ) -> None:
        self._index = index
        self._kv = kv
        self._settings = settings
        self._observer: Any = None
        self._queue: asyncio.Queue[Path] = asyncio.Queue()
        self._pending: set[Path] = set()
        self._worker: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.indexed_files = 0

    def folders(self) -> list[Path]:
        roots = []
        for raw in self._settings().ingest.folders:
            path = Path(raw).expanduser()
            try:
                roots.append(path.resolve())
            except OSError:
                continue
        return roots

    # ------------------------------------------------------------------ indexing

    async def index_file(self, path: Path) -> int:
        """(Re)index one file if its content changed. Returns the number of chunks written."""
        try:
            stat = await asyncio.to_thread(path.stat)
        except FileNotFoundError:
            await self.remove_file(path)
            return 0
        if stat.st_size > MAX_FILE_BYTES:
            log.info("ingest.skip_large", path=str(path), bytes=stat.st_size)
            return 0
        data = await asyncio.to_thread(path.read_bytes)
        digest = file_hash(data)
        key = str(path)
        if await self._kv.get(key) == digest:
            return 0
        try:
            text = await asyncio.to_thread(extract_text, path)
        except Exception as exc:
            log.warning("ingest.extract_failed", path=key, error=type(exc).__name__)
            return 0
        chunks = chunk_text(text)
        await self._index.delete_source_ref(key)
        items = [
            IndexItem(
                id=chunk_id(path, i),
                kind="chunk",
                text=f"[{path.name}] {chunk}",
                source="ingest",
                source_ref=key,
                content_hash=digest,
            )
            for i, chunk in enumerate(chunks)
        ]
        await self._index.upsert(items)
        await self._kv.set(key, digest)
        self.indexed_files += 1
        log.info("ingest.indexed", path=key, chunks=len(items))
        return len(items)

    async def remove_file(self, path: Path) -> None:
        key = str(path)
        await self._index.delete_source_ref(key)
        await self._kv.delete(key)

    async def scan(self) -> int:
        """Index new/changed files and drop vanished ones under every configured folder."""
        roots = self.folders()
        seen: set[str] = set()
        written = 0
        for root in roots:
            files = await asyncio.to_thread(_list_files, root)
            for path in files:
                seen.add(str(path))
                try:
                    written += await self.index_file(path)
                except SantroError as exc:
                    log.warning("ingest.unavailable", reason=exc.message)
                    return written
        known = [k for k in await self._kv.keys() if k not in seen]
        for key in await asyncio.to_thread(_vanished, known, roots):
            await self.remove_file(Path(key))
        return written

    # ------------------------------------------------------------------ watching

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._worker = asyncio.create_task(self._run(), name="ingest")
        await self._watch()

    async def restart_watch(self) -> None:
        await asyncio.to_thread(self._stop_observer)
        await self._watch()
        await self._queue.put(Path("<scan>"))

    async def _watch(self) -> None:
        roots = [r for r in self.folders() if r.is_dir()]
        if not roots:
            return
        from watchdog.events import FileSystemEvent, FileSystemEventHandler
        from watchdog.observers import Observer

        ingestor = self

        class Handler(FileSystemEventHandler):
            def on_any_event(self, event: FileSystemEvent) -> None:
                if event.is_directory:
                    return
                for raw in (event.src_path, getattr(event, "dest_path", "")):
                    if raw:
                        ingestor._enqueue_threadsafe(Path(str(raw)))

        observer = Observer()
        for root in roots:
            observer.schedule(Handler(), str(root), recursive=True)
        observer.daemon = True
        observer.start()
        self._observer = observer

    def _enqueue_threadsafe(self, path: Path) -> None:
        if self._loop is not None and is_supported(path):
            self._loop.call_soon_threadsafe(self._queue.put_nowait, path)

    async def _run(self) -> None:
        await self._safe_scan()
        while True:
            first = await self._queue.get()
            self._pending.add(first)
            await asyncio.sleep(DEBOUNCE_S)  # coalesce bursts (editors save in several steps)
            while not self._queue.empty():
                self._pending.add(self._queue.get_nowait())
            batch, self._pending = self._pending, set()
            if Path("<scan>") in batch:
                await self._safe_scan()
                continue
            for path in batch:
                try:
                    await self.index_file(path)
                except SantroError as exc:
                    log.warning("ingest.unavailable", reason=exc.message)
                except Exception:
                    log.exception("ingest.failed", path=str(path))

    async def _safe_scan(self) -> None:
        try:
            await self.scan()
        except Exception:
            log.exception("ingest.scan_failed")

    def _stop_observer(self) -> None:
        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout=5)
            self._observer = None

    async def stop(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
        await asyncio.to_thread(self._stop_observer)
