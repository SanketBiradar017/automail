"""An overloaded or stalled AI model must not cancel the user's request: the next model answers, and a bad model is skipped for a while."""
import pytest

from backend import gemini_service as g


class Resp:
    def __init__(self, text):
        self.content, self.usage_metadata = text, {}


class Chunk(Resp):
    pass


class FakeClient:
    def __init__(self, name, log, fail=None, chunks=None):
        self.name, self.log, self.fail, self.chunks = name, log, fail, chunks

    def invoke(self, prompt, **kw):
        self.log.append(self.name)
        if self.fail:
            raise RuntimeError(self.fail)
        return Resp(f"answer from {self.name}")

    def stream(self, prompt, **kw):
        self.log.append(self.name)
        for i, c in enumerate(self.chunks or ["a", "b"]):
            if self.fail and self.fail != "after" and i == 0:
                raise RuntimeError(self.fail)
            yield Chunk(c)
            if self.fail == "after":
                raise RuntimeError("503 UNAVAILABLE mid-stream")


@pytest.fixture
def models(monkeypatch):
    log, fakes = [], {}
    monkeypatch.setattr(g, "llm", object())
    monkeypatch.setattr(g, "MODEL_NAME", "primary")
    monkeypatch.setattr(g, "FALLBACK_MODELS", ["backup", "third"])
    monkeypatch.setattr(g, "_bad_until", {})
    monkeypatch.setattr(g, "_client", lambda m: fakes[m])
    monkeypatch.setattr("backend.admin.telemetry.log_ai_call", lambda *a, **k: None)
    return log, fakes


def test_overloaded_primary_falls_back_to_the_next_model(models):
    log, fakes = models
    fakes.update(primary=FakeClient("primary", log, "503 UNAVAILABLE high demand"), backup=FakeClient("backup", log), third=FakeClient("third", log))
    assert g._tracked_invoke("t", "hi").content == "answer from backup"
    assert log == ["primary", "backup"]


def test_a_model_that_just_failed_is_skipped_next_time(models):
    log, fakes = models
    fakes.update(primary=FakeClient("primary", log, "429 RESOURCE_EXHAUSTED"), backup=FakeClient("backup", log), third=FakeClient("third", log))
    g._tracked_invoke("t", "one")
    log.clear()
    assert g._tracked_invoke("t", "two").content == "answer from backup"
    assert log == ["backup"]                                  # no second wasted wait on the model that is known to be down


def test_if_everything_is_down_the_last_error_is_raised(models):
    log, fakes = models
    for n in ("primary", "backup", "third"):
        fakes[n] = FakeClient(n, log, "503 UNAVAILABLE")
    with pytest.raises(RuntimeError, match="503"):
        g._tracked_invoke("t", "hi")
    assert log == ["primary", "backup", "third"]


def test_a_bad_api_key_is_not_retried_on_other_models(models):
    log, fakes = models
    fakes.update(primary=FakeClient("primary", log, "API key not valid"), backup=FakeClient("backup", log))
    with pytest.raises(RuntimeError, match="API key"):
        g._tracked_invoke("t", "hi")
    assert log == ["primary"]


def test_streaming_falls_back_only_before_the_first_word(models):
    log, fakes = models
    fakes.update(primary=FakeClient("primary", log, "503 UNAVAILABLE"), backup=FakeClient("backup", log, chunks=["Hel", "lo"]))
    assert "".join(g.stream_text("hi")) == "Hello" and log == ["primary", "backup"]
    log.clear()
    g._bad_until.clear()
    fakes["primary"] = FakeClient("primary", log, "after", chunks=["Hi ", "there"])
    out = []
    with pytest.raises(RuntimeError):
        for t in g.stream_text("hi"):
            out.append(t)
    assert out == ["Hi "] and log == ["primary"]              # words were already shown: never restart and repeat them
