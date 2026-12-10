"""The library eval's tuning / held-out split (books alternate tune, held out by sorted id), its diagnostic facts and
the new-adventure name rule of the What's-next checker."""

from tests import library_eval as ev, library_scenarios as ls
from tests.test_library_eval import data  # noqa: F401  (fixture)


def test_library_eval_split_alternates_over_the_sorted_book_ids():
    for ids in ({3, 5}, {2, 4}, {1, 2, 3}, {9, 1}):
        assert {ls.half_of(i, ids) for i in ids} == {"tune", "heldout"}, ids
    assert [ls.half_of(i, [5, 1, 3]) for i in (1, 3, 5)] == ["tune", "heldout", "tune"]
    assert ls.name_number("adv-07.opening") == 7 and ls.name_number("set-30.lore-1") == 30 and ls.name_number("opt-003.guidebook") == 3


def test_library_eval_halves_are_disjoint_stable_and_cover_all(data, tmp_path):
    ev.bind(tmp_path / "gen", ev.source_index(str(data)))
    tune, held, both = (ls.generate(which=w) for w in ("tune", "heldout", "all"))
    assert tune and held
    assert all(s.params["half"] == "tune" for s in tune) and all(s.params["half"] == "heldout" for s in held)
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


def test_library_eval_guidebook_options_of_one_book_share_a_half(data, tmp_path):
    ev.bind(tmp_path / "gen", ev.source_index(str(data)))
    got = ls.generate(sample={"guidebook": 50}, which="all")
    by_book = {}
    with ls.lk._connect() as conn:
        for sc in (s for s in got if s.template == "guidebook"):
            book = conn.execute("SELECT book_id FROM options WHERE id=?", (sc.params["option_id"],)).fetchone()[0]
            by_book.setdefault(book, set()).add(sc.params["half"])
    assert by_book and all(len(h) == 1 for h in by_book.values())


def test_library_eval_copy_index_includes_wal_pages_and_never_writes_the_source(tmp_path):
    import sqlite3
    src = tmp_path / "src.sqlite3"
    keep = sqlite3.connect(src)
    keep.execute("PRAGMA journal_mode=WAL")
    keep.execute("PRAGMA wal_autocheckpoint=0")
    keep.execute("CREATE TABLE t (v TEXT)")
    keep.commit()
    keep.execute("INSERT INTO t VALUES ('fresh row')")
    keep.commit()
    before = src.read_bytes()
    dest = tmp_path / "out" / "copy.sqlite3"
    ev.copy_index(src, dest)
    assert src.read_bytes() == before
    conn = sqlite3.connect(dest)
    try:
        assert conn.execute("SELECT v FROM t").fetchall() == [("fresh row",)]
    finally:
        conn.close()
        keep.close()
