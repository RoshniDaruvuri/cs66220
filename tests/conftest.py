import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from buzzplan.llm import Usage  # noqa: E402

PERIODS = ["0800 - 0915", "0930 - 1045", "1100 - 1215", "1230 - 1345", "TBA", "1500 - 1750"]
CAMPUSES = ["Georgia Tech-Atlanta *", "Online"]
TYPES = ["Lecture*", "Supervised Laboratory*"]


def section(crn, period, days, credits=3, stype=0, campus=0):
    """GT Scheduler v3 section: [crn, meetings, credits, scheduleType, campus, attrs, gradeBasis, title, restrictions]."""
    return [crn, [[period, days, "Room 1", 0, ["Prof (P)"], 0, -1, -1]], credits, stype, campus, [], -1, "", [[], []]]


def make_feed():
    """Small fake term:
    A 1000 has sections at 08:00 MW and 09:30 MW, no prereqs.
    B 2000 has one section at 08:00 MW and needs A 1000 with a C or better.
    C 3000 is only at 08:00 MW, requires B 2000 OR A 1000 (D).
    L 2100 is a 4-credit lecture TR 11:00 with labs L01 (F 15:00) and L02 (TR 11:00, clashes with its own lecture).
    O 1000 is only offered online (non-Atlanta campus).
    """
    return {
        "version": 3,
        "updatedAt": "2026-11-01T00:00:00Z",
        "caches": {"periods": PERIODS, "campuses": CAMPUSES, "scheduleTypes": TYPES, "dateRanges": []},
        "courses": {
            "A 1000": ["Intro A", {"A": section("1", 0, "MW"), "B": section("2", 1, "MW")}, None, "desc"],
            "B 2000": ["Second B", {"A": section("3", 0, "MW")}, {"id": "A 1000", "grade": "C"}, "desc"],
            "C 3000": ["Third C", {"A": section("4", 0, "MW")}, ["or", {"id": "B 2000", "grade": "C"}, {"id": "A 1000", "grade": "D"}], "desc"],
            "L 2100": ["Lab course", {
                "A": section("5", 2, "TR", credits=4),
                "A01": section("6", 5, "F", credits=0, stype=1),
                "A02": section("7", 2, "TR", credits=0, stype=1),
            }, None, "desc"],
            "O 1000": ["Online only", {"Q": section("8", 4, "", campus=1)}, None, "desc"],
            "T 1000": ["TBA course", {"A": section("9", 4, "")}, None, "desc"],
        },
    }


@pytest.fixture
def feed():
    return make_feed()


class FakeClient:
    """Scripted stand-in for OpenAIClient: returns queued responses in order and records messages."""

    name = "fake-model"

    def __init__(self, json_responses=(), text="Fake summary."):
        self.json_responses = list(json_responses)
        self.text = text
        self.usage = Usage()
        self.calls = []

    def _tick(self):
        self.usage.add(Usage(calls=1, input_tokens=100, output_tokens=20, seconds=0.01))

    def chat_json(self, messages, schema, schema_name):
        self.calls.append((schema_name, messages))
        self._tick()
        return self.json_responses.pop(0)

    def chat_text(self, messages):
        self.calls.append(("text", messages))
        self._tick()
        return self.text


@pytest.fixture
def fake_client():
    return FakeClient
