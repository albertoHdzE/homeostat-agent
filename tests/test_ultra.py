import json

import ultra


def test_mc_option_labels_map_numbers_to_visible_options():
    q = "What is the cost?\nA) O(1)\nB) O(log n)\nC) O(n)\nD) O(n log n)"
    assert ultra._mc_option_labels(q)[3] == "C) O(n)"


def test_exam_digest_shows_lettered_answer():
    row = {"problem_type": "multiple-choice", "correctness": "PROPOSED",
           "full_question": "Pick one\nA) red\nB) blue",
           "proposed_answer": json.dumps({"answer": [2], "reasoning": "Sky colour."})}
    analysis = ultra.Analysis(kind="exam", title="Colours")
    digest, blocks, _ = ultra.exam_message("HOMEOSTAT", 9, row, analysis)
    assert digest.splitlines()[1] == "Answer: B) blue"
    assert len(digest.encode()) <= 240


def test_load_job_without_manifest_uses_natural_order(tmp_path):
    for name in ("shot-10.png", "shot-2.png", "shot-1.png"):
        (tmp_path / name).write_bytes(b"")
    paths, contexts, directive = ultra.load_job(tmp_path)
    assert [p.name for p in paths] == ["shot-1.png", "shot-2.png", "shot-10.png"]
    assert directive is None
