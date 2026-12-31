import os
from dataclasses import dataclass
from pathlib import Path


PROJECT = Path(__file__).resolve().parents[3]
LEGACY = Path(os.environ.get("TGVIDEO_LEGACY_ROOT") or Path.home() / "PycharmProjects" / "TelegramProject")
DEFAULT_RUNTIME = Path.home() / "Library" / "Application Support" / "tgVideoProject"
DEFAULT_COVERS = Path.home() / "Library" / "Caches" / "tgVideoProject" / "covers"


@dataclass(frozen=True)
class Settings:
    media_root: Path = PROJECT.parent / "tg_data"
    runtime: Path = DEFAULT_RUNTIME
    legacy_root: Path = LEGACY
    legacy_enabled: bool = True
    auto_scan: bool = True
    cache_limit: int = 2 * 1024 ** 3

    @property
    def database(self) -> Path:
        return self.runtime / "library.sqlite3"

    @property
    def covers(self) -> Path:
        if self.runtime == DEFAULT_RUNTIME:
            return DEFAULT_COVERS
        return self.runtime / "covers"
