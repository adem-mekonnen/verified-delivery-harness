"""Plant small bugs and count how many the holdouts catch."""
import ast, tempfile
from pathlib import Path
from src.examiner import verifier

SWAP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq}

def mutants(code, limit=10):
    def sites(tree):
        return [n for n in ast.walk(tree)
                if (isinstance(n, ast.Compare) and type(n.ops[0]) in SWAP)
                or (isinstance(n, ast.Constant) and type(n.value) is int and n.value > 1)]
    for i in range(min(limit, len(sites(ast.parse(code))))):
        tree = ast.parse(code)
        n = sites(tree)[i]
        if isinstance(n, ast.Compare):
            n.ops[0] = SWAP[type(n.ops[0])]()
        else:
            n.value += 1
        yield f"line {n.lineno}: {ast.unparse(n)}", ast.unparse(tree)

def score(code, cases):
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for what, mutated in mutants(code):
            f = Path(tmp) / "rules.py"
            f.write_text(mutated, encoding="utf-8")
            rows.append({"mutant": what, "caught": bool(verifier.run(f, cases, quiet=True))})
    return {"caught": sum(r["caught"] for r in rows), "total": len(rows), "mutants": rows}
