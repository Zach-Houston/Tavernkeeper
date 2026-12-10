"""The per-turn adventure block tells the DM the next chapter's number and when to write its tag, and to use the
adventure's own names. Every book is a tiny original PDF (see test_library_campaign); the model is a script."""

from app import campaign_library
from tests.test_library_campaign import client, dm, play, root, start  # noqa: F401  (fixtures)


def test_library_campaign_the_turn_names_the_next_chapter_and_when_to_write_its_tag(client, dm):
    script, sent, _ = dm
    c = start(client)
    script.append("Mist lies on the road. What do you do?")
    play(client, c["id"], "I look around")
    text = sent[0][-1]["content"]
    assert "Next chapter: [2]" in text and "the first line of your reply is [[chapter 2]]" in text
    assert text.rstrip().splitlines()[-1].startswith("Next chapter: [2]")        # the freshest line the DM reads
    script.append("You go down. [[chapter 2]]")
    play(client, c["id"], "I go down the stair")
    script.append("Dark water. What do you do?")
    play(client, c["id"], "I look")
    assert "Next chapter: [3]" in sent[2][-1]["content"] and "Next chapter: [2]" not in sent[2][-1]["content"]


def test_library_campaign_the_last_chapter_has_no_next_chapter_cue(client, dm):
    script, sent, _ = dm
    c = start(client)
    for n in (2, 3):
        script.append(f"On. [[chapter {n}]]")
        play(client, c["id"], f"We go on to {n}")
    script.append("The end is near.")
    play(client, c["id"], "I look")
    assert "Next chapter:" not in sent[-1][-1]["content"] and "adventure end" in sent[-1][-1]["content"]


def test_library_campaign_a_message_naming_the_next_chapter_makes_the_cue_say_to_begin_with_the_tag():
    nxt, cur = {"chapter": 4, "title": "5. The Drowned Stair"}, {"chapter": 3, "end_page": 20}
    plain = campaign_library._move_cue(nxt, cur, [], "I look at the water")
    named = campaign_library._move_cue(nxt, cur, [], "We take the drowned stair down now.")
    assert "begin your reply with [[chapter 4]]" in named and "begin your reply" not in plain
    assert campaign_library.names_chapter("Chapter 7: Mill of the Ashen Crow", "to the Mill and the ashen crow")      # 4 words: all but one
    assert not campaign_library.names_chapter("The Drowned Stair", "we go to the Drowned Mill")
    assert not campaign_library.names_chapter("The Way", "") and not campaign_library.names_chapter("", "anything")


def test_library_campaign_closing_pages_are_called_out_in_the_move_cue():
    cur = {"chapter": 1, "end_page": 10}
    nxt = {"chapter": 2, "title": "The Way On"}
    assert "closing pages" in campaign_library._move_cue(nxt, cur, [{"page": 9}])
    assert "closing pages" not in campaign_library._move_cue(nxt, cur, [{"page": 3}])
    assert "[[chapter 2]]" in campaign_library._move_cue(nxt, cur, [])


def test_library_names_chapter_one_word_titles_need_to_be_named_as_titles():
    nc = campaign_library.names_chapter
    assert not nc("The Cave", "I enter the cave")
    assert not nc("Village", "I walk through the village")
    assert nc("The Cave", "We head for The Cave")
    assert nc("Village", "on to the village chapter")
    assert not nc("The Drowned Stair", "we go down the drowned")
    assert nc("The Drowned Stair", "we go down the stair of the drowned")


def test_library_closing_pages_note_only_when_the_passages_are_not_the_chapters_opening():
    nxt = {"chapter": 2, "title": "The Way On"}
    short = {"chapter": 1, "start_page": 7, "end_page": 10}
    assert "closing pages" not in campaign_library._move_cue(nxt, short, [{"page": 9}])
    long = {"chapter": 1, "start_page": 2, "end_page": 20}
    assert "closing pages" in campaign_library._move_cue(nxt, long, [{"page": 19}])
    assert "closing pages" not in campaign_library._move_cue(nxt, long, [{"page": 2}])


def test_library_next_chapter_is_the_smallest_larger_number_even_out_of_order():
    outline = [{"chapter": 5}, {"chapter": 3}, {"chapter": 2}, {"chapter": 1}]
    assert campaign_library.next_chapter(outline, {"chapter": 1})["chapter"] == 2
    assert campaign_library.next_chapter(outline, {"chapter": 5}) is None
