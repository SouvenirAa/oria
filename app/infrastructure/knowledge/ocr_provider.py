"""Explicit offline OCR selection; no fallback between different engines."""
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from .telemetry import measure

_cache: ContextVar[tuple[Path | None, bool]] = ContextVar("knowledge_ocr_cache", default=(None, True))


@contextmanager
def cache_policy(directory: Path | None, use_cache: bool = True):
    token = _cache.set((directory, use_cache))
    try:
        yield
    finally:
        _cache.reset(token)


def recognize(path: Path, profile: dict, scratch_dir: Path) -> dict:
    provider = profile.get("ocr_provider", "abbyy")
    kwargs = {"language": profile.get("ocr_language", "en"),
              "rotation": profile.get("ocr_rotation", 0), "scratch_dir": scratch_dir}
    with measure("ocr.provider_total", provider=provider, input_path=str(path)):
        if provider == "abbyy":
            from .abbyy_ocr import ocr_image
            directory, use_cache = _cache.get()
            return ocr_image(path, **kwargs, cache_dir=directory, use_cache=use_cache)
        if provider == "windows":
            from .ocr import ocr_image
            return ocr_image(path, **kwargs)
        if provider == "paddle_api":
            from .paddle_ocr import ocr_image
            directory, use_cache = _cache.get()
            return ocr_image(path, **kwargs, cache_dir=directory, use_cache=use_cache,
                             options=profile.get("paddle_options"))
        if provider == "qwen_api":
            from .qwen_ocr import ocr_image
            directory, use_cache = _cache.get()
            return ocr_image(path, **kwargs, cache_dir=directory, use_cache=use_cache,
                             options=profile.get("qwen_options"))
        raise ValueError("unsupported OCR provider; no implicit engine fallback")
