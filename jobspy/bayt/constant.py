from jobspy.model import JobType, Seniority

jobs_per_page = 30
all_countries = "international"

# hours_old up to -> jb_last_modification_date_interval
date_intervals = ((24, 3), (24 * 7, 2), (24 * 30, 1))

job_type_codes = {
    JobType.FULL_TIME: 1,
    JobType.INTERNSHIP: 2,
    JobType.CONTRACT: 3,
    JobType.TEMPORARY: 4,
    JobType.PART_TIME: 5,
}

# Gender facet ids (probed round 14: 0 = Gender unspecified,
# 1 = Male only, 2 = Female only; lists union).
gender_ids = {"male": "1", "female": "2"}

# Company-type facet ids (probed round 15: 1 = "Employer (private
# sector)", 2 = "Recruitment agency"; values union — 1+2 returned the
# summed counts in both orders; absurd ids 404). Only the private
# employer maps to a unified organization type; recruitment agencies
# have no unified equivalent and stay unexposed.
company_type_codes = {"private": "1"}

job_type_labels = {
    "Full time": JobType.FULL_TIME,
    "Part time": JobType.PART_TIME,
    "Contractor": JobType.CONTRACT,
    "Temporary": JobType.TEMPORARY,
    "Internship": JobType.INTERNSHIP,
}

# Career-level facet ids harvested from Bayt's search page (2026-12-12):
# 0 Student/Internship, 6 Fresh graduate, 1 Entry level, 2 Mid career,
# 3 Management, 4 Director/Head, 5 Senior executive. SENIOR spans the two
# senior bands because Bayt splits senior roles that way.
seniority_ids = {
    Seniority.NO_EXPERIENCE: ("6",),
    Seniority.ENTRY: ("1",),
    Seniority.MID: ("2",),
    Seniority.SENIOR: ("3", "4"),
    Seniority.EXECUTIVE: ("5",),
}

# the country slug is the hyphenated name; Bayt redirects other names it knows
# (united-arab-emirates -> uae, turkey -> turkiye) but not these
country_aliases = {"us": "usa", "ksa": "saudi-arabia"}
