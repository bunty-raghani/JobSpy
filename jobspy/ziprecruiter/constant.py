from jobspy.model import CompensationInterval, JobType, Seniority, WorkMode

jobs_per_page = 20

job_type_codes = {
    JobType.FULL_TIME: "employment_type:full_time",
    JobType.PART_TIME: "employment_type:part_time",
    JobType.CONTRACT: "employment_type:contract",
    JobType.TEMPORARY: "employment_type:temporary",
    JobType.PER_DIEM: "employment_type:as_needed",
    JobType.OTHER: "employment_type:other",
}

# refine_by_location_type values probed 2026-12-12 (Austin TX baseline
# 539 jobs): only_remote 147, hybrid 136. The on-site value is no_remote
# (probed 2026-12-12 round 7: count 541 -> 515, cards 19 IN_PERSON + 1
# REMOTE_OPTIONAL and no pure-REMOTE cards, parsed with JobSpy's own
# parser) — ZipRecruiter's on-site list includes remote-optional jobs.
# in_person/onsite/on_site/remote/remote_optional all returned baseline
# counts (540-541, identical card mix), i.e. they are ignored.
location_type_codes = {
    WorkMode.REMOTE: "only_remote",
    WorkMode.HYBRID: "hybrid",
    WorkMode.ON_SITE: "no_remote",
}

# refine_by_experience_level values probed the same way (counts: senior
# 373, mid 197, junior 173, no_experience 37; senior_level/mid_level/
# entry_level returned baseline counts and are not values). ENTRY maps to
# junior because ZipRecruiter splits entry into no_experience vs junior.
experience_level_codes = {
    Seniority.NO_EXPERIENCE: "no_experience",
    Seniority.ENTRY: "junior",
    Seniority.MID: "mid",
    Seniority.SENIOR: "senior",
}

# Deep-pagination location partitions (round 15): for broad-location
# searches ("United States"), employment-type partitions exhaust at
# ~344 unique rows (measured US-wide software-engineer 600-request);
# per-metro fresh searches (each with its own ~10-page cap) raise the
# ceiling. Only appended when the requested location is nationwide.
deep_location_partitions = (
    "New York, NY",
    "San Francisco, CA",
    "Seattle, WA",
    "Austin, TX",
    "Chicago, IL",
    "Boston, MA",
    "Los Angeles, CA",
    "Denver, CO",
    "Atlanta, GA",
    "Dallas, TX",
)

broad_locations = {"", "united states", "usa", "us", "united states of america"}

pay_intervals = {
    "PAY_INTERVAL_HOUR": CompensationInterval.HOURLY,
    "PAY_INTERVAL_DAY": CompensationInterval.DAILY,
    "PAY_INTERVAL_WEEK": CompensationInterval.WEEKLY,
    "PAY_INTERVAL_MONTH": CompensationInterval.MONTHLY,
    "PAY_INTERVAL_YEAR": CompensationInterval.YEARLY,
}

employment_type_names = (
    "UNSPECIFIED",
    "FULL_TIME",
    "PART_TIME",
    "CONTRACTOR",
    "TEMPORARY",
    "PER_DIEM",
    "OTHER",
    "INTERNSHIP",
)
location_type_names = (
    "UNSPECIFIED",
    "IN_PERSON",
    "REMOTE",
    "HYBRID",
    "REMOTE_OPTIONAL",
)
pay_interval_names = ("UNSPECIFIED", "HOUR", "DAY", "WEEK", "MONTH", "YEAR")
pay_currency_names = ("UNSPECIFIED", "AUD", "CAD", "EUR", "GBP", "USD")
