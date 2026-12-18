import sys
import threading
import types

import pytest

from app import retriever


def test_get_collection_concurrent_init_creates_client_once(monkeypatch):
    """Two racing cold-start threads must not both call connect_to_local."""
    monkeypatch.setattr(retriever, "_client", None)
    monkeypatch.setattr(retriever, "_collection", None)
    monkeypatch.setattr(retriever, "_weaviate_available", None)
    monkeypatch.setenv("WEAVIATE_URL", "http://localhost:8080")
    monkeypatch.delenv("WEAVIATE_API_KEY", raising=False)

    connect_calls = []
    start = threading.Event()

    def fake_connect_to_local(**kwargs):
        connect_calls.append(kwargs)
        start.wait(timeout=1)  # widen the race window
        client = type("FakeClient", (), {})()
        client.collections = type("Collections", (), {"get": lambda self, name: "the-collection"})()
        return client

    fake_weaviate = types.ModuleType("weaviate")
    fake_weaviate.connect_to_local = fake_connect_to_local
    fake_classes = types.ModuleType("weaviate.classes")
    fake_classes_init = types.ModuleType("weaviate.classes.init")
    fake_classes_init.Auth = type("Auth", (), {"api_key": staticmethod(lambda k: k)})
    monkeypatch.setitem(sys.modules, "weaviate", fake_weaviate)
    monkeypatch.setitem(sys.modules, "weaviate.classes", fake_classes)
    monkeypatch.setitem(sys.modules, "weaviate.classes.init", fake_classes_init)

    results = []

    def worker():
        results.append(retriever._get_collection())

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for t in threads:
        t.start()
    start.set()
    for t in threads:
        t.join()

    assert len(connect_calls) == 1, "only one thread should initialize the Weaviate client"
    assert all(r == "the-collection" for r in results)


class _FakeNearVectorResult:
    def __init__(self, objects):
        self.objects = objects


class _FakeQuery:
    def __init__(self, result=None, exc=None):
        self._result = result or _FakeNearVectorResult([])
        self._exc = exc

    def near_vector(self, **kw):
        if self._exc:
            raise self._exc
        return self._result


class _FakeCollection:
    def __init__(self, query_exc=None):
        self.query = _FakeQuery(exc=query_exc)


def test_retrieve_embedding_failure_alerts_openai_not_weaviate(monkeypatch):
    """Regression: a dead/invalid OPENAI_API_KEY must alert as 'openai_outage', never
    'weaviate_down' — the two calls used to share one except block and mislabel this."""
    import openai

    monkeypatch.setattr(retriever, "_get_collection", lambda: _FakeCollection())

    def fail_embedding(**kw):
        raise RuntimeError("invalid_api_key")
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: type(
        "FakeOAI", (), {"embeddings": type("E", (), {"create": staticmethod(fail_embedding)})()}
    )())

    alerts = []
    monkeypatch.setattr(
        "app.notifier.send_critical_alert_sync",
        lambda kind, msg, ctx="": alerts.append((kind, msg)),
    )

    assert retriever.retrieve("bungee price") == ""
    assert alerts == [("openai_outage", "invalid_api_key")]


def test_retrieve_weaviate_failure_still_alerts_weaviate_down(monkeypatch):
    """The Weaviate query failing (embedding succeeded) must still alert 'weaviate_down'."""
    import openai

    monkeypatch.setattr(retriever, "_get_collection", lambda: _FakeCollection(query_exc=RuntimeError("timeout")))

    def ok_embedding(**kw):
        return type("R", (), {"data": [type("D", (), {"embedding": [0.1, 0.2]})()]})()
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: type(
        "FakeOAI", (), {"embeddings": type("E", (), {"create": staticmethod(ok_embedding)})()}
    )())

    alerts = []
    monkeypatch.setattr(
        "app.notifier.send_critical_alert_sync",
        lambda kind, msg, ctx="": alerts.append((kind, msg)),
    )

    assert retriever.retrieve("bungee price") == ""
    assert alerts == [("weaviate_down", "timeout")]
