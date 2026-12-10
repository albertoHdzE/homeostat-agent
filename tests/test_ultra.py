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


def test_mc_labels_with_parenthesised_letters_and_stacked_fractions():
    q = "7. If f(x) = ... then f'(2) =\n(A)\n1\n1+ln 2\n(B)\n12\n1+ln 2\n(C)\n1\n1+ln 8\n(D)\n12\n1+ln 8"
    labels = ultra._mc_option_labels(q)
    assert labels[4].startswith("D)") and labels[1].startswith("A)")


def test_answer_text_for_the_bubble_keeps_code_and_drops_html():
    t = ultra.answer_text("1A 2B", ["<b>Title</b>", "Use <i>this</i>:<pre>x = 1\ny = 2</pre>"],
                          [("solution_1.py", "print(3)")])
    assert t.startswith("1A 2B") and "<b>" not in t and "<i>" not in t
    assert "```\nx = 1\ny = 2\n```" in t and "solution_1.py\n```\nprint(3)\n```" in t


def test_coding_challenge_is_one_task_even_with_two_parts():
    import types
    import ultra
    doc = types.SimpleNamespace(text="Complete the oddNumbers function below.\nFunction Description\n"
                                     "Sample Input 1\n2\n5\nSample Output 1\n3\n5\nConstraints\n")
    assert ultra.looks_like_coding_task(types.SimpleNamespace(documents=[doc]))
    quiz = types.SimpleNamespace(text="1. Choose the right answer.\nA) yes\nB) no\n2. Why?\n")
    assert not ultra.looks_like_coding_task(types.SimpleNamespace(documents=[quiz]))
