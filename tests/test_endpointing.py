"""End of turn: commands end fast, talking (long speech / a conversation) may pause."""

from pawn_assistant.config import Settings
from pawn_assistant.pipeline.loop import WakeLoop


class _Router:
    def __init__(self, owner=None):
        self.owner = owner

    def floor_owner(self):
        return self.owner


def _loop(speech_ms=0.0, floor=None):
    loop = WakeLoop.__new__(WakeLoop)
    loop.settings = Settings()
    loop.stream_asr = None
    loop._streaming = False
    loop.router = _Router(floor)
    loop._speech_total_ms = speech_ms
    return loop


def test_short_command_keeps_quick_endpoint():
    loop = _loop(speech_ms=800)
    assert loop._silence_end_ms() == loop.settings.silence_end_ms
    assert loop._max_utterance_ms() == loop.settings.max_utterance_ms


def test_long_speech_allows_thinking_pause_and_longer_turn():
    loop = _loop(speech_ms=loop_long() + 80)
    assert loop._silence_end_ms() == loop.settings.silence_end_long_ms
    assert loop._max_utterance_ms() == loop.settings.max_utterance_long_ms


def test_conversation_is_long_from_the_first_word():
    loop = _loop(speech_ms=0, floor=object())
    assert loop._silence_end_ms() == loop.settings.silence_end_long_ms
    assert loop._max_utterance_ms() == loop.settings.max_utterance_long_ms


def test_long_values_never_shorten_a_tuned_base():
    loop = _loop(speech_ms=loop_long() + 80)
    loop.settings = Settings(silence_end_ms=2000, max_utterance_ms=45_000)
    assert loop._silence_end_ms() == 2000
    assert loop._max_utterance_ms() == 45_000


def loop_long() -> float:
    return float(Settings().long_speech_ms)
