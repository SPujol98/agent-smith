from agent_smith.orchestrator.extraction import extract_code


def block(code: str) -> str:
    return f"Thought: let me look.\n```python\n{code}\n```\n"


def test_assignment_followed_by_print_is_not_printed_twice() -> None:
    code = "content = read_file('/testbed/a.py', 1, 100)\nprint(content)"
    assert extract_code(block(code)) == code


def test_multiline_block_ending_in_call_is_unchanged() -> None:
    code = "edit_file('/testbed/a.py', old_str='a', new_str='b')\nget_patch()"
    assert extract_code(block(code)) == code


def test_lone_assignment_gets_a_print() -> None:
    code = "content = read_file('/testbed/a.py', 1, 100)"
    assert extract_code(block(code)) == f"{code}\nprint(content)"


def test_lone_call_gets_a_print() -> None:
    code = "search_code('cotm')"
    assert extract_code(block(code)) == f"result = {code}\nprint(result)"


def test_lone_call_spanning_lines_gets_a_print() -> None:
    code = "edit_file(\n    '/testbed/a.py',\n    old_str='a', new_str='b'\n)"
    assert extract_code(block(code)) == f"result = {code}\nprint(result)"


def test_print_inside_string_argument_still_gets_a_print() -> None:
    code = "run_command('python -c \"print(1)\"')"
    assert extract_code(block(code)) == f"result = {code}\nprint(result)"


def test_print_and_final_answer_are_unchanged() -> None:
    assert extract_code(block("print(get_patch())")) == "print(get_patch())"
    code = "final_answer(get_patch())"
    assert extract_code(block(code)) == code


def test_method_call_and_invalid_code_are_unchanged() -> None:
    assert extract_code(block("x = obj.method()")) == "x = obj.method()"
    assert extract_code(block("read_file(")) == "read_file("


def test_lone_call_after_a_comment_gets_a_print() -> None:
    code = "# Look for the class.\nsearch_code('class Pipeline')"
    assert extract_code(block(code)) == (
        "# Look for the class.\n"
        "result = search_code('class Pipeline')\nprint(result)"
    )
