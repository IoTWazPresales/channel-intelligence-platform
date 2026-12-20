"""The renderer keeps each JSON response URL so a details pattern can be learned."""

from __future__ import annotations

import asyncio
import json

from app.services.listing_capture.web_discovery import crawl


class _Resp:
    def __init__(self, url: str, payload: dict, *, status: int = 200, kind: str = "application/json"):
        self.url = url
        self.status = status
        self.headers = {"content-type": kind}
        self._body = json.dumps(payload).encode("utf-8")

    async def body(self) -> bytes:
        return self._body


def test_json_captures_keep_the_response_url_past_the_search_payload_cap() -> None:
    kept = [
        _Resp(f"https://api.example.test/noise/{index}", {"n": index})
        for index in range(crawl.MAX_JSON_PAYLOADS + 5)
    ]
    kept.append(_Resp("https://api.example.test/details/111?view=full", {"buybox": {"plid": 111}}))
    captures = asyncio.run(crawl._json_captures(kept))
    urls = [url for url, _payload in captures]
    assert "https://api.example.test/details/111?view=full" in urls
    assert len(captures) == crawl.MAX_JSON_PAYLOADS + 6
    payloads = [payload for _url, payload in captures[: crawl.MAX_JSON_PAYLOADS]]
    assert all("buybox" not in payload for payload in payloads)


def test_json_captures_stop_at_the_capture_cap() -> None:
    kept = [
        _Resp(f"https://api.example.test/n/{index}", {"n": index})
        for index in range(crawl.MAX_JSON_CAPTURES + 3)
    ]
    captures = asyncio.run(crawl._json_captures(kept))
    assert len(captures) == crawl.MAX_JSON_CAPTURES
