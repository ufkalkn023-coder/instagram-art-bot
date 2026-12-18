"""The caption's first sentence is the hook shown before Instagram's "more" (owner decision 2026-12-18)."""
from src.spec_writer import HOOK_MAX_CHARS, caption_hook


def test_hook_is_the_first_sentence_of_the_first_line():
    assert caption_hook("Monet's sky goes. Then the pond.\n\nMore") == "Monet's sky goes."
    assert caption_hook("Who sat for this? Nobody knows.") == "Who sat for this?"
    assert caption_hook("No full stop here\nsecond line") == "No full stop here"


def test_initials_and_circa_do_not_end_the_hook():
    assert caption_hook("Clarence H. White posed friends indoors. Then") == "Clarence H. White posed friends indoors."
    assert caption_hook("Painted c. 1915, the pond has no edge. Next") == "Painted c. 1915, the pond has no edge."


def test_limit_matches_instagrams_preview():
    assert HOOK_MAX_CHARS == 125
