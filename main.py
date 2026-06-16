"""
online-compiler / main.py
─────────────────────────
Pure local-subprocess execution.
No Docker daemon needed — works on Render out of the box.

Endpoints:
  POST /execute        – run code, returns output
  GET  /health         – liveness check
  GET  /languages      – list supported languages
"""

import asyncio
import logging
import os
import shutil
import subprocess
import uuid

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, field_validator
from contextlib import asynccontextmanager

# ── Logging ────────────────────────────────────────────────────────────────
logging.basicConfig(level=logging.INFO, format="%(levelname)s | %(message)s")
log = logging.getLogger(__name__)

# ── Constants ──────────────────────────────────────────────────────────────
TEMP_DIR    = "/tmp/compiler_exec"
TIMEOUT_SEC = 15          # seconds before we kill execution
MAX_CODE    = 64_000      # bytes

os.makedirs(TEMP_DIR, exist_ok=True)


# ── Language registry ──────────────────────────────────────────────────────
# Each entry:
#   filename  – source file written into the temp work-dir
#   cmd       – callable(work_dir: str) -> list[str]  passed to subprocess
#   label     – human-readable display name

def _python_cmd(wd: str) -> list[str]:
    return ["python3", os.path.join(wd, "solution.py")]

def _cpp_cmd(wd: str) -> list[str]:
    src = os.path.join(wd, "main.cpp")
    out = os.path.join(wd, "main_bin")
    return ["sh", "-c", f'g++ -O2 -o "{out}" "{src}" 2>&1 && "{out}"']

def _java_cmd(wd: str) -> list[str]:
    src = os.path.join(wd, "Main.java")
    return [
        "sh", "-c",
        f'export PATH="$PATH:/usr/lib/jvm/java-21-openjdk/bin:'
        f'/usr/lib/jvm/java-21-amazon-corretto/bin" && '
        f'javac "{src}" 2>&1 && java -cp "{wd}" Main',
    ]

def _php_cmd(wd: str) -> list[str]:
    src = os.path.join(wd, "solution.php")
    return ["sh", "-c", f'php82 "{src}" 2>/dev/null || php "{src}"']

LANGUAGES: dict[str, dict] = {
    "python": {
        "filename": "solution.py",
        "cmd":      _python_cmd,
        "label":    "Python 3.11",
    },
    "cpp": {
        "filename": "main.cpp",
        "cmd":      _cpp_cmd,
        "label":    "C++ (GCC 13)",
    },
    "java": {
        "filename": "Main.java",
        "cmd":      _java_cmd,
        "label":    "Java 21 (OpenJDK)",
    },
    "php": {
        "filename": "solution.php",
        "cmd":      _php_cmd,
        "label":    "PHP 8.2",
    },
}


# ── Startup: log which runtimes are present ────────────────────────────────
def _check_runtimes() -> None:
    checks = {
        "python3": ["python3", "--version"],
        "g++":     ["g++",     "--version"],
        "javac":   ["sh", "-c",
                    "export PATH=$PATH:/usr/lib/jvm/java-21-openjdk/bin && javac -version"],
        "php":     ["sh", "-c", "php82 -v 2>/dev/null || php -v"],
    }
    log.info("Runtime check:")
    for name, cmd in checks.items():
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            first = (r.stdout + r.stderr).strip().splitlines()
            version = first[0] if first else "ok"
            log.info("  %-8s ✓  %s", name, version)
        except Exception as exc:
            log.warning("  %-8s ✗  %s", name, exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("Online Compiler API starting (local subprocess mode).")
    _check_runtimes()
    yield
    log.info("Online Compiler API shutting down.")


# ── App ────────────────────────────────────────────────────────────────────
app = FastAPI(
    title="Online Compiler API",
    description="Execute Python, C++, Java, and PHP code safely via subprocess.",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],       # restrict to your domain in production if preferred
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


# ── Models ─────────────────────────────────────────────────────────────────
class ExecuteRequest(BaseModel):
    language: str
    code:     str

    @field_validator("language")
    @classmethod
    def validate_language(cls, v: str) -> str:
        v = v.lower().strip()
        if v not in LANGUAGES:
            supported = ", ".join(LANGUAGES.keys())
            raise ValueError(f"Unsupported language '{v}'. Supported: {supported}")
        return v

    @field_validator("code")
    @classmethod
    def validate_code(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("Code must not be empty.")
        if len(v) > MAX_CODE:
            raise ValueError(f"Code exceeds {MAX_CODE // 1000} KB limit.")
        return v


class ExecuteResponse(BaseModel):
    output:    str
    exit_code: int
    timed_out: bool
    language:  str


class LanguageInfo(BaseModel):
    key:   str
    label: str


# ── Core execution ─────────────────────────────────────────────────────────
def _execute(language: str, code: str) -> ExecuteResponse:
    """
    Write source to a temp dir, run the appropriate command,
    capture stdout+stderr, clean up, and return the result.
    """
    config   = LANGUAGES[language]
    work_dir = os.path.join(TEMP_DIR, str(uuid.uuid4()))
    os.makedirs(work_dir, mode=0o755, exist_ok=True)

    timed_out = False
    output    = ""
    exit_code = 0

    try:
        # Write source file
        src_path = os.path.join(work_dir, config["filename"])
        with open(src_path, "w", encoding="utf-8") as fh:
            fh.write(code)
        os.chmod(src_path, 0o644)

        cmd = config["cmd"](work_dir)
        log.info("Executing [%s]: %s", language, cmd)

        try:
            proc = subprocess.run(
                cmd,
                shell=False,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_SEC,
                cwd=work_dir,
            )
            output    = (proc.stdout + proc.stderr).strip() or "(no output)"
            exit_code = proc.returncode

        except subprocess.TimeoutExpired:
            timed_out = True
            exit_code = -1
            output    = f"⏱ Execution timed out after {TIMEOUT_SEC} seconds."

    except Exception as exc:
        log.exception("Unexpected error executing %s", language)
        exit_code = -1
        output    = f"Internal error: {exc}"

    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    return ExecuteResponse(
        output    = output,
        exit_code = exit_code,
        timed_out = timed_out,
        language  = language,
    )


# ── Routes ─────────────────────────────────────────────────────────────────
@app.post(
    "/execute",
    response_model=ExecuteResponse,
    summary="Execute code",
    description="Submit code in a supported language and get stdout/stderr back.",
)
async def execute(request: ExecuteRequest) -> ExecuteResponse:
    return await asyncio.to_thread(_execute, request.language, request.code)


@app.get(
    "/health",
    summary="Health check",
    description="Returns 200 OK when the API is running.",
)
async def health() -> dict:
    return {"status": "ok", "mode": "local-subprocess"}


@app.get(
    "/languages",
    response_model=list[LanguageInfo],
    summary="List supported languages",
    description="Returns all languages the API can execute.",
)
async def languages() -> list[LanguageInfo]:
    return [
        LanguageInfo(key=key, label=cfg["label"])
        for key, cfg in LANGUAGES.items()
    ]


# ── Entry point ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=False)