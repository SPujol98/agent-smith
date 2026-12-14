# agent_smith/orchestrator/extraction.py
# A universal method for extracting code blocks from LLM response
import ast
import json
import re
from typing import Any


def _format_call(func_name: str, args: dict[str, Any]) -> str:
    args_str = ", ".join(f"{k}={v!r}" for k, v in args.items())
    return f"result = {func_name}({args_str})\nprint(result)"


def _parse_xml_parameters(content: str) -> dict[str, Any]:
    """Parse <parameter=key>value</parameter> or name=\"key\" variants."""
    params = re.findall(
        r"<parameter(?:=|\s+name=)[\"']?([a-zA-Z0-9_]+)[\"']?\s*>"
        r"(.*?)</parameter>",
        content,
        re.DOTALL,
    )
    return {name: value.strip() for name, value in params}


def _add_missing_print(code: str) -> str:
    """Print the result of a lone tool call, so its Observation isn't empty.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code
    if len(tree.body) != 1:
        return code
    stmt = tree.body[0]
    call = stmt.value if isinstance(stmt, (ast.Expr, ast.Assign)) else None
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)):
        return code
    if call.func.id in ("print", "final_answer"):
        return code
    if isinstance(stmt, ast.Expr):
        # Insert the assignment where the call starts, after any comments.
        lines = code.split("\n")
        row, col = stmt.lineno - 1, stmt.col_offset
        lines[row] = f"{lines[row][:col]}result = {lines[row][col:]}"
        return "\n".join(lines) + "\nprint(result)"
    if (
        isinstance(stmt, ast.Assign)
        and len(stmt.targets) == 1
        and isinstance(stmt.targets[0], ast.Name)
    ):
        return f"{code}\nprint({stmt.targets[0].id})"
    return code


PYTHON_BLOCK_PATTERN = r"```(?:python)?\s*(.*?)\s*```"


def has_code_block(llm_output: str) -> bool:
    """True if the answer contains a fenced code block."""
    return re.search(PYTHON_BLOCK_PATTERN, llm_output, re.DOTALL) is not None


def extract_code(llm_output: str) -> str:
    """A universal method for extracting code blocks from LLM response."""
    match = re.search(PYTHON_BLOCK_PATTERN, llm_output, re.DOTALL)
    if match:
        code = match.group(1).strip()
        return _add_missing_print(code)

    tc_match = re.search(
        r"<tool_call>\s*(.*?)\s*</tool_call>", llm_output, re.DOTALL
    )
    payload = tc_match.group(1).strip() if tc_match else None
    if payload is None:
        open_match = re.search(
            r"<tool_call>\s*(\{.+\})", llm_output, re.DOTALL
        )
        if open_match:
            payload = open_match.group(1).strip()
    if payload:
        try:
            data = json.loads(payload)
            name = data.get("name")
            if name:
                return _format_call(name, data.get("arguments", {}))
        except Exception:
            pass

    func_match = re.search(
        r"<function=([a-zA-Z0-9_]+)>(.*?)</function>",
        llm_output,
        re.DOTALL,
    )
    if func_match:
        func_name = func_match.group(1)
        args = _parse_xml_parameters(func_match.group(2))
        return _format_call(func_name, args)

    invoke_pattern = r'<invoke\s+name=["\'](.*?)["\']>(.*?)</invoke>'
    inv_match = re.search(invoke_pattern, llm_output, re.DOTALL)
    if inv_match:
        func_name = inv_match.group(1)
        params_content = inv_match.group(2)
        param_matches = re.findall(
            r'<parameter\s+name=["\'](.*?)["\']>(.*?)</parameter>',
            params_content,
            re.DOTALL,
        )
        if param_matches:
            args = {p[0]: p[1].strip() for p in param_matches}
            return _format_call(func_name, args)

    react_pattern = (
        r"Action:\s*([a-zA-Z0-9_]+)\s*"
        r"(?:\\n|\n)\s*"
        r"Action\s*Input:\s*"
        r"(.+?)(?:\n|$)"
    )
    react_match = re.search(
        react_pattern,
        llm_output,
        re.IGNORECASE | re.DOTALL,
    )
    if react_match:
        func_name = react_match.group(1).strip()
        raw_input = react_match.group(2).strip()

        try:
            if raw_input.startswith("{") and raw_input.endswith("}"):
                args_dict = json.loads(raw_input)
                return _format_call(func_name, args_dict)
            else:
                return f"result = {func_name}({raw_input})\nprint(result)"
        except Exception:
            pass

    return llm_output.strip()
