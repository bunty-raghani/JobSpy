from jobspy.model import JobType, Seniority, WorkMode

jobs_per_page = 50

search_params: dict[str, str | int] = {
    "rpp": jobs_per_page,
    "isPro": 0,
    "ToggleJobs": "true",
    "isFresher": "false",
}

job_type_codes = {
    JobType.FULL_TIME: "FullTime",
    JobType.PART_TIME: "PartTime",
    JobType.CONTRACT: "Contract",
    JobType.INTERNSHIP: "Intern",
}
job_type_labels = {code: job_type for job_type, code in job_type_codes.items()}

# Organization type ids for the `org` search param (probed 2026-12-12
# round 7). BDJobs' own filter lists the types in this order (Government,
# Semi Government, NGO, Private Firm/Company, International Agencies,
# Others — the same order SearchAPI's BDJobs docs use). Sampled employers
# confirm 1=government (Police, ministries, DC offices), 3=ngo (BRAC,
# SAJIDA, welfare societies) and 4=private (the dominant, baseline-
# identical company set); 2=semi_government is honoured but currently
# matches zero jobs catalogue-wide, and 5/6 (11 and 1 jobs) follow by
# elimination. `org` takes one id: comma lists are ignored (baseline
# count) and repeats keep the first (probed).
# gender values for the `gender` search param (probed round 14:
# M → 1,379 and F → 977 of 1,419 "software engineer" jobs; repeated
# params keep the first, comma-joined and absurd values are ignored).
gender_codes = {"male": "M", "female": "F"}

organization_type_codes = {
    "government": 1,
    "semi_government": 2,
    "ngo": 3,
    "private": 4,
    "international": 5,
    "other": 6,
}

# workplace ids by their returned WorkPlace labels (probed 2026-12-12,
# re-probed round 10): 1 keeps Home + hybrid ("Home,Office" and
# "Office,Home" spellings both occur), 2 keeps Office + hybrid. There is
# no hybrid-only id, so the id only narrows the search; _process_job
# then exact-filters on the returned WorkPlace label (hybrid included).
workplace_codes = {WorkMode.REMOTE: 1, WorkMode.ON_SITE: 2}

# jobLevel values (probed counts for "software engineer": Entry 855,
# Mid 454, Top 55 of 1381). BDJobs has no separate executive level, so
# SENIOR and EXECUTIVE both map to Top; NO_EXPERIENCE uses isFresher instead.
job_level_codes = {
    Seniority.ENTRY: "Entry",
    Seniority.MID: "Mid",
    Seniority.SENIOR: "Top",
    Seniority.EXECUTIVE: "Top",
}

description_sections = (
    ("Job Highlights", "JobKeyPoints"),
    ("Responsibilities", "JobDescription"),
    ("Education", "EducationRequirements"),
    ("Experience", "experience"),
    ("Additional Requirements", "AdditionJobRequirements"),
    ("Compensation & Other Benefits", "JobOtherBenifits"),
    ("Apply Instructions", "ApplyInstruction"),
    ("Apply by Email", "ApplyEmail"),
    ("Hard Copy", "HardCopy"),
    ("Walk-in Interview", "WalkInInterview"),
)

locations = {
    "dhaka division": 1003,
    "dhaka": 14,
    "faridpur": 16,
    "gazipur": 19,
    "gopalganj": 20,
    "kishoreganj": 29,
    "madaripur": 34,
    "manikganj": 36,
    "munshiganj": 39,
    "narayanganj": 43,
    "narsingdi": 44,
    "rajbari": 53,
    "shariatpur": 58,
    "tangail": 63,
    "chattogram division": 1002,
    "chittagong division": 1002,
    "bandarban": 3,
    "brahmanbaria": 1,
    "chandpur": 8,
    "chattogram": 10,
    "chittagong": 10,
    "cox's bazar": 13,
    "cumilla": 12,
    "comilla": 12,
    "feni": 17,
    "khagrachhari": 27,
    "lakshmipur": 33,
    "noakhali": 48,
    "rangamati": 55,
    "barishal division": 1001,
    "barisal division": 1001,
    "barguna": 7,
    "barishal": 4,
    "barisal": 4,
    "bhola": 5,
    "jhalakathi": 24,
    "patuakhali": 51,
    "pirojpur": 52,
    "khulna division": 1004,
    "bagerhat": 2,
    "chuadanga": 11,
    "jashore": 23,
    "jessore": 23,
    "jhenaidah": 25,
    "khulna": 28,
    "kushtia": 31,
    "magura": 35,
    "meherpur": 37,
    "narail": 42,
    "satkhira": 57,
    "mymensingh division": 1005,
    "jamalpur": 22,
    "mymensingh": 40,
    "netrokona": 46,
    "sherpur": 59,
    "rajshahi division": 1006,
    "bogura": 6,
    "bogra": 6,
    "chapainawabganj": 9,
    "joypurhat": 26,
    "naogaon": 41,
    "natore": 45,
    "pabna": 49,
    "rajshahi": 54,
    "sirajganj": 60,
    "rangpur division": 1007,
    "dinajpur": 15,
    "gaibandha": 18,
    "kurigram": 30,
    "lalmonirhat": 32,
    "nilphamari": 47,
    "panchagarh": 50,
    "rangpur": 56,
    "thakurgaon": 64,
    "sylhet division": 1008,
    "habiganj": 21,
    "moulvibazar": 38,
    "sunamganj": 61,
    "sylhet": 62,
}
