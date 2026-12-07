"""Serve the built React app: real files when they exist, index.html for client routes."""

from pathlib import Path, PurePosixPath, PureWindowsPath

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles


def is_safe_relative(full_path: str) -> bool:
    """Lexical check with no filesystem access: may this request path name a file under dist?

    Refuses NUL and backslashes (Windows separators, UNC and device prefixes), any path with a
    drive or root under Windows or POSIX rules, and any ".." segment. Runs before any Path
    operation, so a UNC path never reaches the OS.
    """
    if "\x00" in full_path or "\\" in full_path:
        return False
    if PureWindowsPath(full_path).anchor or PurePosixPath(full_path).anchor:
        return False
    return ".." not in full_path.split("/")


def mount_spa(app: FastAPI, dist: Path) -> None:
    root = dist.resolve()
    index = root / "index.html"
    if (root / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=root / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str) -> Response:
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found.")
        # Unsafe paths are never a file, so they fall through to index.html like any unknown route.
        if full_path and is_safe_relative(full_path):
            candidate = (root / full_path).resolve()
            # Defence in depth: a symlink under dist can resolve to a file outside it.
            if candidate.is_file() and candidate.is_relative_to(root):
                return FileResponse(candidate)
        if not index.is_file():
            return PlainTextResponse(
                "Web app not built. Run `npm run build` in apps/web.", status_code=503
            )
        return FileResponse(index, headers={"Cache-Control": "no-store"})
