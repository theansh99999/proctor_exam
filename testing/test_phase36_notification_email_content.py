"""
testing/test_phase36_notification_email_content.py
--------------------------------------------------
What a recipient actually receives.

1. The HTML body is escaped: a candidate writes their own name and an examiner
   writes the assessment title, so both reach an inbox as data, not markup.
2. Links are absolute when APP_BASE_URL is configured. A relative "/dashboard"
   href has no page to resolve against in a mail client, so the button was dead
   in every notification email.
3. The catch-all branch (an event type without its own body) is escaped too.
"""
import os
os.environ["TESTING"] = "1"

import re
import unittest
from unittest.mock import patch

from core import config
from modules.notifications.templates.renderer import render_event_content

HOSTILE_NAME = '<b>Ana & "Co"</b>'
HOSTILE_TITLE = "Mid-term <script>alert(1)</script>"
EVENT_TYPES = (
    "assessment_published", "assessment_scheduled", "assignment_created", "assessment_rescheduled",
    "assessment_cancelled", "assessment_approaching_start", "assessment_reminder_24h",
    "assessment_reminder_1h", "assessment_submitted", "assessment_auto_submitted",
    "assessment_expired", "manual_grading_completed", "manual_grading_required",
)


class TestNotificationEmailContent(unittest.TestCase):
    def _render(self, event_type, base_url):
        with patch.object(config, "APP_BASE_URL", base_url):
            return render_event_content(
                event_type, HOSTILE_NAME, {"exam_title": HOSTILE_TITLE, "score": 82.5, "passed": True}
            )

    def test_every_event_type_escapes_the_name_and_the_title(self):
        for event_type in EVENT_TYPES:
            title, message, html = self._render(event_type, "https://exams.example.edu")
            self.assertNotIn("<script>", html, event_type)
            self.assertNotIn(HOSTILE_NAME, html, event_type)
            self.assertIn("&lt;b&gt;Ana", html, event_type)

    def test_every_event_type_links_absolutely_when_a_base_url_is_set(self):
        for event_type in EVENT_TYPES:
            title, message, html = self._render(event_type, "https://exams.example.edu")
            links = re.findall(r'href="([^"]+)"', html)
            self.assertTrue(links, event_type)
            for link in links:
                self.assertTrue(link.startswith("https://exams.example.edu/"), (event_type, link))

    def test_without_a_base_url_the_link_stays_relative(self):
        # Documented behaviour: no public origin configured means no absolute
        # link to build. The in-app notification still works.
        title, message, html = self._render("assessment_published", "")
        self.assertIn('href="/dashboard"', html)

    def test_catch_all_branch_escapes_its_content(self):
        with patch.object(config, "APP_BASE_URL", "https://exams.example.edu"):
            title, message, html = render_event_content(
                "some_event_without_its_own_body",
                HOSTILE_NAME,
                {"title": "<i>t</i>", "message": "<img src=x onerror=alert(1)>"},
            )
        self.assertNotIn("<img", html)
        self.assertNotIn(HOSTILE_NAME, html)
        self.assertIn("&lt;img", html)


if __name__ == "__main__":
    unittest.main()
