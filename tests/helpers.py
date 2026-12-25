import json


class FakeResponse:
    """provider 클라이언트 테스트용 requests.Response 대역."""

    def __init__(self, status_code: int, payload=None, text: str = "", headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = text if text else (json.dumps(payload) if payload is not None else "")

    def json(self):
        if self._payload is None:
            raise ValueError("no JSON payload")
        return self._payload
