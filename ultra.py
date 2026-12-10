"""Ultra: the processing side of Homeostat.

Takes a batch of screenshots (with optional per-shot context recorded by the
capturing machine), perceives them into clean documents, works out what the
user was looking at and what they need answered, and delivers one Telegram
message: a short digest for the watch on top, the full answer below.

Two routes:
  - research: papers, websites, notes. One analysis call groups the material
    by topic and answers the explicit and implied questions.
  - exam: a self-contained task (quiz, coding exercise, math problem). It goes
    through the existing solve -> execute -> verify pipeline in main.py, fed
    with the cleaner Vision OCR text.

Job folder format (also used later by the network service):
  <job>/shot-1.png, shot-2.png, ...      screenshots in capture order
  <job>/manifest.json  (optional)
      {"directive": "...",
       "shots": [{"file": "shot-1.png", "app": "Safari",
                  "window": "...", "url": "...", "captured_at": "..."}]}
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pydantic

import delivery
import perception
from delivery import esc

ANALYSIS_PROMPT = """You are the analysis engine of a personal research assistant.
The user was reading on their computer (papers, websites, documentation, exams,
chats) and captured a series of screenshots. They want you to understand what
they were looking at and give them the answers they need, organised by topic.

The material below has already been cleaned: screenshots were OCR'd, scrolled
screenshots were stitched into continuous DOCUMENTS (D1, D2, ...), and static
UI (menus, address bars, sidebars) was removed where it could be detected.
Each document header names its source (URL, window title or app) when known.
OCR is good but not perfect: brackets may read as '|', and isolated characters
may be wrong. Read through such errors; mention one only if it changes meaning.

Your job:
1. Decide the KIND of session:
   - "exam": the material is essentially ONE self-contained task to solve
     (a multiple-choice question, a coding exercise, a math/logic problem,
     a test with submission feedback). Its answer must be produced and checked
     by a dedicated solver. A quiz, exam or reading test with SEVERAL
     questions is NOT "exam": it is "research", with one Q/A per question.
   - "research": anything else (reading papers, comparing sources, browsing
     documentation, reviewing websites, mixed material).
2. Group the documents into TOPICS. Several documents can share a topic; one
   document can feed several topics. Order topics by importance to the user.
3. For each topic, answer the questions the user needs answered:
   - explicit questions visible in the material (quiz items, questions in the
     text, highlighted questions, comments asking something);
   - the implied intent of the session (e.g. two papers on the same method ->
     how do they compare; a claim next to a table -> does the table support
     it; an error message -> what causes it and how to fix it).
   Answer precisely and concretely. Say when the material does not settle
   something, and separate what the screenshots state from your own knowledge.
   The user reads this on a phone: put the direct answer in the first
   sentence, then the justification; keep each summary to 3 sentences and each
   topic to at most 6 key points; skip anything the user did not need.
   Do not repeat a list of answers in the summary when each question has its
   own Q/A entry.
4. Write a WATCH DIGEST: 2 to 5 lines that the user will read on a small
   watch screen. Each line at most 55 characters, plain text, no markdown,
   most important answer first, each line self-explanatory
   (e.g. "Q1: B - dropout reduces variance", "Paper A beats B only <1B params").
   The first line must already be an answer: no title or greeting.
   For a quiz with several items, give the answers compactly, in order, as
   "1C 2A 3A ..." (wrap over lines as needed). If some answers are
   uncertain, add a line "Unsure: Q1 Q12". Do not comment on which options
   look selected: OCR reads empty and filled radio buttons alike ("O", "•").
{directive_block}
Reply with one JSON object matching this JSON Schema:
{schema}
"""


class QA(pydantic.BaseModel):
    question: str
    answer: str
    confidence: str = pydantic.Field(
        default="medium", description="high | medium | low")
    basis: str = pydantic.Field(
        default="screenshots",
        description="screenshots | background knowledge | both")


class Topic(pydantic.BaseModel):
    title: str
    documents: List[str] = pydantic.Field(default_factory=list,
                                          description="document ids, e.g. ['D1','D3']")
    summary: str = ""
    key_points: List[str] = pydantic.Field(default_factory=list)
    qa: List[QA] = pydantic.Field(default_factory=list)


class Analysis(pydantic.BaseModel):
    kind: str = pydantic.Field(description="research | exam")
    title: str = pydantic.Field(description="short title for the whole session")
    topics: List[Topic] = pydantic.Field(default_factory=list)
    watch_digest: List[str] = pydantic.Field(default_factory=list)
    caveats: List[str] = pydantic.Field(default_factory=list)


# A coding challenge is one task even when the model lists its parts (or its
# sample cases) as several questions: it must reach the verifying solver.
_CODING_MARKERS = re.compile(
    r"Sample (Input|Output)|Function Description|Complete the \w+ function|"
    r"Constraints\s*$|Input Format|Output Format|class Solution\b|def \w+\(|"
    r"public static \w+|Example \d+:\s*$", re.I | re.M)


def looks_like_coding_task(perceived) -> bool:
    text = "\n".join(d.text for d in perceived.documents)
    return len({m.group(0).lower() for m in _CODING_MARKERS.finditer(text)}) >= 2


# ---------------------------------------------------------------------------
def load_job(job_dir: Path) -> Tuple[List[Path], List[Dict[str, str]], Optional[str]]:
    manifest_path = job_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    shots = manifest.get("shots") or []
    if shots:
        paths = [job_dir / s["file"] for s in shots]
        contexts = [{k: str(v) for k, v in s.items() if k != "file"} for s in shots]
    else:
        paths = sorted(job_dir.glob("*.png"), key=_natural_key)
        contexts = [{} for _ in paths]
    if not paths:
        raise RuntimeError(f"No screenshots in {job_dir}")
    return paths, contexts, (manifest.get("directive") or None)


_NUMBER_WORDS = {w: n for n, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}


def _natural_key(p: Path):
    """shot-2 before shot-10, and 'two' before 'ten' for number-word names."""
    import re
    if p.stem.lower() in _NUMBER_WORDS:
        return [_NUMBER_WORDS[p.stem.lower()]]
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", p.name)]


# ---------------------------------------------------------------------------
def analyze(perceived: perception.Perception, directive: Optional[str] = None,
            llm=None) -> Analysis:
    import main as core
    llm = llm or core.LLMClient()
    directive_block = (
        f"\nUSER DIRECTIVE (steer the analysis by it, without ignoring the material):\n"
        f"{directive}\n" if directive else "")
    prompt = ANALYSIS_PROMPT.format(
        directive_block=directive_block,
        schema=json.dumps(Analysis.model_json_schema(), indent=1))
    last_error = None
    for _ in range(core.MAX_RETRIES_LLM + 1):
        raw = llm._llm_online(prompt, perceived.render(), expect_json=True)
        try:
            return Analysis.model_validate(json.loads(raw))
        except Exception as e:  # malformed JSON: ask again
            last_error = e
    raise RuntimeError(f"analysis failed: {last_error}")


# ---------------------------------------------------------------------------
def research_message(job_label: str, analysis: Analysis,
                     perceived: perception.Perception) -> Tuple[str, List[str]]:
    # No header: the watch shows the sender ("Assistant") already, and its
    # few visible lines are for answers.
    digest = delivery.fit_digest("", analysis.watch_digest)
    sources = {d.id: d.source for d in perceived.documents}
    blocks = [f"<b>{esc(analysis.title)}</b>"]
    for n, t in enumerate(analysis.topics, start=1):
        parts = [f"<b>{n}. {esc(t.title)}</b>"]
        if t.summary:
            parts.append(esc(t.summary))
        for p in t.key_points:
            parts.append(f"• {esc(p)}")
        for qa in t.qa:
            conf = "" if qa.confidence == "high" else f" <i>({esc(qa.confidence)} confidence)</i>"
            basis = "" if qa.basis == "screenshots" else f" <i>[{esc(qa.basis)}]</i>"
            parts.append(f"\n<b>Q:</b> {esc(qa.question)}\n<b>A:</b> {esc(qa.answer)}{conf}{basis}")
        srcs = [sources.get(d, "") for d in t.documents]
        srcs = [s for s in srcs if s]
        if srcs:
            parts.append("<i>Sources: " + esc("; ".join(dict.fromkeys(srcs))) + "</i>")
        blocks.append("\n".join(parts))
    if analysis.caveats:
        blocks.append("<i>Caveats:</i>\n" + "\n".join(f"• {esc(c)}" for c in analysis.caveats))
    return digest, blocks


def run_exam(paths: List[Path], perceived: perception.Perception,
             directive: Optional[str]) -> Tuple[int, dict]:
    """Route a self-contained task through main.py's verified solver."""
    import main as core
    pipeline = core.ExamPipeline()
    images = []
    for shot in perceived.shots:
        img = core.ScreenshotManager.load_image_files([shot.path], ocr=False)[0]
        img.index = shot.index
        img.ocr_text = perceived.shot_text(shot.index)
        images.append(img)
    pipeline.session_images = core.ScreenshotManager.mark_duplicates(images)
    if directive:
        pipeline.loaded_directive = {"text": directive, "source": "user"}
    qid = pipeline._run_pipeline("process")
    row = pipeline.db.get_question(qid)
    return qid, {k: row[k] for k in row.keys()} if row is not None else {}


def exam_message(job_label: str, qid: int, row: dict,
                 analysis: Analysis) -> Tuple[str, List[str], List[tuple]]:
    answer = (row.get("proposed_answer") or "").strip()
    verdict = {"VERIFIED": "verified", "FAILED_VERIFICATION": "NOT verified",
               "PROPOSED": "proposed"}.get(str(row.get("correctness") or "").upper(),
                                           str(row.get("correctness") or "unchecked").lower())
    ptype = row.get("problem_type") or "task"
    # Short: the watch has few lines, and the sender ("Assistant") is shown.
    mark = {"verified": "✓", "NOT verified": "✗"}.get(verdict, "·")
    short = {"multiple-choice": "MC", "programming": "code"}.get(ptype, ptype)
    header = f"{mark} {short} · {verdict}"
    mc = _mc_answer(answer) if ptype == "multiple-choice" else None
    if mc is not None:
        picked, reasoning = mc
        labels = _mc_option_labels(row.get("full_question") or "")
        options = [labels.get(int(p), chr(64 + int(p)) if 0 < int(p) <= 26 else f"option {p}")
                   if p.isdigit() else p for p in picked]
        first = (f"Answer: {', '.join(options)}" if options
                 else "No answer given - see phone")
        lines = [first, reasoning]
        answer = (f"Answer: {', '.join(options) or '(none)'}\n\n{reasoning}").strip()
    elif ptype == "programming":
        lines = list(analysis.watch_digest) or ["Code ready: see phone"]
    else:
        lines = ([answer.splitlines()[0]] if answer else ["No answer produced"]) \
            + list(analysis.watch_digest)
    digest = delivery.fit_digest(header, lines)
    blocks = [f"<b>{esc(analysis.title)}</b>",
              f"<b>Problem #{qid}</b> · {esc(ptype)} · {esc(verdict)}"]
    if row.get("status_note"):
        blocks.append(f"<i>{esc(row['status_note'])}</i>")
    attachments: List[tuple] = []
    if answer:
        if ptype == "programming":
            if len(answer) > 3500:
                attachments.append((f"solution_{qid}.py", answer))
                blocks.append("<i>Full solution attached as a file.</i>")
            else:
                blocks.append(f"<pre>{esc(answer)}</pre>")
        else:
            blocks.append(esc(answer))
    return digest, blocks, attachments


def clipboard_text(kind: str, result: dict, digest: str, blocks: List[str]) -> str:
    """What lands on the capturing Mac's clipboard: the code or answer for an
    exam, the readable full answer for research."""
    import html
    import re
    exam = result.get("exam") or {}
    if kind == "exam" and exam.get("proposed_answer"):
        if exam.get("problem_type") == "multiple-choice":
            return digest.split("\n", 1)[1] if "\n" in digest else digest
        return exam["proposed_answer"]
    text = "\n\n".join(blocks)
    return html.unescape(re.sub(r"</?[a-zA-Z][^>]*>", "", text)).strip()


def _mc_option_labels(question: str) -> Dict[int, str]:
    """1-based option number -> its visible label, e.g. 3 -> 'C) O(n)'."""
    import re
    # "A) text", "A. text", "(A) text", or a bare "(A)" whose content (e.g. a
    # stacked fraction) is on the following lines. Lettered options win over
    # numbered ones, so a question number ("7. If f(x)...") is not option 1.
    letters = [m for m in re.finditer(
        r"(?m)^\s*\(?([A-Ha-h])[\).:](?:\s+(.*))?$", question)]
    if len(letters) >= 2:
        return {n: " ".join(f"{m.group(1).upper()}) {m.group(2) or ''}".split())[:60]
                for n, m in enumerate(letters, start=1)}
    opts = [m.group(0).strip() for m in
            re.finditer(r"(?m)^\s*(?:[A-Ha-h]|[1-9])[\).:]\s+.+$", question)]
    return {n: " ".join(o.split())[:60] for n, o in enumerate(opts, start=1)}


def _mc_answer(answer: str):
    """The multiple-choice stage stores JSON: {"answer": [...], "reasoning": ...}."""
    try:
        obj = json.loads(answer)
    except (TypeError, ValueError):
        return None
    if not isinstance(obj, dict):
        return None
    options = [str(o) for o in (obj.get("answer") or [])]
    return options, str(obj.get("reasoning") or "").strip()


def answer_text(digest: str, blocks: List[str], attachments: List[tuple] = ()) -> str:
    """The whole answer as plain text for the Mac's answer bubble: digest,
    then every block (code kept as ``` fences), then attached files."""
    import html as _html
    import re
    parts = [digest.strip()]
    for b in blocks:
        b = re.sub(r"(?s)<pre[^>]*>(?:<code[^>]*>)?(.*?)(?:</code>)?</pre>",
                   lambda m: "\n```\n" + m.group(1).strip("\n") + "\n```\n", b)
        b = re.sub(r"(?i)<br\s*/?>", "\n", b)
        b = re.sub(r"</?[a-zA-Z][^>]*>", "", b)
        parts.append(_html.unescape(b).strip())
    for filename, content in attachments:
        parts.append(f"{filename}\n```\n{str(content).rstrip()}\n```")
    return "\n\n".join(p for p in parts if p)


# ---------------------------------------------------------------------------
def process_job(job_dir: Path, send: bool = True, force_kind: Optional[str] = None,
                log=print) -> dict:
    job_dir = Path(job_dir)
    paths, contexts, directive = load_job(job_dir)
    t0 = time.monotonic()
    perceived = perception.perceive(paths, contexts)
    t_perceive = time.monotonic() - t0
    engines = sorted({s.ocr_engine for s in perceived.shots})
    log(f"[ULTRA] perceived {len(paths)} shot(s) -> {len(perceived.documents)} document(s) "
        f"in {t_perceive:.1f}s (OCR: {', '.join(engines)})")
    for d in perceived.documents:
        log(f"[ULTRA]   {d.id}: shots {d.shot_indexes} {d.relations or ''} "
            f"source={d.source or 'unknown'} chars={len(d.text)}")

    analysis = analyze(perceived, directive)
    kind = force_kind or analysis.kind
    n_questions = sum(len(t.qa) for t in analysis.topics)
    if (kind == "exam" and not force_kind and n_questions > 1
            and not looks_like_coding_task(perceived)):
        # The exam solver handles one task; a multi-question quiz is answered
        # question by question in the analysis itself.
        log(f"[ULTRA] {n_questions} questions: answering as a quiz, not a single task")
        kind = "research"
    log(f"[ULTRA] kind={kind} title={analysis.title!r} topics={len(analysis.topics)}")

    label = "HOMEOSTAT"
    attachments: List[tuple] = []
    result: dict = {"kind": kind, "analysis": analysis.model_dump(),
                    "documents": [d.__dict__ for d in perceived.documents]}
    if kind == "exam":
        qid, row = run_exam(paths, perceived, directive)
        digest, blocks, attachments = exam_message(label, qid, row, analysis)
        result.update(qid=qid, exam=row)
    else:
        digest, blocks = research_message(label, analysis, perceived)
    result.update(digest=digest, blocks=blocks,
                  clipboard=clipboard_text(kind, result, digest, blocks))

    import main as core
    core.ProvenanceLedger.record("ultra_job", {
        "job": str(job_dir), "kind": kind, "shots": len(paths),
        "documents": len(perceived.documents), "title": analysis.title,
        "digest": digest, "perceive_s": round(t_perceive, 2),
        "total_s": round(time.monotonic() - t0, 2)})

    messages = delivery.compose(digest, blocks)
    result["messages"] = messages
    result["title"] = analysis.title
    result["answer_text"] = answer_text(digest, blocks, attachments)
    (job_dir / "result.json").write_text(json.dumps(result, indent=1, default=str))

    log("\n[ULTRA] watch digest (" + str(len(digest.encode())) + " bytes):\n" + digest)
    manifest = job_dir / "manifest.json"
    if manifest.exists() and json.loads(manifest.read_text()).get("send") is False:
        send = False                # the Mini's menu: Telegram off
    import menubar
    if menubar.setting("telegram", True) is False:
        send = False                # this Mac's menu: Telegram off
    if send:
        tg = delivery.Telegram()
        if not tg.configured:
            log("[ULTRA] Telegram not configured (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID): not sent")
        else:
            try:
                n = tg.deliver(digest, blocks, attachments)
                log(f"[ULTRA] sent to Telegram ({n} message(s))")
                result["sent"] = n
            except Exception as e:
                # The answer exists: it still goes back to the Mini (clipboard,
                # F3 bubble) even if Telegram is unreachable.
                result["telegram_error"] = str(e)[:200]
                log(f"[ULTRA] Telegram delivery failed: {e}")
    return result
