"""
testing/test_phase47_icons.py
-----------------------------
Interface icons are inline SVG, not emoji.

The templates used emoji characters as icons (✅ 🎓 ⚙️ …). Whether those render
at all, and how, depends on the machine: a headless Chrome with no emoji font
draws empty boxes, and Windows, macOS and Android each draw them differently.
A placement demo must not show boxes, so every UI icon is now an inline SVG
that inherits the surrounding colour and size.

These tests keep emoji out of the templates and check the icon helper.
"""
import os
os.environ["TESTING"] = "1"

import glob
import re
import unittest

from fastapi.testclient import TestClient

from core.icons import EMOJI_TO_ICON, _PATHS, icon
from main import app
from testing.test_db import init_test_db

# Emoji and pictographs that would need an emoji font to render.
EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2100-\u21FF\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF]")


class TestIconHelper(unittest.TestCase):
    def test_known_icon_renders_an_inline_svg(self):
        markup = str(icon("check"))
        self.assertIn("<svg", markup)
        self.assertIn('viewBox="0 0 24 24"', markup)
        self.assertIn("currentColor", markup, "icons must inherit the text colour")
        self.assertIn('width="1em"', markup, "icons must inherit the text size")

    def test_unknown_icon_renders_nothing(self):
        self.assertEqual(str(icon("not-a-real-icon")), "")

    def test_every_mapped_emoji_points_at_a_real_icon(self):
        missing = sorted({name for name in EMOJI_TO_ICON.values() if name not in _PATHS})
        self.assertEqual(missing, [], f"emoji mapped to icons that do not exist: {missing}")


class TestTemplatesHaveNoEmojiIcons(unittest.TestCase):
    def test_no_template_uses_an_emoji_as_an_icon(self):
        offenders = {}
        for path in glob.glob("templates/**/*.html", recursive=True):
            text = open(path, encoding="utf-8").read()
            found = EMOJI_RE.findall(text)
            if found:
                offenders[path] = found[:5]
        self.assertEqual(offenders, {}, f"emoji left in templates: {offenders}")

    def test_icon_macros_are_not_used_inside_html_attributes(self):
        # An icon inside placeholder="..." or title="..." renders as markup in
        # the attribute; those must stay plain text.
        tag_re = re.compile(r"<[a-zA-Z][^<>]*>")
        offenders = []
        for path in glob.glob("templates/**/*.html", recursive=True):
            for tag in tag_re.findall(open(path, encoding="utf-8").read()):
                if "{{ icon(" in tag:
                    offenders.append(path)
        self.assertEqual(offenders, [])


class TestRenderedPageUsesSvgIcons(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        from testing.test_db import TestingSessionLocal
        from time_utils import utc_now
        from datetime import timedelta
        import auth as auth_module
        import models

        self.db = TestingSessionLocal()
        now = utc_now()
        org = models.Organization(name="Icon Org", slug="icon-org")
        self.db.add(org); self.db.commit()
        teacher = models.User(email="icon@example.com", name="Icon Teacher", role="teacher",
                              organization_id=org.id, password_hash=auth_module.get_password_hash("Pass123!"))
        self.db.add(teacher); self.db.commit()
        group = models.Group(name="Icon Group", teacher_id=teacher.id, organization_id=org.id)
        self.db.add(group); self.db.commit()
        self.exam = models.Exam(title="Icon Exam", group_id=group.id, creator_id=teacher.id,
                                organization_id=org.id, start_time=now - timedelta(minutes=5),
                                end_time=now + timedelta(hours=1), duration_minutes=60,
                                passing_marks=5, default_marks=2, timer_type="overall")
        self.db.add(self.exam); self.db.commit()
        self.headers = {"Authorization": f"Bearer {auth_module.create_access_token({'sub': teacher.email})}"}

    def tearDown(self):
        self.db.close()

    def test_dashboard_renders_svg_icons_and_no_emoji(self):
        response = self.client.get("/teacher/dashboard", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn('<svg class="icon', response.text)
        self.assertEqual(EMOJI_RE.findall(response.text), [], "an emoji icon is still in the page")

    def test_login_page_has_no_emoji(self):
        response = self.client.get("/login")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(EMOJI_RE.findall(response.text), [])


if __name__ == "__main__":
    unittest.main()
