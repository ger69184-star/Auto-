"""
v5.5.1 «Полировка»: единая версия, целостность update.bat / .bat-файлов, подпись Telegram, мелочи интерфейса.
"""
from __future__ import annotations

import html
import re
import subprocess
import unittest
from pathlib import Path

import app
from app import telegram

ROOT = Path(__file__).resolve().parent.parent


class TestVersion(unittest.TestCase):
    def test_single_version_everywhere(self):
        v = app.__version__
        self.assertRegex(v, r"^\d+\.\d+\.\d+$")
        page = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        self.assertIn(f'<span class="ver-tag">{v}</span>', page)
        self.assertIn(f"<title>Auto-Avito {v} —", page)
        self.assertIn(f"Текущая версия — {v}.", (ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertRegex((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), rf"(?m)^## \S+ Версия {re.escape(v)} ")
        from app import main

        self.assertEqual(main.app.version, v)

    def test_run_py_has_no_hardcoded_version(self):
        src = (ROOT / "run.py").read_text(encoding="utf-8")
        self.assertNotRegex(src, r"Auto-Avito \d+\.\d+")
        self.assertIn("__version__", src)


class TestWindowsScripts(unittest.TestCase):
    def test_bat_files_crlf_no_bom(self):
        bats = sorted(ROOT.glob("*.bat"))
        self.assertGreaterEqual({b.name for b in bats}, {"start.bat", "update.bat", "model.bat"})
        for b in bats:
            raw = b.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"{b.name}: BOM ломает первую команду cmd")
            lines = raw.split(b"\n")[:-1]
            self.assertTrue(lines and all(x.endswith(b"\r") for x in lines), f"{b.name}: нужны переводы строк CRLF")
            raw.decode("utf-8")

    def test_update_bat_copies_every_project_file(self):
        """ZIP-обновление (без Git) должно привозить все файлы проекта верхнего уровня."""
        src = (ROOT / "update.bat").read_text(encoding="utf-8")
        m = re.search(r"foreach \(\$item in @\(([^)]*)\)\)", src)
        self.assertIsNotNone(m)
        listed = set(re.findall(r"'([^']+)'", m.group(1)))
        try:
            out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
            tracked = {p.split("/")[0] for p in out.split()}
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("git недоступен")
        tracked.discard("update.bat")  # заменяется отдельно, последней строкой
        missing = {t for t in tracked if t not in listed and (ROOT / t).exists()}
        self.assertEqual(missing, set(), "update.bat не копирует эти файлы при обновлении ZIP-архивом")


class TestTelegramCaption(unittest.TestCase):
    def test_short_unchanged(self):
        self.assertEqual(telegram._caption("<b>ok</b>\nline"), "<b>ok</b>\nline")

    def test_cut_by_lines(self):
        text = "<b>Заголовок</b>\n" + "\n".join(f"строка {i} " + "x" * 40 for i in range(60))
        cap = telegram._caption(text)
        self.assertLessEqual(len(cap), 1024)
        self.assertTrue(cap.startswith("<b>Заголовок</b>"))
        self.assertEqual(cap.count("<b>"), cap.count("</b>"))

    def test_huge_first_line_with_entities_fits(self):
        for first in ("<b>" + "&" * 2000 + "</b>", "<b>" + "Tom & Jerry " * 200 + "</b>", "a" * 5000):
            cap = telegram._caption(first + "\nвторая")
            self.assertLessEqual(len(cap), 1024)
            self.assertNotRegex(cap, r"&[a-z]*$")  # сущность не разрезана
            self.assertNotIn("<", cap)
            self.assertTrue(html.unescape(cap))


class TestUiPolish(unittest.TestCase):
    page = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")

    def test_no_version_marks_in_ui(self):
        visible = re.sub(r"<script[\s\S]*?</script>|<!--[\s\S]*?-->", "", self.page)
        visible = re.sub(r"<title>.*?</title>|<span class=\"ver-tag\">.*?</span>", "", visible)
        self.assertNotRegex(visible, r"\(v\d\.\d\)|\bv\d\.\d+\b")

    def test_head_meta_and_icon(self):
        for frag in ('rel="icon"', 'name="theme-color"', 'name="description"', 'lang="ru"'):
            self.assertIn(frag, self.page)

    def test_icon_only_buttons_labelled(self):
        for m in re.finditer(r"<button([^>]*)>([^<]*)</button>", self.page):
            attrs, text = m.group(1), m.group(2).strip()
            if text and not re.search(r"[A-Za-zА-Яа-яЁё0-9]", text):
                self.assertTrue("aria-label" in attrs or "title" in attrs, f"кнопка-значок без подписи: {text}")


if __name__ == "__main__":
    unittest.main()
