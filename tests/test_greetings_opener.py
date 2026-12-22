from harvey.agents.sender import greetings_opener


def test_old_openers_become_greetings():
    assert greetings_opener("Hi there,\n\nWho answers?") == "Greetings,\n\nWho answers?"
    assert greetings_opener("Hi Sam,\n\nBody") == "Greetings,\n\nBody"
    assert greetings_opener("Hey Acme team, quick one") == "Greetings, quick one"
    assert greetings_opener("Dear Sam,\n\nBody") == "Greetings,\n\nBody"


def test_other_bodies_untouched():
    for body in ("Greetings,\n\nBody", "History matters, here.", "Hi Sam. Saw your post, nice.", "Body\nHi there,"):
        assert greetings_opener(body) == body
