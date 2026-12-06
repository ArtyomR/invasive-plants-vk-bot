"""Тесты media/photos.py: скачивание с injectable fetch, валидация, черновики (офлайн)."""

from __future__ import annotations

import io
import random
from datetime import date
from pathlib import Path

import pytest
import requests
from PIL import Image

from invasive_bot.media.photos import (
    MAX_BYTES,
    MIN_BYTES,
    PhotoError,
    discard_drafts,
    download_photo,
    finalize_drafts,
    is_supported_image,
    save_draft,
)

_RNG = random.Random(42)


def _noise_image(fmt: str, size: int = 256) -> bytes:
    """Настоящее изображение заданного формата из случайного шума (> 10 КБ)."""
    img = Image.new("RGB", (size, size))
    img.putdata(
        [(_RNG.randrange(256), _RNG.randrange(256), _RNG.randrange(256)) for _ in range(size * size)]
    )
    buf = io.BytesIO()
    img.save(buf, fmt)
    return buf.getvalue()


@pytest.fixture(scope="module")
def png_bytes() -> bytes:
    """Валидный PNG больше 10 КБ."""
    return _noise_image("PNG")


@pytest.fixture(scope="module")
def jpeg_bytes() -> bytes:
    """Валидный JPEG больше 10 КБ."""
    return _noise_image("JPEG")


class TestDownloadPhoto:
    """download_photo: injectable fetch, alt_urls, валидация контента."""

    def test_expired_stub_falls_through_to_alt(
        self, tmp_path: Path, jpeg_bytes: bytes
    ) -> None:
        """Первая ссылка отдаёт маленькую HTML-заглушку → пробуется alt_urls (P2, ревью 1C)."""
        stub = b"<html>photo expired</html>" * 10  # < 10 КБ — валидация не пройдёт
        seen: list[str] = []

        def fetch(url: str) -> bytes:
            seen.append(url)
            return stub if url == "expired" else jpeg_bytes

        dest = tmp_path / "out.jpg"
        result = download_photo("expired", dest, fetch=fetch, alt_urls=("fresh",))
        assert result == dest
        assert seen == ["expired", "fresh"]
        assert dest.read_bytes() == jpeg_bytes

    def test_too_small_on_last_candidate_raises(self, tmp_path: Path) -> None:
        """Ошибка валидации на последнем кандидате пробрасывается как есть."""
        tiny = b"<html>stub</html>"
        with pytest.raises(PhotoError) as exc_info:
            download_photo("u", tmp_path / "x.jpg", fetch=lambda url: tiny, alt_urls=("a",))
        assert exc_info.value.code == "too_small"

    def test_success_writes_file(self, tmp_path: Path, png_bytes: bytes) -> None:
        seen: list[str] = []
        dest = tmp_path / "out.png"

        def fetch(url: str) -> bytes:
            seen.append(url)
            return png_bytes

        result = download_photo("https://cdn/fresh.jpg", dest, fetch=fetch)
        assert result == dest
        assert dest.read_bytes() == png_bytes
        assert seen == ["https://cdn/fresh.jpg"]

    def test_expired_url_falls_back_to_alt(
        self, tmp_path: Path, png_bytes: bytes
    ) -> None:
        """Первая ссылка «истекла» (fetch кидает RequestException) — alt_urls спасает."""
        dest = tmp_path / "out.png"

        def fetch(url: str) -> bytes:
            if url == "https://cdn/expired.jpg":
                raise requests.ConnectionError("404")
            return png_bytes

        result = download_photo(
            "https://cdn/expired.jpg",
            dest,
            fetch=fetch,
            alt_urls=("https://cdn/expired2.jpg", "https://cdn/fresh.jpg"),
        )
        assert result == dest
        assert dest.read_bytes() == png_bytes

    def test_fetch_returning_none_falls_back(
        self, tmp_path: Path, png_bytes: bytes
    ) -> None:
        dest = tmp_path / "out.png"

        def fetch(url: str) -> bytes | None:
            if url == "https://cdn/a.jpg":
                return None
            return png_bytes

        result = download_photo(
            "https://cdn/a.jpg", dest, fetch=fetch, alt_urls=("https://cdn/b.jpg",)
        )
        assert result == dest

    def test_all_candidates_fail(self, tmp_path: Path) -> None:
        def fetch(url: str) -> bytes:
            raise requests.HTTPError(f"сбой {url}")

        with pytest.raises(PhotoError) as exc:
            download_photo(
                "https://cdn/a.jpg",
                tmp_path / "out.png",
                fetch=fetch,
                alt_urls=("https://cdn/b.jpg",),
            )
        assert exc.value.code == "download_failed"
        assert not (tmp_path / "out.png").exists()

    def test_too_small(self, tmp_path: Path) -> None:
        data = bytes(MIN_BYTES - 1024)  # 9 КБ
        with pytest.raises(PhotoError) as exc:
            download_photo("https://cdn/tiny.jpg", tmp_path / "out.png", fetch=lambda u: data)
        assert exc.value.code == "too_small"

    def test_too_large(self, tmp_path: Path) -> None:
        data = bytes(MAX_BYTES + 1)  # > 20 МБ, дёшево через bytes()
        with pytest.raises(PhotoError) as exc:
            download_photo("https://cdn/huge.jpg", tmp_path / "out.png", fetch=lambda u: data)
        assert exc.value.code == "too_large"

    def test_unsupported_format(self, tmp_path: Path) -> None:
        data = "это точно не изображение\n".encode("utf-8") * 800  # текстовый bytes ~ 50 КБ
        with pytest.raises(PhotoError) as exc:
            download_photo("https://cdn/text.jpg", tmp_path / "out.png", fetch=lambda u: data)
        assert exc.value.code == "unsupported_format"


class TestIsSupportedImage:
    """Pillow-проверка: настоящие JPEG/PNG — True, GIF — False."""

    def _save(self, tmp_path: Path, name: str, fmt: str) -> Path:
        path = tmp_path / name
        Image.new("RGB", (3, 3), color=(10, 200, 20)).save(path, fmt)
        return path

    def test_png_true(self, tmp_path: Path) -> None:
        assert is_supported_image(self._save(tmp_path, "img.png", "PNG")) is True

    def test_jpeg_true(self, tmp_path: Path) -> None:
        assert is_supported_image(self._save(tmp_path, "img.jpg", "JPEG")) is True

    def test_gif_false(self, tmp_path: Path) -> None:
        assert is_supported_image(self._save(tmp_path, "img.gif", "GIF")) is False

    def test_missing_file_false(self, tmp_path: Path) -> None:
        assert is_supported_image(tmp_path / "nope.png") is False

    def test_text_file_false(self, tmp_path: Path) -> None:
        path = tmp_path / "fake.png"
        path.write_bytes(b"hello" * 100)
        assert is_supported_image(path) is False


class TestSaveDraft:
    """save_draft: относительный путь с '/', drafts/ внутри photos_dir, формат по содержимому."""

    def test_png_relative_path(self, cfg, png_bytes: bytes) -> None:
        rel = save_draft(cfg, 42, 1, png_bytes)
        assert "\\" not in rel and rel.startswith("drafts/")
        assert rel.endswith(".png")
        stored = cfg.photos_dir / rel
        assert stored.is_file()
        assert stored.read_bytes() == png_bytes

    def test_jpeg_extension(self, cfg, jpeg_bytes: bytes) -> None:
        rel = save_draft(cfg, 42, 2, jpeg_bytes)
        assert rel.endswith(".jpg")
        assert (cfg.photos_dir / rel).is_file()

    def test_unique_names_for_same_idx(self, cfg, png_bytes: bytes) -> None:
        rel1 = save_draft(cfg, 42, 1, png_bytes)
        rel2 = save_draft(cfg, 42, 1, png_bytes)
        assert rel1 != rel2

    def test_too_small_rejected(self, cfg) -> None:
        with pytest.raises(PhotoError) as exc:
            save_draft(cfg, 1, 1, b"\x89PNG" + bytes(100))
        assert exc.value.code == "too_small"

    def test_unsupported_rejected(self, cfg) -> None:
        data = b"plain text" * 2048  # 20 КБ текста
        with pytest.raises(PhotoError) as exc:
            save_draft(cfg, 1, 1, data)
        assert exc.value.code == "unsupported_format"


class TestFinalizeDrafts:
    """finalize_drafts: переезд в YYYY/MM, нумерация с 1, старые файлы удалены."""

    def test_moves_and_renames(self, cfg, tmp_path: Path, png_bytes: bytes) -> None:
        rels = [save_draft(cfg, 10, i, png_bytes) for i in (1, 2, 3)]
        report_date = date(2026, 12, 6)

        new_rels = finalize_drafts(cfg.photos_dir, rels, report_id=7, report_date=report_date)

        assert new_rels == [
            "2026/12/report_7_1.png",
            "2026/12/report_7_2.png",
            "2026/12/report_7_3.png",
        ]
        for rel, old in zip(new_rels, rels, strict=True):
            assert "\\" not in rel
            assert (cfg.photos_dir / rel).is_file()
            assert not (cfg.photos_dir / old).exists()

    def test_keeps_extension(self, cfg, jpeg_bytes: bytes) -> None:
        rel = save_draft(cfg, 10, 1, jpeg_bytes)
        new_rels = finalize_drafts(cfg.photos_dir, [rel], report_id=9, report_date=date(2025, 1, 15))
        assert new_rels == ["2025/01/report_9_1.jpg"]
        assert (cfg.photos_dir / new_rels[0]).is_file()


class TestDiscardDrafts:
    """discard_drafts: удаляет файлы, отсутствие — не ошибка."""

    def test_removes_and_tolerates_missing(self, cfg, png_bytes: bytes) -> None:
        rel1 = save_draft(cfg, 20, 1, png_bytes)
        rel2 = save_draft(cfg, 20, 2, png_bytes)
        missing = "drafts/draft_20_deadbeef_3.png"

        discard_drafts(cfg.photos_dir, [rel1, missing, rel2])

        assert not (cfg.photos_dir / rel1).exists()
        assert not (cfg.photos_dir / rel2).exists()
        # повторный вызов с теми же путями не падает
        discard_drafts(cfg.photos_dir, [rel1, missing, rel2])
