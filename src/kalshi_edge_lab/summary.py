"""Optional: a local Ollama model writes a plain-English daily summary of the flagged gaps.

Talks only to the Ollama server on this machine (http://localhost:11434). Nothing leaves the
computer. If Ollama is not running the step is skipped with a message.
"""

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

OLLAMA = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
PREFERRED = ["qwen3:8b", "deepseek-r1:8b"]

SYSTEM = (
    "You write a short daily research note for one person about a prediction-market and "
    "sports-odds research log. Plain English, under 250 words, no hype. Rules: do not tell "
    "the reader to bet, trade or buy anything; do not give financial advice; describe gaps as "
    "'flagged for review'. Always mention that most apparent gaps disappear after fees, "
    "spreads and model error, and that the sample is small. Use only the numbers given."
)


def _local_only(url: str) -> None:
    host = urllib.parse.urlsplit(url).hostname or ""
    if host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError(f"summary only talks to a local Ollama, not {host!r}")


def installed_models() -> list[str]:
    _local_only(OLLAMA)
    with urllib.request.urlopen(f"{OLLAMA}/api/tags", timeout=5) as r:  # noqa: S310
        return [m["name"] for m in json.load(r).get("models", [])]


def pick_model(wanted: str | None = None) -> str:
    have = installed_models()
    for name in [wanted, *PREFERRED] if wanted else PREFERRED:
        if name in have:
            return name
    if not have:
        raise RuntimeError("Ollama has no models; run: ollama pull qwen3:8b")
    return have[0]


def generate(prompt: str, model: str) -> str:
    _local_only(OLLAMA)
    body = json.dumps(
        {
            "model": model,
            "system": SYSTEM,
            "prompt": prompt,
            "stream": False,
            "think": False,
            "options": {"temperature": 0.2},
        }
    ).encode()
    req = urllib.request.Request(
        f"{OLLAMA}/api/generate", data=body, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=600) as r:  # noqa: S310
            text = json.load(r).get("response", "")
    except urllib.error.HTTPError as exc:
        if exc.code == 400:  # older Ollama or a model without the think option
            req = urllib.request.Request(
                f"{OLLAMA}/api/generate",
                data=body.replace(b', "think": false', b""),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=600) as r:  # noqa: S310
                text = json.load(r).get("response", "")
        else:
            raise
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


def build_prompt(gaps_text: str, paper_text: str, backtest_headline: str) -> str:
    return (
        "How to read the gap table: 'kalshi ask+fee' is the cost in dollars of one contract "
        "that pays $1 if the team wins (so 0.50+0.017 costs $0.517). 'books fair (n)' is the "
        "sportsbooks' win probability with their margin removed, averaged over n books. "
        "'model' is our Elo/Poisson win probability. 'edge' is fair probability minus cost; "
        "+0.064 means the contract looks 6.4 cents cheap. A '*' marks flagged rows. "
        "For log loss and Brier, lower is better.\n\n"
        "Today's flagged gaps (Kalshi ask plus fee vs sportsbook consensus or model):\n"
        f"{gaps_text}\n\nPaper log so far:\n{paper_text}\n\n"
        f"Backtest context:\n{backtest_headline}\n\n"
        "Write the note: 1) what was flagged and how large the gaps are, 2) how the paper log "
        "is doing, 3) one sentence of caveats."
    )
