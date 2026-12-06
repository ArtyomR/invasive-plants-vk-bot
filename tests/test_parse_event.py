"""Тесты parse_event (разбор событий Long Poll) и FakeTransport (офлайн)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from invasive_bot.transport.base import GeoPoint, IncomingMessage, PhotoAttachment
from invasive_bot.transport.fake import FakeTransport
from invasive_bot.transport.vk_longpoll import parse_event

_KV_KEY = "longpoll"


def _photo(owner_id: int, photo_id: int, sizes: list[dict], key: str = "abc") -> dict:
    """Фото-вложение в формате VK API."""
    return {
        "type": "photo",
        "photo": {
            "owner_id": owner_id,
            "id": photo_id,
            "access_key": key,
            "sizes": sizes,
        },
    }


def _new_format_event(message: dict) -> dict:
    """Событие message_new нового формата: object={'message': ..., 'client_info': ...}."""
    return {
        "type": "message_new",
        "object": {
            "message": message,
            "client_info": {"keyboard": {"buttons": []}},
        },
        "group_id": 123456,
    }


class TestParseEventValid:
    """Валидное сообщение с двумя фото и геоточкой (строки-координаты)."""

    def make_raw(self) -> dict:
        sizes1 = [
            {"width": 75, "height": 56, "url": "https://cdn/small.jpg"},
            {"width": 607, "height": 455, "url": "https://cdn/big.jpg"},
            {"width": 130, "height": 98, "url": "https://cdn/mid.jpg"},
        ]
        sizes2 = [
            {"width": 130, "height": 87, "url": "https://cdn2/mid.jpg"},
            {"width": 1280, "height": 853, "url": "https://cdn2/max.jpg"},
        ]
        message = {
            "id": 4523,
            "date": 1_700_000_000,
            "peer_id": 100422,
            "from_id": 100422,
            "text": "Борщевик у дороги",
            "attachments": [
                _photo(100422, 7001, sizes1),
                _photo(-199851135, 7002, sizes2, key="xyz"),
            ],
            "geo": {
                "type": "point",
                "coordinates": {
                    "latitude": "55.7558",
                    "longitude": "37.6173",
                },
            },
        }
        return _new_format_event(message)

    def test_all_fields(self) -> None:
        msg = parse_event(self.make_raw())
        assert msg is not None
        assert msg.user_vk_id == 100422
        assert msg.text == "Борщевик у дороги"
        assert msg.date_utc == 1_700_000_000
        assert msg.message_id == 4523

    def test_geo_coordinates_as_strings(self) -> None:
        msg = parse_event(self.make_raw())
        assert msg is not None
        assert msg.geo == GeoPoint(latitude=55.7558, longitude=37.6173)
        assert isinstance(msg.geo.latitude, float)
        assert isinstance(msg.geo.longitude, float)

    def test_photos_max_size_selected(self) -> None:
        msg = parse_event(self.make_raw())
        assert msg is not None
        assert len(msg.photos) == 2
        # максимальный width из трёх размеров (607), не порядок в sizes
        assert msg.photos[0].url == "https://cdn/big.jpg"
        assert msg.photos[1].url == "https://cdn2/max.jpg"

    def test_photo_metadata(self) -> None:
        msg = parse_event(self.make_raw())
        assert msg is not None
        assert msg.photos[0] == PhotoAttachment(
            url="https://cdn/big.jpg", owner_id=100422, photo_id=7001, access_key="abc"
        )
        assert msg.photos[1].owner_id == -199851135
        assert msg.photos[1].photo_id == 7002
        assert msg.photos[1].access_key == "xyz"

    def test_width_tie_resolved_by_height(self) -> None:
        sizes = [
            {"width": 607, "height": 100, "url": "https://cdn/short.jpg"},
            {"width": 607, "height": 200, "url": "https://cdn/tall.jpg"},
        ]
        message = {
            "id": 1,
            "date": 1_700_000_000,
            "peer_id": 10,
            "from_id": 10,
            "attachments": [_photo(10, 777, sizes)],
        }
        msg = parse_event(_new_format_event(message))
        assert msg is not None
        assert msg.photos[0].url == "https://cdn/tall.jpg"


class TestParseEventDefaults:
    """Пустой текст, отсутствие geo/вложений."""

    def test_no_text_and_no_geo(self) -> None:
        message = {
            "id": 11,
            "date": 1_700_000_001,
            "peer_id": 5,
            "from_id": 5,
            "attachments": [],
        }
        msg = parse_event(_new_format_event(message))
        assert msg is not None
        assert msg.text == ""
        assert msg.geo is None
        assert msg.photos == []
        assert msg.message_id == 11


class TestParseEventFilters:
    """Фильтры: чаты, исходящие/сообщества, чужие типы событий."""

    def test_chat_peer_id_rejected(self) -> None:
        message = {
            "id": 12,
            "date": 1_700_000_002,
            "peer_id": 2_000_000_001,
            "from_id": 100,
            "text": "в беседе",
        }
        assert parse_event(_new_format_event(message)) is None

    def test_group_from_id_rejected(self) -> None:
        message = {
            "id": 13,
            "date": 1_700_000_003,
            "peer_id": 100,
            "from_id": -199851135,  # сообщение от сообщества
            "text": "от группы",
        }
        assert parse_event(_new_format_event(message)) is None

    def test_outgoing_from_id_rejected(self) -> None:
        message = {
            "id": 14,
            "date": 1_700_000_004,
            "peer_id": 100,
            "from_id": 0,
            "text": "исходящее",
        }
        assert parse_event(_new_format_event(message)) is None

    def test_message_reply_type_rejected(self) -> None:
        raw = {"type": "message_reply", "object": {"message": {}}}
        assert parse_event(raw) is None


class TestParseEventFlatFormat:
    """Плоский формат: object — само сообщение, без ключа 'message'."""

    def test_flat_object_parsed(self) -> None:
        raw = {
            "type": "message_new",
            "object": {
                "message_id": 777,
                "date": 1_700_000_005,
                "peer_id": 42,
                "user_id": 42,  # старый формат: user_id вместо from_id
                "text": "плоский формат",
                "attachments": [
                    _photo(
                        42,
                        9001,
                        [
                            {"width": 100, "height": 100, "url": "https://cdn/only.jpg"},
                        ],
                    )
                ],
            },
        }
        msg = parse_event(raw)
        assert msg is not None
        assert msg.user_vk_id == 42
        assert msg.message_id == 777
        assert msg.text == "плоский формат"
        assert msg.photos[0].url == "https://cdn/only.jpg"

    def test_non_photo_attachments_ignored(self) -> None:
        message = {
            "id": 15,
            "date": 1_700_000_006,
            "peer_id": 9,
            "from_id": 9,
            "text": "голосовое+фото",
            "attachments": [
                {"type": "audio_message", "audio_message": {"duration": 3}},
                {"type": "sticker", "sticker": {"sticker_id": 5}},
            ],
        }
        msg = parse_event(_new_format_event(message))
        assert msg is not None
        assert msg.photos == []


class TestFakeTransport:
    """Минимальное покрытие FakeTransport: очередь, sent, kv, poll_failure."""

    def _message(self, user: int = 1, text: str = "привет") -> IncomingMessage:
        return IncomingMessage(
            user_vk_id=user, text=text, date_utc=1_700_000_000, message_id=1
        )

    def test_poll_returns_and_empties_queue(self) -> None:
        t = FakeTransport()
        t.push(self._message(text="один"), self._message(text="два"))
        got = t.poll()
        assert [m.text for m in got] == ["один", "два"]
        assert t.poll() == []

    def test_send_records(self) -> None:
        t = FakeTransport()
        t.send_text(7, "ответ", keyboard={"buttons": []})
        t.send_document(7, Path("data/export.csv"))
        assert len(t.sent) == 2
        assert t.sent[0].kind == "text"
        assert t.sent[0].text == "ответ"
        assert t.sent[0].keyboard == {"buttons": []}
        assert t.sent[1].kind == "document"
        assert t.sent[1].path == Path("data/export.csv")

    def test_raise_on_send(self) -> None:
        t = FakeTransport()
        t.raise_on_send = RuntimeError("сеть недоступна")
        with pytest.raises(RuntimeError):
            t.send_text(1, "x")
        assert t.sent == []

    def test_poll_failure_1_saves_new_ts(self) -> None:
        t = FakeTransport()
        t.kv[_KV_KEY] = json.dumps({"server": "lp.vk.com/x", "key": "k", "ts": 100})
        t.push(self._message())  # очередь при failed=1 не выдаётся
        t.poll_failure = (1, "424242")
        assert t.poll() == []
        record = json.loads(t.kv[_KV_KEY])
        assert record == {"server": "lp.vk.com/x", "key": "k", "ts": 424242}

    def test_poll_failure_2_3_resets_server_key(self) -> None:
        t = FakeTransport()
        t.kv[_KV_KEY] = json.dumps({"server": "lp.vk.com/x", "key": "k", "ts": 100})
        t.poll_failure = (2, None)
        assert t.poll() == []
        record = json.loads(t.kv[_KV_KEY])
        assert "server" not in record and "key" not in record
        assert record["ts"] == 100

    def test_kv_callbacks(self) -> None:
        t = FakeTransport()
        assert t.kv_get(_KV_KEY) is None
        t.kv_set(_KV_KEY, "v")
        assert t.kv_get(_KV_KEY) == "v"

    def test_refresh_map(self) -> None:
        t = FakeTransport()
        fresh = [PhotoAttachment(url="https://cdn/new.jpg", owner_id=1, photo_id=2)]
        t.refresh_map[5] = fresh
        assert t.refresh_message_photos(5) == fresh
        assert t.refresh_message_photos(999) == []
