# agent_smith/orchestrator/extraction.py
# A universal method for extracting code blocks from LLM response
import json
import re


def _format_call(func_name: str, args: dict) -> str:
    args_str = ", ".join(f"{k}={v!r}" for k, v in args.items())
    return f"result = {func_name}({args_str})\nprint(result)"


def _parse_xml_parameters(content: str) -> dict:
    """Parse <parameter=key>value</parameter> or name=\"key\" variants."""
    params = re.findall(
        r"<parameter(?:=|\s+name=)[\"']?([a-zA-Z0-9_]+)[\"']?\s*>"
        r"(.*?)</parameter>",
        content,
        re.DOTALL,
    )
    return {name: value.strip() for name, value in params}


def extract_code(llm_output: str) -> str:
    """A universal method for extracting code blocks from LLM response."""
    python_pattern = r"```(?:python)?\s*(.*?)\s*```"
    match = re.search(python_pattern, llm_output, re.DOTALL)
    if match:
        code = match.group(1).strip()
        # Bare tool calls without an outer print() produce empty Observations.
        # Ignore print( inside string literals (e.g. python -c "...").
        if (
            "final_answer(" not in code
            and not code.startswith("print(")
            and re.fullmatch(
                r"(?:[a-zA-Z_]\w*\s*=\s*)?[a-zA-Z_]\w*\([\s\S]*\)",
                code,
            )
        ):
            lhs = code.split("(", 1)[0]
            if "=" in lhs:
                var = lhs.split("=", 1)[0].strip()
                return f"{code}\nprint({var})"
            return f"result = {code}\nprint(result)"
        return code

    # Hermes JSON: <tool_call>{"name": ..., "arguments": {...}}</tool_call>
    # Closing tag may be absent when used as a stop sequence.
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

    # Qwen / XML-style: <function=name><parameter=k>v</parameter></function>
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
