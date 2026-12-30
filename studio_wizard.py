"""Control-only shell. No session or per-user data is embedded in this page."""

from studio_pages import asset
from studio_viewer import REPORT_SUMMARY


WIZARD = asset("wizard.html").replace("{{report_summary}}", REPORT_SUMMARY)
