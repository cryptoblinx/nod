import subprocess
import sys


def test_importing_the_cli_does_not_load_any_llm_sdk():
    out = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, nod.cli; "
            "print(sorted(m for m in ('anthropic','httpx2','openai') if m in sys.modules))",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == "[]"
