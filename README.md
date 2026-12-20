<h1 align="center">
  <a href="https://github.com/speedyapply/JobSpy"><img src="https://github.com/user-attachments/assets/dcb90340-9469-4808-bc51-868e59a000e0" alt="JobSpy" width="320"></a>
</h1>

<p align="center">
  <a href="https://pypi.org/project/python-jobspy/"><img src="https://img.shields.io/pypi/v/python-jobspy" alt="PyPI version"></a>
  <a href="https://pypi.org/project/python-jobspy/"><img src="https://img.shields.io/pypi/pyversions/python-jobspy" alt="Python versions"></a>
  <a href="https://pepy.tech/projects/python-jobspy"><img src="https://static.pepy.tech/badge/python-jobspy/month" alt="Downloads per month"></a>
  <a href="https://github.com/speedyapply/JobSpy/actions/workflows/ci.yml"><img src="https://github.com/speedyapply/JobSpy/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <a href="https://github.com/speedyapply/JobSpy/blob/main/LICENSE"><img src="https://img.shields.io/pypi/l/python-jobspy" alt="License: MIT"></a>
  <a href="https://discord.gg/v7WdHnrNcN"><img src="https://img.shields.io/discord/1227411661221269565?label=discord&logo=discord&logoColor=white" alt="Discord"></a>
</p>

**JobSpy** is a job scraping library that aggregates jobs from popular job boards with one tool:

- Scrapes job postings from **LinkedIn**, **Indeed**, **ZipRecruiter**, **Glassdoor**, **SEEK** (with **JobStreet** & **Jobsdb**), **Naukri**, **HelloWork**, **Bayt** & **BDJobs** concurrently (plus opt-in **Wellfound**, **Hirist**, **CutShort**, **Google Careers** and **Instahyre** via `site_name`; **Google Jobs** is opt-in but currently live-blocked because Google serves a JS-only shell to non-browser clients)
- Aggregates the job postings in a dataframe
- Proxy support to bypass blocking

<p align="center">
  <a href="https://github.com/speedyapply/JobSpy"><img src="https://github.com/cullenwatson/JobSpy/assets/78247585/ec7ef355-05f6-4fd3-8161-a817e31c5c57" alt="JobSpy demo"></a>
</p>

## Installation

```
pip install -U python-jobspy
```

_Python version >= [3.11.5](https://www.python.org/downloads/release/python-3115/) required_

## Usage

```python
from jobspy import scrape_jobs

jobs = scrape_jobs(
    site_name=["linkedin", "indeed", "zip_recruiter", "glassdoor"],  # also "seek", "naukri", "hellowork", "bayt", "bdjobs"
    search_term="software engineer",
    location="San Francisco, CA",
    results_wanted=20,
    hours_old=72,
    country_indeed="USA",
    # fetch_description=True,  # read each job's page on boards whose search results have no description (slower)
    # proxies=["user:pass@host:port", "localhost"],
)
print(f"Found {len(jobs)} jobs")
print(jobs.head())
jobs.to_csv("jobs.csv", index=False)
```

## Output

```
SITE           TITLE                             COMPANY           LOCATION                JOB_TYPE  INTERVAL  MIN_AMOUNT  MAX_AMOUNT  JOB_URL                                            DESCRIPTION
indeed         Software Engineer                 AMERICAN SYSTEMS  Arlington, VA, USA      None      yearly    150000      200000      https://www.indeed.com/viewjob?jk=5e409e577046...  THIS POSITION COMES WITH A 10K SIGNING BONUS!...
indeed         Senior Software Engineer          TherapyNotes.com  Philadelphia, PA, USA   fulltime  yearly    110000      135000      https://www.indeed.com/viewjob?jk=da39574a40cb...  About Us TherapyNotes is the national leader i...
linkedin       Software Engineer - Early Career  Lockheed Martin   Sunnyvale, CA, USA      fulltime  yearly    None        None        https://www.linkedin.com/jobs/view/3693012711      Description:By bringing together people that u...
linkedin       Full-Stack Software Engineer      Rain              New York, NY, USA       fulltime  yearly    None        None        https://www.linkedin.com/jobs/view/3696158877      Rain’s mission is to create the fastest and ea...
zip_recruiter  Software Engineer - New Grad      ZipRecruiter      Santa Monica, CA, USA   fulltime  yearly    130000      150000      https://www.ziprecruiter.com/jobs/ziprecruiter...  We offer a hybrid work environment. Most US-ba...
zip_recruiter  Software Developer                TEKsystems        Phoenix, AZ, USA        fulltime  hourly    65          75          https://www.ziprecruiter.com/jobs/teksystems-0...  Top Skills' Details• 6 years of Java developme...

```

## Command line

The package installs a `jobspy` command whose options mirror the `scrape_jobs()` parameters below; `jobspy -h` lists them, the output fields and exit codes.

```
uv tool install python-jobspy

jobspy "software engineer" --site indeed,linkedin --location Chicago -n 20
jobspy nurse --site indeed,linkedin --hours-old 24 -o jobs.jsonl
jobspy "data analyst" --remote --fields title,company,job_url
```

## MCP server

[`mcp-jobspy`](https://pypi.org/project/mcp-jobspy/) is an MCP server that runs with `uvx mcp-jobspy@latest`. See [mcp/README.md](https://github.com/speedyapply/JobSpy/blob/main/mcp/README.md) for setup, tools and proxies.

**Standard config** works for most clients:

```json
{
  "mcpServers": {
    "jobspy": {
      "command": "uvx",
      "args": ["mcp-jobspy@latest"]
    }
  }
}
```

## Parameters for `scrape_jobs()`

```plaintext
Optional
├── site_name (list|str): 
|    linkedin, indeed, zip_recruiter, glassdoor, seek, naukri, hellowork, bayt, bdjobs, google
|    (default is all)
│
├── search_term (str)
|
├── google_search_term (str)
|     search term for google jobs. This is the only param for filtering google jobs.
│
├── location (str)
│
├── distance (int): 
|    in miles, default 50
│
├── job_type (str): 
|    fulltime, parttime, contract, temporary, internship, perdiem, other, volunteer
│
├── proxies (list|str): 
|    in format ['user:pass@host:port', 'localhost'], or a single proxy as a string
|    each job board scraper will round robin through the proxies
|    socks proxies on LinkedIn, Indeed and BDJobs need pip install "requests[socks]"
|
├── is_remote (bool)
│
├── results_wanted (int): 
|    number of job results to retrieve for each site specified in 'site_name'
│
├── easy_apply (bool): 
|    filters for jobs that are hosted on the job board site
|
├── user_agent (str): 
|    override the default user agent which may be outdated
│
├── description_format (str): 
|    markdown, html, plain (Format type of the job descriptions. Default is markdown.)
│
├── offset (int): 
|    skips that many results (e.g. 25 skips the first 25 and starts from the 26th)
│
├── hours_old (int): 
|    filters jobs by the number of hours since the job was posted 
|    (Glassdoor filters by whole days, so it rounds up to the next day.)
│
├── verbose (int) {0, 1, 2}: 
|    Controls the verbosity of the runtime printouts 
|    (0 prints only errors, 1 is errors+warnings, 2 is all logs. Default is 1.)
│
├── fetch_description (bool): 
|    for boards whose search results don't include the job description: fetches each job's
|    page for the description and other details (e.g. job type). Without it these are empty
|    for those boards. Adds one request per job, so use proxies for larger searches
│
├── linkedin_fetch_description (bool): 
|    deprecated, use fetch_description (still works; removed in 2.0)
│
├── linkedin_company_ids (list[int]): 
|    searches for linkedin jobs with specific company ids
|
├── country_indeed (str): 
|    picks the country site on Indeed, Glassdoor & SEEK (default is usa; see below for the names)
|
├── enforce_annual_salary (bool): 
|    converts wages to annual salary
|
├── ca_cert (str)
|    path to CA Certificate file for proxies
|
├── work_mode (list|str): 
|    on_site, remote, hybrid (supersedes is_remote when set)
|
├── seniority (list|str): 
|    no_experience, entry, mid, senior, executive
|
├── experience_min / experience_max (int): 
|    years of experience
|
├── salary_min / salary_max (float): 
|    annual amounts in each listing's currency;
|    salary_include_undisclosed (bool) keeps jobs with undisclosed pay
|
├── required_skills (list|str): 
|    post-filter: every skill must appear in the job's skills/description
|
├── exclude_title_keywords (list|str): 
|    post-filter: drop titles containing these words
|
├── classification_ids / industry_ids / department_ids (list|str): 
|    board taxonomy ids (see docs/advanced-filters/; discover ids with the
|    MCP list_filter_options tool on Naukri, HelloWork, Bayt, SEEK and Glassdoor)
|
├── company_names (list|str): 
|    company names (Bayt facet)
|
├── company_ids (list|str): 
|    board company ids (Glassdoor employerId)
|
├── min_company_rating (float): 
|    minimum company rating, 0-5
|
├── deadline_within_days (int): 
|    application deadline within N days (BDJobs)
|
├── company_sizes (list|int): 
|    employer-size bands 1-5 (Glassdoor: 1=1-200 ... 5=5001+)
|
├── education (list|str): 
|    high_school, associate, bachelor, master, doctoral (Indeed)
```

Advanced filters are applied natively where a board's search accepts them
(probed per board) and post-filtered from returned data where it doesn't;
boards name unsupported filters in the result's `warnings`. Per-board
evidence, mappings and limitations: [docs/advanced-filters/](docs/advanced-filters/README.md).

## Supported Countries for Job Searching

### LinkedIn

LinkedIn searches worldwide. `location` takes any place.

### Indeed

Indeed searches one country. `location` takes a place in that country, e.g. city & state.
`country_indeed` (default `usa`) picks the country:

|             |                      |            |                |
|-------------|----------------------|------------|----------------|
| Argentina   | Australia            | Austria    | Bahrain        |
| Belgium     | Brazil               | Canada     | Chile          |
| China       | Colombia             | Costa Rica | Czech Republic |
| Denmark     | Ecuador              | Egypt      | Finland        |
| France      | Germany              | Greece     | Hong Kong      |
| Hungary     | India                | Indonesia  | Ireland        |
| Israel      | Italy                | Japan      | Kuwait         |
| Luxembourg  | Malaysia             | Mexico     | Morocco        |
| Netherlands | New Zealand          | Nigeria    | Norway         |
| Oman        | Pakistan             | Panama     | Peru           |
| Philippines | Poland               | Portugal   | Qatar          |
| Romania     | Saudi Arabia         | Singapore  | South Africa   |
| South Korea | Spain                | Sweden     | Switzerland    |
| Taiwan      | Thailand             | Turkey     | UK             |
| Ukraine     | United Arab Emirates | Uruguay    | USA            |
| Venezuela   | Vietnam              |            |                |

### ZipRecruiter

ZipRecruiter searches the US & Canada. `location` takes a place in either.

### Glassdoor

Glassdoor searches worldwide. `location` takes any place, in any country, e.g. `"Berlin"` or `"Vietnam"`.
`country_indeed` (default `usa`) picks the Glassdoor site; with no `location` it searches that site's country:

|           |             |             |           |
|-----------|-------------|-------------|-----------|
| Argentina | Australia   | Austria     | Belgium   |
| Brazil    | Canada      | France      | Germany   |
| Hong Kong | India       | Ireland     | Italy     |
| Mexico    | Netherlands | New Zealand | Singapore |
| Spain     | Switzerland | UK          | USA       |

### SEEK / JobStreet / Jobsdb

SEEK searches one country. `location` takes a suburb, city or region in that country, e.g. `"Melbourne"` or `"Jakarta"`.
`country_indeed` picks the country; set it, as the default `usa` isn't one of them:

|             |             |           |          |
|-------------|-------------|-----------|----------|
| Australia   | Hong Kong   | Indonesia | Malaysia |
| New Zealand | Philippines | Singapore | Thailand |

### Naukri

Naukri searches India. `location` takes a city, e.g. `"Pune"`.

### HelloWork

HelloWork searches France. `location` takes a French city, postcode or region, e.g. `"Lyon"`. Most jobs are posted in French, so French search terms find more.

### Bayt

Bayt searches worldwide, with most of its jobs in the Middle East & India. `location` takes a country, or a city with its country, e.g. `"Saudi Arabia"` or `"Dubai, UAE"`.

### BDJobs

BDJobs searches Bangladesh. `location` takes a division or district, e.g. `"Dhaka"` or `"Chattogram Division"`.


## Notes
* Indeed is the best scraper currently with no rate limiting.  
* Indeed's `date_posted` is the day a job was added to Indeed, the same date `hours_old` filters on.  
* Most job board endpoints are capped at around 1000 jobs on a given search.  
* LinkedIn rate limits bursts of requests with a 429, which clears within about a minute. JobSpy retries throttled LinkedIn requests with escalating backoff and pauses later scrapes during the cooldown; use proxies for larger searches.
* Glassdoor rate limits above about 2 requests a second.

## Frequently Asked Questions

**Q: How do I tell a blocked board from one with no jobs?**  
**A:** Failures and ignored options are logged as they happen, and the result's `attrs` carry the same messages so your code can read them:

```py
jobs.attrs["errors"]    # {"linkedin": "response status code 429 (rate limited): retry after ~45s (use proxies for larger searches)"}
jobs.attrs["warnings"]  # {"bdjobs": ["job_type internship isn't supported, ignoring it"]}
```

---

**Q: Why is Indeed giving unrelated roles?**  
**A:** Indeed searches the description too.

- use - to remove words
- "" for exact match

Example of a good Indeed query

```py
search_term='"engineering intern" software summer (java OR python OR c++) 2025 -tax -marketing'
```

This searches the description/title and must include software, summer, 2025, one of the languages, engineering intern exactly, no tax, no marketing.

---

**Q: No results when using "google"?**  
**A:** Google Jobs is currently unavailable: google.com serves a JavaScript-only shell to non-browser clients (since Jan 2025), so this library cannot return rows within its no-browser/no-paid-API constraints. Use the other boards or the separate `google_careers` board (Google's own jobs).

**Q: Instahyre returns no jobs with `location="India"`?**  
**A:** Fixed 2026-12-21. Instahyre's `jobLocations` filter matches its own city labels exactly (`Bangalore` works; `India`, `Bengaluru` and `Bangalore, India` returned 0). Country-level `India` is now omitted for an all-India search, common aliases/comma forms are mapped, and a location that still returns 0 gets a warning listing valid city labels.

---

**Q: Received a response code 429?**  
**A:** The board blocked you for sending too many requests. All of the job board sites are aggressive with blocking. We recommend:

- Wait some time between scrapes (site-dependent).
- Try using the proxies param to change your IP address.
- LinkedIn and Naukri retry throttled requests with backoff and short-circuit later scrapes while their cooldown runs — check `attrs["errors"]` for the retry-after wait instead of hammering the board.

---

## JobPost Schema

```plaintext
JobPost
├── id
├── site
├── job_url
├── job_url_direct
├── title
├── company
├── location
├── date_posted
├── job_type: fulltime, parttime, internship, contract, temporary, ...
├── salary_source: direct_data, description (parsed from posting), estimated (Glassdoor's own estimate)
├── interval: yearly, monthly, weekly, daily, hourly
├── min_amount
├── max_amount
├── currency
├── is_remote
├── job_level
├── job_function
├── listing_type
├── emails
├── description
├── company_industry
├── company_url
├── company_logo
├── company_url_direct
├── company_addresses
├── company_num_employees
├── company_revenue
├── company_description
├── skills
├── experience_range
├── company_rating
├── company_reviews_count
├── vacancy_count
└── work_from_home_type
```

A column is empty when the job board doesn't provide it.
