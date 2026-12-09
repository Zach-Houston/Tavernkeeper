"""The library eval's tuning / held-out split (odd book ids tune, even ids are held out), its diagnostic facts and
the new-adventure name rule of the What's-next checker."""

from tests import library_eval as ev, library_scenarios as ls
from tests.test_library_eval import data  # noqa: F401  (fixture)


def test_library_eval_split_is_by_book_id_parity():
    assert ls.half_of(7) == "tune" and ls.half_of(14) == "heldout"
    assert ls.name_number("adv-07.opening") == 7 and ls.name_number("set-30.lore-1") == 30 and ls.name_number("opt-003.guidebook") == 3


def test_library_eval_halves_are_disjoint_stable_and_cover_all(data, tmp_path):
    ev.bind(tmp_path / "gen", ev.source_index(str(data)))
    tune, held, both = (ls.generate(which=w) for w in ("tune", "heldout", "all"))
    assert tune and held
    assert all(ls.half_of(ls.name_number(s.name)) == "tune" for s in tune)
    assert all(ls.half_of(ls.name_number(s.name)) == "heldout" for s in held)
    assert [s.name for s in both] == [s.name for s in tune] + [s.name for s in held]    # a half is the same in every set
    assert not {s.name for s in tune} & {s.name for s in held}


def test_library_eval_report_counts_each_half(data, tmp_path):
    ev.bind(tmp_path / "gen", ev.source_index(str(data)))
    scs = ls.generate(which="all")
    results = {s.name: [{"passed": True, "reason": "", "seconds": 0.1, "facts": {}}] for s in scs}
    report = ev.build_report("m", 1, scs, results)
    assert set(report["by_half"]) == {"tune", "heldout"}
    assert sum(h["scored"] for h in report["by_half"].values()) == report["scored"] == len(scs)


def test_library_eval_new_adventure_names_may_come_from_the_title_the_bridge_states():
    sc = ls.LibScenario("adv-02.whats-next", "whats-next", "x", {"names": ["Ashfall"]})
    bridge = ('## Moving on (this turn only)\nInto the start of "Hollow Crown Reach", at chapter [1] "Brindlemarch".\n'
              "[page 3] The wind blew over the grass.\n")
    f = {"ended": True, "cards": 3, "picked": True, "pick_kind": "adventure", "pick_book": "b", "book_after": "b",
         "new_range": (3, 3), "new_names": ["Hollow", "Crown", "Reach", "Brindlemarch"]}
    o = ls.LibOutcome(sc, contexts={"bridge": bridge}, replies=["Ashfall is quiet now. You ride toward Brindlemarch."], facts=f)
    assert ls.check_whats_next(o) == (True, "")
    o.replies = ["Ashfall is quiet now. You ride on."]
    assert ls.check_whats_next(o)[1] == "no new-adventure name in reply"
