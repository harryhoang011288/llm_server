"""The table of Office steps: every step has a complete row, and a step takes the file that the one before it saved."""
from types import SimpleNamespace

import pytest

from llmserver import office_verify as verify
from llmserver.office_actions import INPUTS, bindings
from llmserver.office_mcp import operations
from llmserver.office_plan import CHECKS
from llmserver.office_pool import AREAS, DESCRIPTIONS, FAMILIES
from llmserver.office_steps import STEPS, saves

# A later edit of each type of document.
EDITS = {"docx": ("word_add_comments", 'Add the comment "Check" to paragraph 2.'),
         "pptx": ("ppt_speaker_notes", 'Add the notes "Welcome" to slide 1.'),
         "pdf": ("pdf_redact", 'Redact "Ana" in the PDF.')}


def test_every_step_has_a_complete_row():
    """A new step is a function with @tool in office_tools/_mcp_*.py and a row in office_steps.py."""
    assert STEPS.keys() == operations().keys(), "every step has a function and a row"
    for name, step in STEPS.items():
        assert bool(step.saves) == operations()[name].writes, f"{name}: @tool(writes=True) goes with `saves` in its row"
        assert step.saves in {"", "txt", "converted copy", "translated copy", *CHECKS}, name
        assert step.rules in ("office_inputs", "office_actions", "office_workflows"), name
        assert step.in_chat in ("", "answer", "make_file", "analyze_table"), name
    assert INPUTS.keys() == {name for name, step in STEPS.items() if step.rules == "office_actions"}
    checked = [verify.SHEETS, verify.WORD, verify.SLIDES, verify.PDFS, verify.ARCHIVES]
    assert all(STEPS[name].saves for table in checked for name in table)
    assert sum(map(len, FAMILIES.values())) == len(STEPS), "two steps have the same tool and mode"
    areas = [tool for tools in AREAS.values() for tool in tools]
    assert sorted(areas) == sorted(DESCRIPTIONS) == sorted(FAMILIES), "every tool has a description and an area"


@pytest.mark.parametrize("ext", EDITS)
def test_an_edit_takes_the_file_of_the_step_before(ext):
    name, request = EDITS[ext]
    files = [{"id": f"upload{n}", "name": f"Source {n}.{ext}"} for n in range(2)]
    makers = [op for op, step in STEPS.items() if step.saves == ext or step.saves.endswith(" copy")]
    assert len(makers) > 4
    for op in makers:
        chat = SimpleNamespace(question=request, files=files, stages=[(name,)],
                               results={op: {"file_id": "made0001", "name": f"New.{ext}"}})
        assert bindings(chat, name)["file_id"] == "made0001", op


def test_a_copy_counts_by_its_own_type():
    assert saves("file_convert", {"name": "Report.PDF"}, "pdf") and not saves("file_convert", {"name": "Report.txt"}, "pdf")
    assert saves("meeting_minutes", {}, "docx") and not saves("word_read", {}, "docx")
