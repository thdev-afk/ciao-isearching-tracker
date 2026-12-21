"""Build safe, prefilled GitHub issue links for in-app feature suggestions."""
from __future__ import annotations

from urllib.parse import urlencode

REPOSITORY = "thdev-afk/ciao-isearching-tracker"
ISSUE_TEMPLATE = "feature_suggestion.md"


def build_feature_suggestion_url(title: str, details: str) -> str:
    clean_title = " ".join(str(title or "").split()).strip()
    clean_details = str(details or "").strip()
    if not clean_title:
        raise ValueError("Enter a short title for your idea.")
    if not clean_details:
        raise ValueError("Describe what you would like Ciao Tracker to do.")
    if len(clean_title) > 120:
        raise ValueError("Keep the idea title under 120 characters.")
    if len(clean_details) > 5000:
        raise ValueError("Keep the description under 5,000 characters.")
    if clean_title.lower().startswith("[feature idea]"):
        issue_title = clean_title
    else:
        issue_title = "[Feature Idea] " + clean_title
    body = (
        "<!-- ciao-feature-idea -->\n\n"
        + clean_details
        + "\n\n---\nSubmitted from Ciao Tracker."
    )
    query = urlencode({
        "template": ISSUE_TEMPLATE,
        "title": issue_title,
        "body": body,
    })
    return f"https://github.com/{REPOSITORY}/issues/new?{query}"
