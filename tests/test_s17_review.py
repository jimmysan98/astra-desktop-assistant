"""Offline routing checks with synthetic phrases and no external dependencies."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astra_assistant.app.desktop_intents import local_search, resolve_topic, search_query


@pytest.mark.parametrize("phrase", [
    "найди на рабочем столе смету проекта",
    "найди в загрузках билет на поезд",
])
def test_private_folder_requests_stay_local(phrase):
    assert search_query(phrase) is None
    assert local_search(phrase)


def test_explicit_web_search_about_a_documentary():
    phrase = "найди в интернете документальный фильм о Байкале"
    assert not local_search(phrase)
    assert search_query(phrase) == "документальный фильм о Байкале"


def test_followup_uses_named_subject():
    turns = [("Расскажи о Байкале", "Это озеро.")]
    query = search_query("Поищи ещё по этой теме")
    topic = resolve_topic(query, turns, lambda text: (False, text))
    assert topic == "Байкале"
