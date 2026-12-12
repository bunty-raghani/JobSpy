from jobspy.model import CompensationInterval, Country, JobType, Seniority

jobs_per_page = 100

# Tier-1 occupation SUID roots from Indeed's official SUID reference
# (docs.indeed.com/integration-basics/understanding-suids/reference,
# harvested round 19). The facets query's occupations facet returns
# empty for keyword searches (probed), so deep-pagination occupation
# partitions use this static list; Technology (EHPW9) first as the
# most common deep-pull slice, the rest in reference order.
occupation_partition_keys = [
    "EHPW9",  # Technology
    "HY4VD",  # Architecture & Engineering
    "MGTWW",  # Business Operations & Management
    "67D4Z",  # Cleaning & Grounds Maintenance
    "BCMJX",  # Community & Human Services
    "SZ69B",  # Construction & Extraction
    "AB5HX",  # Education & Instruction
    "5FNC8",  # Farming, Fishing & Forestry
    "6YCJB",  # Finance & Accounting
    "NPKCD",  # Food & Beverage
    "CFV7X",  # Healthcare
    "W727U",  # Legal
    "6XYW3",  # Manufacturing & Utilities
    "W83QK",  # Marketing, Advertising & Public Relations
    "SWYS8",  # Media, Arts & Design
    "DSCP2",  # Personal Service
    "HNQ6F",  # Protective & Security
    "YAQ96",  # Repair, Maintenance & Installation
    "NTGY4",  # Sales & Retail
    "585N6",  # Science & Research
    "TVT66",  # Supply Chain & Logistics
    "CKA43",  # Transportation
    "FYPW9",  # Travel, Attractions & Events
    # Technology tier-2 partitions (round 19: tech slices are the
    # common deep-pull case; each re-ranks within its sub-occupation).
    "HJSX6",  # Software Development & Architecture
    "6D2D2",  # Data & Database
    "CZVKW",  # Technology Infrastructure & Security
    "GQ6D9",  # Technology Management
    "N3YNG",  # Technical Support
    "Q9RJV",  # Web Design & User Experience
    "Z7FN3",  # Systems Engineers
]

job_search_query = """
    query GetJobData {{
        jobSearch(
            {what}
            {location}
            limit: {limit}
            {cursor}
            sort: RELEVANCE
            {filters}
        ) {{
            pageInfo {{
                nextCursor
            }}
            results {{
                job {{
                    key
                    title
                    sourceEmployerName
                    dateOnIndeed
                    description {{
                        html
                    }}
                    location {{
                        countryCode
                        admin1Code
                        city
                    }}
                    compensation {{
                        estimated {{
                            currencyCode
                            baseSalary {{
                                unitOfWork
                                range {{
                                    ... on Range {{ min max }}
                                    ... on AtLeast {{ min }}
                                    ... on AtMost {{ max }}
                                    ... on Exactly {{ value }}
                                }}
                            }}
                        }}
                        baseSalary {{
                            unitOfWork
                            range {{
                                ... on Range {{ min max }}
                                ... on AtLeast {{ min }}
                                ... on AtMost {{ max }}
                                ... on Exactly {{ value }}
                            }}
                        }}
                        currencyCode
                    }}
                    attributes {{
                        key
                    }}
                    employer {{
                        relativeCompanyPageUrl
                        name
                        ugcStats {{
                            ratings {{
                                overallRating {{
                                    value
                                    count
                                }}
                            }}
                        }}
                        dossier {{
                            employerDetails {{
                                addresses
                                industry
                                employeesLocalizedLabel
                                revenueLocalizedLabel
                                briefDescription
                            }}
                            images {{
                                squareLogoUrl
                            }}
                            links {{
                                corporateWebsite
                            }}
                        }}
                    }}
                    recruit {{
                        viewJobUrl
                    }}
                }}
            }}
        }}
    }}
"""

headers = {
    "content-type": "application/json",
    "indeed-api-key": "161092c2017b5bbab13edb12461a62d5a833871e7cad6d9d475304573de67ac8",
    "accept": "application/json",
    "accept-language": "en-US,en;q=0.9",
    "user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 Indeed App 193.1",
    "indeed-app-info": "appv=193.1; appid=com.indeed.jobsearch; osv=16.6.1; os=ios; dtype=phone",
}

default_distance = 50

job_type_codes = {
    JobType.FULL_TIME: ("CF3CP",),
    JobType.PART_TIME: ("75GKK",),
    JobType.CONTRACT: ("NJXCK", "T9BXE", "T65DZ"),
    JobType.INTERNSHIP: ("VDTG7",),
    JobType.TEMPORARY: ("4HKF7", "CJWTS"),
    JobType.PER_DIEM: ("TQKYQ",),
    JobType.VOLUNTEER: ("UXQZ8",),
}
job_types_by_code = {
    code: job_type for job_type, codes in job_type_codes.items() for code in codes
}
permanent_key = "5QWDV"
full_time_is_permanent_in = Country.JAPAN

remote_key = "DSQF7"
hybrid_key = "PAXZC"

# Seniority attribute codes (probed live 2026-12-12: filtering by UB7SC
# returned only senior-level jobs carrying the code, Y4JG9 only entry
# level, DN563 mid level, D7S5D no-experience; round 12: US market
# only — GB/AU/IN return zero with them under any locale header, the US
# market matches under any locale). Indeed has no distinct executive
# attribute, so EXECUTIVE maps to the senior code.
seniority_codes = {
    Seniority.NO_EXPERIENCE: "D7S5D",
    Seniority.ENTRY: "Y4JG9",
    Seniority.MID: "DN563",
    Seniority.SENIOR: "UB7SC",
    Seniority.EXECUTIVE: "UB7SC",
}

# Education attribute codes from Indeed's SSR facet model (probed
# 2026-12-12): each level's list is cumulative (bachelor includes the
# associate/high-school codes plus its own). Composite-OR of single-key
# filters verified live (first-page jobs all carried a bachelor code);
# one filter with all keys ANDs them and matches nothing.
education_codes = {
    "high_school": ("FCGTU", "QJZM9"),
    "associate": ("FCGTU", "UTPWG", "QJZM9"),
    "bachelor": ("HFDVW", "FCGTU", "UTPWG", "QJZM9"),
    "master": ("HFDVW", "FCGTU", "UTPWG", "QJZM9", "EXSNN"),
    "doctoral": ("6QC5F",),
}

pay_intervals = {
    "HOUR": CompensationInterval.HOURLY,
    "DAY": CompensationInterval.DAILY,
    "WEEK": CompensationInterval.WEEKLY,
    "MONTH": CompensationInterval.MONTHLY,
    "YEAR": CompensationInterval.YEARLY,
}

country_codes = {
    Country.ARGENTINA: "AR",
    Country.AUSTRALIA: "AU",
    Country.AUSTRIA: "AT",
    Country.BAHRAIN: "BH",
    Country.BELGIUM: "BE",
    Country.BRAZIL: "BR",
    Country.CANADA: "CA",
    Country.CHILE: "CL",
    Country.CHINA: "CN",
    Country.COLOMBIA: "CO",
    Country.COSTARICA: "CR",
    Country.CZECHREPUBLIC: "CZ",
    Country.DENMARK: "DK",
    Country.ECUADOR: "EC",
    Country.EGYPT: "EG",
    Country.FINLAND: "FI",
    Country.FRANCE: "FR",
    Country.GERMANY: "DE",
    Country.GREECE: "GR",
    Country.HONGKONG: "HK",
    Country.HUNGARY: "HU",
    Country.INDIA: "IN",
    Country.INDONESIA: "ID",
    Country.IRELAND: "IE",
    Country.ISRAEL: "IL",
    Country.ITALY: "IT",
    Country.JAPAN: "JP",
    Country.KUWAIT: "KW",
    Country.LUXEMBOURG: "LU",
    Country.MALAYSIA: "MY",
    Country.MEXICO: "MX",
    Country.MOROCCO: "MA",
    Country.NETHERLANDS: "NL",
    Country.NEWZEALAND: "NZ",
    Country.NIGERIA: "NG",
    Country.NORWAY: "NO",
    Country.OMAN: "OM",
    Country.PAKISTAN: "PK",
    Country.PANAMA: "PA",
    Country.PERU: "PE",
    Country.PHILIPPINES: "PH",
    Country.POLAND: "PL",
    Country.PORTUGAL: "PT",
    Country.QATAR: "QA",
    Country.ROMANIA: "RO",
    Country.SAUDIARABIA: "SA",
    Country.SINGAPORE: "SG",
    Country.SOUTHAFRICA: "ZA",
    Country.SOUTHKOREA: "KR",
    Country.SPAIN: "ES",
    Country.SWEDEN: "SE",
    Country.SWITZERLAND: "CH",
    Country.TAIWAN: "TW",
    Country.THAILAND: "TH",
    Country.TURKEY: "TR",
    Country.UKRAINE: "UA",
    Country.UNITEDARABEMIRATES: "AE",
    Country.UK: "GB",
    Country.USA: "US",
    Country.URUGUAY: "UY",
    Country.VENEZUELA: "VE",
    Country.VIETNAM: "VN",
}
subdomains = {Country.MALAYSIA: "malaysia", Country.UK: "uk", Country.USA: "www"}
countries = {code: country for country, code in country_codes.items()} | {
    "BD": "Bangladesh",
    "BG": "Bulgaria",
    "CY": "Cyprus",
    "EE": "Estonia",
    "HR": "Croatia",
    "LT": "Lithuania",
    "LV": "Latvia",
    "MT": "Malta",
    "SK": "Slovakia",
    "SL": "Slovenia",
}

languages = {
    "AR": "es",
    "AT": "de",
    "BE": "nl",
    "BR": "pt",
    "CH": "de",
    "CL": "es",
    "CN": "zh",
    "CO": "es",
    "CR": "es",
    "CZ": "cs",
    "DE": "de",
    "DK": "da",
    "EC": "es",
    "ES": "es",
    "FI": "fi",
    "FR": "fr",
    "GR": "el",
    "HU": "hu",
    "ID": "id",
    "IL": "he",
    "IT": "it",
    "JP": "ja",
    "KR": "ko",
    "LU": "fr",
    "MA": "fr",
    "MX": "es",
    "NL": "nl",
    "NO": "nb",
    "PA": "es",
    "PE": "es",
    "PL": "pl",
    "PT": "pt",
    "RO": "ro",
    "SE": "sv",
    "TH": "th",
    "TR": "tr",
    "TW": "zh",
    "UA": "uk",
    "UY": "es",
    "VE": "es",
    "VN": "vi",
}
