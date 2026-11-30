import ast
import re
from pathlib import Path

from kalshi_edge_lab import safety

SRC = Path(__file__).resolve().parents[1] / "src"
ORDER_NAME = re.compile(r"(place|create|submit|send|post)_?orders?|create_?order", re.I)


def test_constants():
    assert safety.MAX_STAKE_USD == 1
    assert safety.DRY_RUN is True


def test_no_kalshi_client_module():
    names = [p.name.lower() for p in SRC.rglob("*.py")]
    assert not any("kalshi_client" in n or n.startswith("kalshi.") for n in names)


def test_src_has_no_order_placement():
    offenders = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if "kalshi" in mod.lower().replace("kalshi_edge_lab", ""):
                    offenders.append(f"{path}: imports {mod}")
                offenders += [
                    f"{path}: imports {a.name}" for a in node.names if ORDER_NAME.search(a.name)
                ]
            elif isinstance(node, ast.Import):
                offenders += [
                    f"{path}: imports {a.name}"
                    for a in node.names
                    if "kalshi" in a.name.lower().replace("kalshi_edge_lab", "")
                ]
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                if ORDER_NAME.search(node.name):
                    offenders.append(f"{path}: defines {node.name}")
            elif isinstance(node, ast.Call):
                fn = node.func
                called = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
                if ORDER_NAME.search(called):
                    offenders.append(f"{path}: calls {called}")
    assert offenders == []


def test_only_local_summary_sends_a_request_body():
    """Every outbound call is a GET, except the local Ollama call in summary.py."""
    offenders = []
    for path in SRC.rglob("*.py"):
        if path.name == "summary.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "data" or (
                        kw.arg == "method"
                        and isinstance(kw.value, ast.Constant)
                        and kw.value.value != "GET"
                    ):
                        offenders.append(f"{path}: {kw.arg}=")
    assert offenders == []


def test_paper_log_asserts_dry_run():
    text = (SRC / "kalshi_edge_lab" / "paper.py").read_text(encoding="utf-8")
    assert "assert DRY_RUN" in text
