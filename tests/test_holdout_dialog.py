"""Check dialogue contracts, recompute numeric keys and probe cross-turn reasoning."""
from collections import Counter
from itertools import groupby, permutations
import json
from math import ceil, comb, lcm

from tools.plan_holdout.dialog import cases
from tools.plan_holdout.score import automatic, matches


def test_transcripts_have_balanced_languages_and_no_oracles():
    items = list(cases())
    assert len({c.name for c in items}) == len(items) == 250
    assert Counter(c.lang for c in items) == {"en": 125, "vi": 125}
    assert len({c.group for c in items}) == 50
    assert Counter(len(c.history) for c in items) == {0: 50, 2: 175, 4: 25}
    assert Counter(c.check for c in items) == {"exact": 156, "number": 57, "json": 37}
    for case in items:
        assert case.name.startswith("hd-" + case.group + "-")
        assert not (case.tools or case.files or case.web or case.documents or case.required)
        assert case.forbidden == ("*",)
        for i, (role, content) in enumerate(case.history + (("user", case.prompt),)):
            assert role == ("assistant" if i % 2 else "user")
            assert content.strip() and case.name not in content and case.rubric not in content


def test_answer_keys_pass_only_with_the_requested_contract():
    for case in cases():
        answer = json.dumps(case.expected, ensure_ascii=False) if case.check == "json" else str(case.expected)
        row = dict(vars(case), suite="dialog", answer=answer, finish="stop", error=None,
                   plans=[["answer"]], events=[], tool_calls=0)
        assert automatic(row)[0] == "pass", case.name
        assert not matches(dict(row, answer="Answer: " + answer)), case.name
        assert automatic(dict(row, tool_calls=1))[0] == "tool", case.name


def test_recompute_all_numeric_keys():
    # A second derivation from each story, independent of the server, parser and expected answers.
    numeric = {c.name[3:]: c.expected for c in cases() if c.check == "number"}
    assert all(type(value) is int for value in numeric.values())
    assert numeric == {
        "quorum-observers": 4 - (5 - 2),
        "quorum-signers": 3 - len(set(["treasurer", "treasurer"])),
        "bounds-capacity": min(range(13, 17)),
        "bounds-overlap": 7 + 6 - 10,
        "bounds-boxes": 2 * 3 + (3 - 1),
        "bounds-coins": len({"copper", "silver", "brass"}) + 1,
        "intersection-hike": min(570, 600, 660) - max(480, 525, 540),
        "intersection-split": max(15, 50 - 30),
        "boundary-charge": ceil((16 - 15) / 10),
        "recurrence-lights": lcm(4, 6),
        "working-time-pause": 60 - 10 - 15,
        "working-time-overlap": len(set(range(60)) - set(range(10, 25)) - set(range(20, 30))),
        "working-time-overnight": 30 + 60 - 15,
        "dependencies-chain": len({"lighting", "fan"} | {"show"}),
        "queue-ticket": 3 - 1,
        "adjacency-houses": len(range(5, 9, 2)),
        "navigation-cancel": abs(4 - 4) + abs(3 - 1),
        "snapshot-inventory": 12 - 3,
        "snapshot-seats": 4 + 1,
        "undo-basket": 8 - 2 + 2 - 2,
        "nested-containers-boxes": 3 * 2,
        "exchange-marbles": (7 - 3 + 2) + (4 + 3 - 2),
        "exchange-scoops": (8 - 2) - (3 + 2),
        "exchange-vouchers": 2 + 8 // 2,
        "reserved-stock": 12 - 3 - 2,
        "reserved-shared": 10 - (6 + 2 - 2),
        "reserved-refund": 14 - (8 - 3),
        "reserved-spares": 5 - (5 - 2),
        "packing-tables": ceil(13 / 4),
        "packing-sets": min(9 // 2, 3),
        "packing-pairs": sum(n % 2 for n in [5, 4, 3]),
        "packing-crates": ceil(7 / 3) + ceil(5 / 3),
        "reverse-count-beads": 8 + 5 - 3,
        "reverse-count-fold": (10 + 4) // 2,
        "reverse-count-pages": 2 * 9,
        "reverse-count-stairs": 5 + 2 - 4,
        "reverse-count-box": (5 + 3) // 2,
        "legend-wildcard": ".-?.".count("."),
        "aliases-visitor": len({{"Mít": "Thư"}.get(name, name) for name in ["Mít", "Ngọc", "Thư"]}),
        "weighted-penalty": 2 * 4 - 1,
        "weighted-bonus": 3 * 2 + 5,
        "streak-wins": max(len(list(run)) for mark, run in groupby("WWDWWWLW") if mark == "W"),
        "streak-reset": len("YYYNYY".split("N")[-1]),
        "streak-break": sum(mark == "A" for mark, _ in groupby("AABAAAABBA")),
        "set-operation-both": len({"Mai", "Hà", "An"} & {"An", "Thu", "Hà"} & {"Hà", "Mai", "An", "Thu"}),
        "set-operation-union": len({"Fox", "Doe", "Kit"} | {"Kit", "Lyn", "Fox", "Jay"}),
        "elimination-clues": next(n for n in range(5, 12) if n % 2 == n % 3 == 0),
        "path-cost-stop": 4 + 5,
        "path-cost-round": 7 + (7 + 3),
        "structure-fence": 7 - 1,
        "structure-ring": (8 - 1) + 1,
        "structure-meet": comb(4, 2),
        "structure-layers": 1 + 4,
        "structure-byes": 8 - 1,
        "counterfactual-discount": 20 - 2,
        "counterfactual-headcount": 7 + 1,
        "state-machine-token": max(0, 1 - 2) + 1,
    }


def test_derive_history_and_logic_keys():
    keys = {c.name[3:]: c.expected for c in cases()}
    # Exhaust all possible assignments and ensure a unique answer remains.
    people = ("Nia", "Sol", "Tad")
    instruments = ("piano", "flute", "drums")
    pianists = [people[p.index("piano")] for p in permutations(instruments)
                if p[0] == "flute" and p[2] != "piano"]
    assert pianists == [keys["matching-duet"]]
    assert [u for u in ("Hiếu", "Linh", "Trâm") if u not in ("Linh", "Trâm")] == [keys["exclusive-keyholder"]]
    roster = ["Jay", "Mo", "Kit", "Rio"]
    for _ in range(2):
        roster.append(roster.pop(0))
    assert keys["queue-rotate"] == roster[0]
    stocks = {"Nam": 4, "Bình": 4}
    for sender, recipient, count in [("Nam", "Bình", 2), ("Bình", "Nam", 1)]:
        stocks[sender] -= count
        stocks[recipient] += count
    assert keys["exchange-stamps"] == stocks
    full, loose = divmod(17, 5)
    assert keys["packing-tins"] == {"full": full, "loose": loose}
    assert keys["recurrence-watering"] == list(range(2, 11, 3))
    assert keys["set-operation-either"] == sorted({"Amy", "Jo"} ^ {"Jo", "Eli"})
    assert keys["frequency-once"] == [k for k, v in Counter("lime pear plum lime fig plum".split()).items() if v == 1]
    assert keys["relative-day-parcel"] == "Thursday"
    assert keys["snapshot-route"] == "Haven"
    assert keys["undo-archive"] == "closed"
    assert keys["reported-speech-you"] == "Milo"
    assert keys["perspective-keys"] == "hook"


def test_booleans_are_not_numbers_and_arrays_are_ordered():
    items = {c.name[3:]: vars(c) for c in cases()}
    relay = items["exclusive-switches"]
    assert matches(dict(relay, answer='{"south":true, "north":false}'))
    assert not matches(dict(relay, answer='{"south":1, "north":0}'))
    assert not matches(dict(relay, answer='{"south":false,"south":true,"north":false}'))
    assert not matches(dict(items["navigation-grid"], answer="[3,true]"))
    assert not matches(dict(items["queue-express"], answer='["Bo","Em","Fay"]'))
