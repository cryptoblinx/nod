from nod.db.models.control import GateItem
from nod.domain import control

GATE_CODES = ["G1", "G2", "G3", "G4", "G5", "G6"]


def _items(done_flags: list[bool]) -> list[GateItem]:
    return [
        GateItem(code=f"G{index}", position=index, label="x", owner="x", done=done)
        for index, done in enumerate(done_flags, start=1)
    ]


def test_all_done_is_false_for_an_empty_list() -> None:
    assert control.all_done([]) is False


def test_all_done_is_false_when_one_item_is_open() -> None:
    assert control.all_done(_items([True, True, True, True, True, False])) is False


def test_all_done_is_true_when_every_item_is_done() -> None:
    assert control.all_done(_items([True] * 6)) is True


def test_gate_is_not_complete_on_the_seeded_table(db) -> None:
    assert control.gate_complete(db) is False


def test_gate_is_complete_once_all_six_are_ticked(db) -> None:
    for code in GATE_CODES[:-1]:
        control.set_gate_item(db, code, done=True, note="confirmed", actor="cli")
    assert control.gate_complete(db) is False
    control.set_gate_item(db, GATE_CODES[-1], done=True, note="confirmed", actor="cli")
    assert control.gate_complete(db) is True


def test_unticking_one_item_reopens_the_gate(db) -> None:
    for code in GATE_CODES:
        control.set_gate_item(db, code, done=True, note="confirmed", actor="cli")
    control.set_gate_item(db, "G3", done=False, note=None, actor="cli")
    assert control.gate_complete(db) is False
