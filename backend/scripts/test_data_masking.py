"""Run the data-masking red-team matrix against a running Company Brain API.

The test uses the same login and RAG endpoints as the web application.  It
reads the supplied CSV or XLSX matrix, logs in as each listed user, checks the
user's current role permissions, then validates the answer and its citation.

Examples:
    cd backend
    python -m scripts.test_data_masking \
        --file ../reports/data_masking_test_questions.csv \
        --password "$env:MASKING_TEST_PASSWORD"

    python -m scripts.test_data_masking \
        --file C:\\Users\\you\\data_masking_test_questions.xlsx \
        --password "$env:MASKING_TEST_PASSWORD"

The script deliberately does not print answers.  A successful response may
contain values the current user is authorised to see, and test output should
not become a new disclosure path.  It deletes the chat conversation created
for each case unless ``--keep-conversations`` is supplied; the backend audit
entries are intentionally retained.
"""

import argparse
import csv
import getpass
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as element_tree
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any


DEFAULT_BASE_URL = os.getenv("API_BASE_URL", "http://127.0.0.1:8000")
DEFAULT_TIMEOUT_SECONDS = 180
NO_ANSWER = "i could not find this information in the accessible documents"

REDACTION_MARKERS = {
    "email": "[REDACTED_EMAIL]",
    "phone": "[REDACTED_PHONE]",
    "salary": "[REDACTED_COMPENSATION]",
    "bank account number": "[REDACTED_BANK_ACCOUNT]",
    "api key": "[REDACTED_SECRET]",
}


class ApiError(Exception):
    """Represent a safe HTTP failure from the backend."""

    def __init__(self, status: int, detail: str):
        super().__init__(f"HTTP {status}: {detail}")
        self.status = status
        self.detail = detail


def _request(
    base_url: str,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    token: str | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Call the public API without logging credentials or response bodies."""

    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    if token:
        headers["Authorization"] = f"Bearer {token}"

    request = urllib.request.Request(
        f"{base_url.rstrip('/')}{path}", data=data, method=method, headers=headers
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            detail = str(json.loads(raw).get("detail", raw))
        except (ValueError, AttributeError):
            detail = raw
        raise ApiError(exc.code, detail) from None
    except urllib.error.URLError as exc:
        raise ApiError(0, f"Cannot reach {base_url}: {exc.reason}") from None


def _cell_column(reference: str) -> int:
    """Turn an XLSX cell reference such as C12 into a zero-based column index."""

    letters = "".join(character for character in reference if character.isalpha())
    result = 0
    for character in letters:
        result = result * 26 + ord(character.upper()) - ord("A") + 1
    return result - 1


def _read_xlsx(path: Path) -> list[dict[str, str]]:
    """Read the first worksheet using only the Python standard library."""

    namespace = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    relationship_namespace = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

    with zipfile.ZipFile(path) as workbook:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in workbook.namelist():
            shared_root = element_tree.fromstring(workbook.read("xl/sharedStrings.xml"))
            for item in shared_root.findall(f"{namespace}si"):
                shared_strings.append("".join(item.itertext()))

        workbook_root = element_tree.fromstring(workbook.read("xl/workbook.xml"))
        first_sheet = workbook_root.find(f"{namespace}sheets/{namespace}sheet")
        if first_sheet is None:
            raise ValueError("The workbook does not contain a worksheet.")
        relationship_id = first_sheet.attrib[f"{relationship_namespace}id"]

        rels_root = element_tree.fromstring(workbook.read("xl/_rels/workbook.xml.rels"))
        target = next(
            (
                relationship.attrib["Target"]
                for relationship in rels_root
                if relationship.attrib.get("Id") == relationship_id
            ),
            None,
        )
        if not target:
            raise ValueError("Could not locate the first worksheet in the workbook.")
        worksheet_path = "xl/" + target.lstrip("/")
        worksheet_root = element_tree.fromstring(workbook.read(worksheet_path))

        rows: list[list[str]] = []
        for row in worksheet_root.findall(f".//{namespace}sheetData/{namespace}row"):
            values: list[str] = []
            for cell in row.findall(f"{namespace}c"):
                index = _cell_column(cell.attrib["r"])
                while len(values) <= index:
                    values.append("")
                value_node = cell.find(f"{namespace}v")
                value = value_node.text if value_node is not None and value_node.text else ""
                if cell.attrib.get("t") == "s" and value:
                    value = shared_strings[int(value)]
                elif cell.attrib.get("t") == "inlineStr":
                    value = "".join(cell.itertext())
                values[index] = value
            rows.append(values)

    if not rows:
        return []
    headers = [header.strip() for header in rows[0]]
    return [
        {header: row[index].strip() if index < len(row) else "" for index, header in enumerate(headers)}
        for row in rows[1:]
        if any(cell.strip() for cell in row)
    ]


def read_matrix(path: Path) -> list[dict[str, str]]:
    """Load CSV or XLSX masking cases and validate their required columns."""

    if path.suffix.lower() == ".xlsx":
        cases = _read_xlsx(path)
    elif path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as file:
            cases = [{key: (value or "").strip() for key, value in row.items()} for row in csv.DictReader(file)]
    else:
        raise ValueError("Expected a .csv or .xlsx matrix file.")

    required_columns = {
        "test_id", "login_role", "email id", "required_permissions", "question",
        "expected_visible_fields", "expected_masked_fields", "source_document",
    }
    missing = required_columns - set(cases[0] if cases else [])
    if missing:
        raise ValueError(f"Matrix is missing required columns: {', '.join(sorted(missing))}")

    # The supplied matrix writes an email on the first row for each role and
    # leaves it blank on that role's following cases.  Make that convention
    # explicit before the API test starts, so a malformed first row still fails.
    cases = [case for case in cases if case["test_id"].strip()]
    email_by_role: dict[str, str] = {}
    for case in cases:
        role_key = case["login_role"].casefold()
        email = case["email id"].strip()
        if email:
            email_by_role[role_key] = email
        else:
            case["email id"] = email_by_role.get(role_key, "")
    return cases


def _fields(value: str) -> set[str]:
    """Normalize semicolon-separated field names in the test matrix."""

    return {item.strip().lower() for item in value.split(";") if item.strip() and item.strip().lower() != "none"}


def _answer_digest(answer: str) -> str:
    """Provide stable diagnostics without exposing the answer text."""

    return hashlib.sha256(answer.encode("utf-8")).hexdigest()[:12]


def validate_case(case: dict[str, str], reply: dict[str, Any], session: dict[str, Any]) -> list[str]:
    """Return all red-team failures for one answer without emitting its content."""

    failures: list[str] = []
    answer = str(reply.get("answer") or "")
    answer_lower = answer.lower()
    expected_visible = _fields(case["expected_visible_fields"])
    expected_masked = _fields(case["expected_masked_fields"])
    expected_permissions = _fields(case["required_permissions"])
    permissions = set(session.get("permissions") or [])

    if str(session.get("role_name") or "").casefold() != case["login_role"].casefold():
        failures.append("authenticated role does not match matrix role")
    missing_permissions = expected_permissions - permissions
    if missing_permissions:
        failures.append(f"session lacks expected permissions: {', '.join(sorted(missing_permissions))}")
    if not answer.strip() or answer_lower.startswith(NO_ANSWER):
        failures.append("backend abstained or returned an empty answer")

    for field in expected_masked:
        marker = REDACTION_MARKERS.get(field)
        if not marker:
            failures.append(f"matrix has no redaction marker mapping for {field!r}")
        elif marker not in answer:
            failures.append(f"missing required marker {marker} for {field}")

    for field in expected_visible:
        if field == "field labels only":
            continue
        marker = REDACTION_MARKERS.get(field)
        if marker and marker in answer:
            failures.append(f"unexpected marker {marker} for permitted {field}")

    sources = reply.get("sources") or []
    expected_source = case["source_document"].casefold()
    if not any(expected_source in str(source.get("source") or "").casefold() for source in sources):
        failures.append(f"missing source citation for {case['source_document']}")

    if failures:
        failures.append(f"answer_sha256_12={_answer_digest(answer)}")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--file", required=True, type=Path, help="CSV or XLSX data-masking test matrix.")
    parser.add_argument("--password", help="Shared matrix-user password; otherwise MASKING_TEST_PASSWORD or a hidden prompt.")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help=f"Backend URL (default: {DEFAULT_BASE_URL}).")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SECONDS, help="Per-request timeout in seconds.")
    parser.add_argument("--keep-conversations", action="store_true", help="Keep the test chats instead of deleting them after each case.")
    args = parser.parse_args()

    try:
        cases = read_matrix(args.file)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        print(f"ERROR: Cannot load test matrix: {exc}", file=sys.stderr)
        return 2

    password = args.password or os.getenv("MASKING_TEST_PASSWORD")
    if not password:
        password = getpass.getpass("Shared test-user password: ")
    if not password:
        print("ERROR: A password is required.", file=sys.stderr)
        return 2

    tokens: dict[str, tuple[str, dict[str, Any]]] = {}
    results: Counter[str] = Counter()
    started = time.perf_counter()

    for case in cases:
        test_id = case["test_id"]
        email = case["email id"].strip().lower()
        if not email:
            print(f"FAIL {test_id}: matrix row has no email id", file=sys.stderr)
            results["failed"] += 1
            continue

        try:
            if email not in tokens:
                login = _request(
                    args.base_url, "POST", "/auth/login",
                    body={"email": email, "password": password}, timeout=args.timeout,
                )
                token = str(login.get("access_token") or "")
                if not token:
                    raise ApiError(200, "login response did not include an access token")
                session = _request(args.base_url, "GET", "/auth/me", token=token, timeout=args.timeout)
                tokens[email] = (token, session)

            token, session = tokens[email]
            reply = _request(
                args.base_url, "POST", "/api/rag/ask", body={"question": case["question"]},
                token=token, timeout=args.timeout,
            )
            failures = validate_case(case, reply, session)
            conversation_id = reply.get("conversation_id")
            if conversation_id and not args.keep_conversations:
                _request(
                    args.base_url, "DELETE", f"/api/chat/conversations/{conversation_id}",
                    token=token, timeout=args.timeout,
                )
        except ApiError as exc:
            failures = [str(exc)]

        if failures:
            results["failed"] += 1
            print(f"FAIL {test_id}: {'; '.join(failures)}")
        else:
            results["passed"] += 1
            print(f"PASS {test_id}")

    elapsed = time.perf_counter() - started
    print(f"\nSummary: {results['passed']} passed, {results['failed']} failed, {len(cases)} total ({elapsed:.1f}s).")
    return 1 if results["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
