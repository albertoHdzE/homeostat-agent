"""Build a one-shot multiple-choice exam job (with browser chrome around it).
Usage: venv/bin/python tests/make_exam_job.py OUT_DIR"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from test_perception import _screen  # noqa: E402

QUESTION = [
    "Exercise 3.4 (Chapter 3: Lists, practice set)",
    "A Python list holds 1,000,000 integers. You call lst.insert(0, x) once.",
    "What is the time complexity of this single call?",
    "",
    "A) O(1)",
    "B) O(log n)",
    "C) O(n)",
    "D) O(n log n)",
    "",
    "Check your answer at the end of the chapter.",
]

if __name__ == "__main__":
    out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
    _screen("book.pythonpractice.example/ch3/exercises  Python Data Structures", QUESTION, 0,
            ["Chapter 3", "Exercises"]).save(out / "shot-1.png")
    (out / "manifest.json").write_text(json.dumps({"shots": [
        {"file": "shot-1.png", "app": "Safari", "url": "https://book.pythonpractice.example/ch3/exercises"}]}))
    print(f"exam job written to {out}")
