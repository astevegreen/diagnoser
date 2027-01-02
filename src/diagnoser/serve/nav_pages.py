"""Which pages there are, for the sidebar, Records & setup and the tour. Only the lists: it imports nothing of ours."""

from __future__ import annotations

PROFILE_SCOPED_PATHS = frozenset({
    "/issues",
    "/medications",
    "/trends",
    "/trends/reports",
    "/diaries",
    "/duplicates",
    "/possibilities",
    "/briefs",
    "/card",
    "/garmin",
    "/genome",
    "/phone",
    "/lab-marks",
})

NAV_GROUPS = (
    ("Home", (("/", "Home"),)),
    # What the records say first; the work of getting records in second.
    ("Health", (("/issues", "Issues"), ("/medications", "Medications"), ("/trends", "Trends"), ("/diaries", "Diaries"), ("/briefs", "Briefs"), ("/possibilities", "Possibilities"), ("/garmin", "Garmin"), ("/genome", "Genome"))),
    ("Records", (("/review", "Review"), ("/spot-check", "Spot-check"), ("/duplicates", "Duplicates"), ("/inventory", "Inventory"))),
    ("Settings", (("/setup", "Setup"), ("/mappings", "LOINC map"), ("/ranges", "Set ranges"), ("/panels", "Panel names"), ("/safety", "Safety rules"), ("/sources", "Source map"),
                  ("/phone", "Phone queue"), ("/sent", "What was sent"), ("/share-check", "Share check"))),
)
# The groups the sidebar links one by one. The pages of every other group are listed on Records & setup
# (upkeep.py), so a new upkeep page is one more link above.
SIDEBAR_GROUPS = ("Home", "Health")
# Health pages the sidebar shows only for a person who has that data; their addresses always work.
DATA_PAGES = ("/garmin", "/genome")
