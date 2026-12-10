"""The bubble's layout: each line of an answer gets a kind (no window needed)."""
import bubble

QUIZ = """1B 2A
Unsure: Q2
━━━━━━━━━━━━

Quiz title

1. Reading test: answers
Answers: 1B 2A.
• Q2: the text says West Germany.

Q: 1. Los impuestos…
A: B – son correctivos ('corrective taxes'). [both]
Sources: Exámenes

Caveats:
• OCR garbled a paragraph."""

CODE = """✓ code · verified
return list(range(l|1, r+1, 2))

Title

Problem #34 · programming · verified

Full solution attached as a file.

solution_34.py
```
# idea
def f(l, r):
    return []
```"""


def test_quiz_layout():
    kinds = [k for k, _ in bubble.parse(QUIZ, "Quiz title") if k != "gap"]
    assert kinds == ["hero", "unsure", "heading", "body", "bullet", "question", "answer",
                     "source", "caveat_head", "caveat"]


def test_code_layout():
    kinds = [k for k, _ in bubble.parse(CODE, "Title") if k != "gap"]
    assert kinds == ["status", "hero", "caption", "caption", "file", "comment", "code", "code"]
    parsed = [k for k, _ in bubble.parse(CODE, "Title")]
    first = parsed.index("caption")
    assert parsed[first + 1] == "caption"          # captions stay together, no gap


def test_every_saved_shape_renders():
    for text in (QUIZ, CODE, "just one line", ""):
        bubble.styled(text, "Title")
