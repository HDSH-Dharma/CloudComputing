"""Tests for the worker's pure decision logic. Run: pytest apps/worker"""
import os

import pytest

os.environ.setdefault("SUPABASE_URL", "https://example.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "test")

import filamentiq_worker as w  # noqa: E402

NOW = 10_000.0


# --- when to call Gemini (defaults: motion 0.12, motion gap 60 s, schedule 600 s) ---

def test_first_frame_never_calls_gemini():
    assert w.analysis_due(None, NOW, 0, 0) == (False, False)


def test_big_motion_triggers_gemini():
    assert w.analysis_due(0.5, NOW, NOW - 10, NOW - 120) == (True, True)


def test_motion_within_min_interval_is_ignored():
    assert w.analysis_due(0.5, NOW, NOW - 10, NOW - 30) == (False, False)


def test_small_motion_waits_for_schedule():
    assert w.analysis_due(0.05, NOW, NOW - 100, 0) == (False, False)
    assert w.analysis_due(0.05, NOW, NOW - 600, 0) == (True, False)


# --- Telegram snapshot modes ---

WARN = {"status": "warning", "confidence": 0.9, "reason": "spaghetti"}
WEAK_WARN = {"status": "warning", "confidence": 0.5, "reason": "maybe"}
NORMAL = {"status": "normal", "confidence": 0.9, "reason": "ok"}


@pytest.mark.parametrize("mode,result,expected", [
    ("off", None, (False, False, False)),
    ("off", NORMAL, (False, False, False)),
    ("off", WARN, (True, False, True)),        # warnings always go out, as text
    ("warning", NORMAL, (False, False, False)),
    ("warning", WEAK_WARN, (False, False, False)),  # below 0.7 is not a warning
    ("warning", WARN, (True, True, True)),
    ("gemini", None, (False, False, False)),
    ("gemini", NORMAL, (True, True, False)),
    ("all", None, (True, True, False)),
    ("all", WARN, (True, True, True)),
])
def test_telegram_plan(mode, result, expected):
    assert w.telegram_plan(mode, result) == expected


# --- Gemini JSON validation ---

def test_valid_result_is_kept_and_extra_keys_dropped():
    r = w.parse_gemini_result('{"status":"warning","confidence":0.8,"reason":"spaghetti","extra":1}')
    assert r == {"status": "warning", "confidence": 0.8, "reason": "spaghetti"}


def test_long_reason_is_trimmed():
    assert len(w.parse_gemini_result('{"status":"normal","confidence":1,"reason":"' + "x" * 2000 + '"}')["reason"]) == 1000


@pytest.mark.parametrize("text", [
    "not json",
    "[]",
    '{"status":"failed","confidence":0.8,"reason":"x"}',
    '{"status":"normal","confidence":1.5,"reason":"x"}',
    '{"status":"normal","confidence":"0.8","reason":"x"}',
    '{"status":"normal","confidence":true,"reason":"x"}',
    '{"status":"normal","confidence":0.8,"reason":"   "}',
    '{"status":"normal","confidence":0.8}',
])
def test_invalid_result_is_rejected(text):
    with pytest.raises(ValueError):  # json.JSONDecodeError is a ValueError too
        w.parse_gemini_result(text)
