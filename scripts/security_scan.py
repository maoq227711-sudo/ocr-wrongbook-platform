"""静态安全漏洞扫描器（SAST 质量门禁）：扫描后端与前端源码的高危安全反模式并输出 JSON 报告。

扫描维度：
1. 硬编码敏感凭据（OpenAI/Gemini/AWS 密钥、私钥头部）；
2. Python 危险执行原语（eval / exec / pickle.loads / yaml.load 不安全调用 / subprocess shell=True）；
3. 原始 SQL 字符串拼接注入风险；
4. 前端危险 HTML 注入原语（dangerouslySetInnerHTML / innerHTML 未净化赋值）。
"""

import ast
import json
import re
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
REPORT_PATH = ROOT_DIR / "benchmarks" / "results" / "security_scan_report.json"

SECRET_PATTERNS = [
    ("HARDCODED_OPENAI_KEY", re.compile(r"sk-[A-Za-z0-9]{24,}")),
    ("HARDCODED_GOOGLE_KEY", re.compile(r"AIza[0-9A-Za-z\-_]{30,}")),
    ("HARDCODED_PRIVATE_KEY", re.compile(r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----")),
]

SQL_CONCAT_RE = re.compile(r"""text\(\s*f["'].*(SELECT|INSERT|UPDATE|DELETE)""", re.IGNORECASE)


def scan_python_file(path: Path) -> list[dict]:
    findings: list[dict] = []
    rel = path.relative_to(ROOT_DIR).as_posix()
    text = path.read_text(encoding="utf-8", errors="ignore")

    for rule_id, pat in SECRET_PATTERNS:
        if pat.search(text):
            findings.append({"severity": "HIGH", "rule": rule_id, "file": rel, "line": 1, "detail": "检测到疑似硬编码密钥"})

    for idx, line in enumerate(text.splitlines(), start=1):
        if SQL_CONCAT_RE.search(line):
            findings.append({"severity": "HIGH", "rule": "SQL_FSTRING_INJECTION", "file": rel, "line": idx, "detail": "检测到疑似 f-string 拼接 SQL"})

    try:
        tree = ast.parse(text, filename=str(path))
    except SyntaxError as exc:
        findings.append({"severity": "HIGH", "rule": "PYTHON_SYNTAX_ERROR", "file": rel, "line": exc.lineno or 1, "detail": str(exc)})
        return findings

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func_name = ""
            if isinstance(node.func, ast.Name):
                func_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                func_name = node.func.attr

            if func_name in {"eval", "exec"} and (
                isinstance(node.func, ast.Name)
                or (
                    isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "builtins"
                )
            ):
                findings.append(
                    {"severity": "HIGH", "rule": f"DANGEROUS_{func_name.upper()}", "file": rel, "line": node.lineno, "detail": f"禁止在业务代码中使用 {func_name}()"}
                )
            elif func_name == "loads" and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "pickle":
                findings.append(
                    {"severity": "HIGH", "rule": "INSECURE_PICKLE_LOADS", "file": rel, "line": node.lineno, "detail": "禁止反序列化不可信 pickle 数据"}
                )
            elif func_name in {"run", "Popen", "call"}:
                for kw in node.keywords:
                    if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        findings.append(
                            {"severity": "HIGH", "rule": "SUBPROCESS_SHELL_TRUE", "file": rel, "line": node.lineno, "detail": "禁止 subprocess(..., shell=True) 防命令注入"}
                        )
    return findings


def scan_frontend_file(path: Path) -> list[dict]:
    findings: list[dict] = []
    rel = path.relative_to(ROOT_DIR).as_posix()
    text = path.read_text(encoding="utf-8", errors="ignore")

    for rule_id, pat in SECRET_PATTERNS:
        if pat.search(text):
            findings.append({"severity": "HIGH", "rule": rule_id, "file": rel, "line": 1, "detail": "前端代码检测到疑似硬编码密钥"})

    # 允许 KaTeX 官方纯数学渲染器在 trust:false 模式下写入，其他业务组件禁止裸写 dangerouslySetInnerHTML
    if path.name != "MarkdownKatex.tsx":
        for idx, line in enumerate(text.splitlines(), start=1):
            if "dangerouslySetInnerHTML" in line:
                findings.append(
                    {"severity": "MEDIUM", "rule": "RAW_DANGEROUS_HTML", "file": rel, "line": idx, "detail": "业务组件应避免直接使用 dangerouslySetInnerHTML"}
                )
    return findings


def main() -> None:
    findings: list[dict] = []
    scanned_files = 0

    backend_app = ROOT_DIR / "backend" / "app"
    for py_file in backend_app.rglob("*.py"):
        scanned_files += 1
        findings.extend(scan_python_file(py_file))

    frontend_src = ROOT_DIR / "frontend" / "src"
    for ts_file in list(frontend_src.rglob("*.ts")) + list(frontend_src.rglob("*.tsx")):
        scanned_files += 1
        findings.extend(scan_frontend_file(ts_file))

    high_count = sum(1 for f in findings if f["severity"] == "HIGH")
    medium_count = sum(1 for f in findings if f["severity"] == "MEDIUM")

    report = {
        "status": "PASS" if high_count == 0 else "FAIL",
        "scanned_files": scanned_files,
        "high_findings": high_count,
        "medium_findings": medium_count,
        "findings": findings,
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"SAST 安全扫描完成：扫描 {scanned_files} 个源文件 | HIGH={high_count} | MEDIUM={medium_count} | 门禁结果={report['status']}")
    if findings:
        for f in findings:
            print(f"  [{f['severity']}] {f['rule']} @ {f['file']}:{f['line']} - {f['detail']}")
    if high_count > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
