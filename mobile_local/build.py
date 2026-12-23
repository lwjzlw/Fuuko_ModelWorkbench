from pathlib import Path

HERE = Path(__file__).resolve().parent
WEB = HERE.parent / "mobile_remote/web"


def web_assets():
    assets = {}
    for base, paths in (
        (HERE / "assets", (HERE / "assets").rglob("*")),
        (WEB, [WEB / "markdown.js", WEB / "markdown.css", *(WEB / "vendor/katex").rglob("*")]),
    ):
        for path in sorted(paths):
            if path.is_dir():
                continue
            name = path.relative_to(base).as_posix()
            if name in assets or not path.resolve().is_relative_to(base):
                raise ValueError(f"Duplicate or external asset: {name}")
            assets[name] = path
    for name in ("index.html", "vendor/katex/katex.min.js", "vendor/katex/katex.min.css", "vendor/katex/LICENSE"):
        if name not in assets:
            raise ValueError(f"Missing APK asset: {name}")
    return assets
