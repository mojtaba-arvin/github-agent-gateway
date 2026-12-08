from __future__ import annotations

import re
import unittest
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"


class DocumentationLayoutTests(unittest.TestCase):
    def test_docs_root_contains_only_the_navigation_index(self):
        unexpected = sorted(
            path.relative_to(DOCS).as_posix()
            for path in DOCS.iterdir()
            if path.is_file() and path.name != "README.md"
        )
        self.assertEqual(unexpected, [])

    def test_every_local_markdown_link_resolves(self):
        pattern = re.compile(r"!??\[[^\]]*\]\(([^)]+)\)")
        failures = []
        for source in sorted(DOCS.rglob("*.md")):
            text = source.read_text(encoding="utf-8")
            for target in pattern.findall(text):
                target = target.strip().strip("<>")
                parsed = urlsplit(target)
                if parsed.scheme or parsed.netloc or not parsed.path:
                    continue
                relative = Path(unquote(parsed.path))
                resolved = (source.parent / relative).resolve()
                if not resolved.exists():
                    failures.append(f"{source.relative_to(ROOT)} -> {target}")
        self.assertEqual(failures, [], "Broken local documentation links:\n" + "\n".join(failures))

    def test_documentation_index_links_resolve(self):
        index = (DOCS / "README.md").read_text(encoding="utf-8")
        for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", index):
            parsed = urlsplit(target)
            if parsed.scheme or parsed.netloc or not parsed.path:
                continue
            self.assertTrue((DOCS / unquote(parsed.path)).exists(), target)


if __name__ == "__main__":
    unittest.main()
