"""Build a realistic research job folder for an end-to-end Ultra test.

Session: a paper (scrolled over two shots), a blog post making a claim about
it, and a notes window holding the user's question. Usage:
    venv/bin/python tests/make_research_job.py OUT_DIR
"""
import json
import sys
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from test_perception import _screen  # noqa: E402

PAPER = textwrap.wrap(
    "Efficient Streaming Language Models with Attention Sinks. Abstract. Deploying large "
    "language models in streaming applications such as multi-round dialogue, where long "
    "interactions are expected, is urgently needed but poses two major challenges. Firstly, "
    "during the decoding stage, caching previous tokens' Key and Value states consumes "
    "extensive memory. Secondly, popular LLMs cannot generalize to longer texts than the "
    "training sequence length. Window attention, where only the most recent KVs are cached, "
    "is a natural approach, but we show that it fails when the text length surpasses the "
    "cache size. We observe an interesting phenomenon, namely attention sink, that keeping "
    "the KV of initial tokens will largely recover the performance of window attention. In "
    "this paper, we first demonstrate that the emergence of attention sink is due to the "
    "strong attention scores towards initial tokens as a sink even if they are not "
    "semantically important. Based on the above analysis, we introduce StreamingLLM, an "
    "efficient framework that enables LLMs trained with a finite length attention window to "
    "generalize to infinite sequence length without any fine-tuning. We show that StreamingLLM "
    "can enable Llama-2, MPT, Falcon, and Pythia to perform stable and efficient language "
    "modeling with up to 4 million tokens and more. In addition, we discover that adding a "
    "placeholder token as a dedicated attention sink during pre-training can further improve "
    "streaming deployment. In streaming settings, StreamingLLM outperforms the sliding window "
    "recomputation baseline by up to 22.2x speedup. Limitations: StreamingLLM does not expand "
    "the context window of the model, and it does not enhance its long-term memory. The model "
    "can only attend to the tokens in the cache, so information evicted from the cache cannot "
    "be retrieved. It is therefore not suited to tasks such as summarising a whole book.", 95)

BLOG = textwrap.wrap(
    "AI Weekly: Five papers you should know. 3. StreamingLLM (MIT, Meta). Thanks to attention "
    "sinks, Llama-2 can now read 4 million tokens at once, so you can finally paste an entire "
    "book series into the prompt and ask questions about any chapter. The trick is to keep the "
    "first four tokens in the cache forever. Fine-tuning is required to unlock this behaviour, "
    "but the authors release scripts for it.", 95)

NOTES = [
    "My questions for tonight:",
    "1. Is the blog right that StreamingLLM lets me ask about any chapter of a whole book?",
    "2. Does it need fine-tuning?",
    "3. How many initial tokens are kept as sinks, and why does that help?",
]


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    url_p = "arxiv.org/abs/2309.17453  Efficient Streaming Language Models with Attention Sinks"
    url_b = "aiweekly.example.com/five-papers  AI Weekly"
    side = ["Contents", "Abstract section", "Method section"]
    frames = [
        (_screen(url_p, PAPER, 0, side), {"app": "Safari", "url": "https://arxiv.org/abs/2309.17453"}),
        (_screen(url_p, PAPER, 300, side), {"app": "Safari", "url": "https://arxiv.org/abs/2309.17453"}),
        (_screen(url_b, BLOG, 0, ["Home", "Newsletter"]), {"app": "Safari", "url": "https://aiweekly.example.com/five-papers"}),
        (_screen("Notes  -  research questions", NOTES, 0, ["iCloud", "Notes folder"]), {"app": "Notes", "window": "Research questions"}),
    ]
    shots = []
    for n, (img, ctx) in enumerate(frames, start=1):
        name = f"shot-{n}.png"
        img.save(out / name)
        shots.append({"file": name, **ctx})
    (out / "manifest.json").write_text(json.dumps({"shots": shots}, indent=1))
    print(f"job written to {out} ({len(shots)} shots)")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
