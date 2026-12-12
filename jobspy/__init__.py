from __future__ import annotations

import math
import re
import warnings
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import get_args

import pandas as pd
from pydantic import ValidationError

from jobspy.bayt import Bayt
from jobspy.bdjobs import BDJobs
from jobspy.cutshort import CutShort
from jobspy.glassdoor import Glassdoor
from jobspy.google import Google
from jobspy.googlecareers import GoogleCareers
from jobspy.hellowork import HelloWork
from jobspy.hirist import Hirist
from jobspy.indeed import Indeed
from jobspy.instahyre import Instahyre
from jobspy.linkedin import LinkedIn
from jobspy.model import (
    Country,
    DescriptionFormat,
    JobPost,
    JobType,
    Scraper,
    ScraperInput,
    Seniority,
    Site,
    WorkMode,
    annual_factor,
)
from jobspy.naukri import Naukri
from jobspy.seek import Seek
from jobspy.util import (
    configure_logging,
)
from jobspy.wellfound import Wellfound
from jobspy.ziprecruiter import ZipRecruiter

__all__ = ["scrape_jobs"]

SCRAPER_MAPPING: dict[Site, type[Scraper]] = {
    Site.LINKEDIN: LinkedIn,
    Site.INDEED: Indeed,
    Site.ZIP_RECRUITER: ZipRecruiter,
    Site.GLASSDOOR: Glassdoor,
    Site.GOOGLE: Google,
    Site.BAYT: Bayt,
    Site.NAUKRI: Naukri,
    Site.BDJOBS: BDJobs,
    Site.HELLOWORK: HelloWork,
    Site.SEEK: Seek,
    Site.HIRIST: Hirist,
    Site.WELLFOUND: Wellfound,
    Site.CUTSHORT: CutShort,
    Site.GOOGLE_CAREERS: GoogleCareers,
    Site.INSTAHYRE: Instahyre,
}

# Boards that apply a salary bound in their own search (probed 2026-12-12,
# evidence in docs/advanced-filters/sites/): ZipRecruiter and SEEK take both
# bounds, Naukri takes both in whole lakhs, HelloWork only a minimum (msa).
# Everywhere else the bound is post-filtered below from the pay the board
# returned, annualised with the same factors as enforce_annual_salary.
_SALARY_BOTH_NATIVE = {
    "zip_recruiter",
    "seek",
    "naukri",
    "glassdoor",
    "bdjobs",
    "indeed",
}
_SALARY_MIN_NATIVE = _SALARY_BOTH_NATIVE | {"hellowork"}

# job_level texts (LinkedIn's "Seniority level" criteria, lowercased) that
# count as each requested seniority. Substring matching on purpose: boards
# write "Mid-Senior level", "Senior Manager", etc.
_SENIORITY_TOKENS = {
    Seniority.NO_EXPERIENCE: ("internship", "entry"),
    Seniority.ENTRY: ("entry", "associate", "internship"),
    Seniority.MID: ("mid", "associate"),
    Seniority.SENIOR: ("senior",),
    Seniority.EXECUTIVE: ("director", "executive", "vp", "chief", "partner"),
}

# Boards whose search takes a single work-mode value only; multiple
# requested modes fall back to post-filtering here. (Naukri accepts
# repeated wfhType params, so it is not single-mode any more.)
_SINGLE_MODE_BOARDS = {"seek", "zip_recruiter", "bdjobs"}

# Employer-size bands for the company_sizes post-filter (Glassdoor's band
# boundaries; Indeed's returned labels use compatible ranges like
# "501 to 1,000 employees" / "10,000+ employees", parsed below).
_COMPANY_SIZE_BANDS = {
    1: (1.0, 200.0),
    2: (201.0, 500.0),
    3: (501.0, 1000.0),
    4: (1001.0, 5000.0),
    5: (5001.0, math.inf),
}


def _employee_range(label: str | None) -> tuple[float, float] | None:
    """Parse a board's employee-count label ("501 to 1,000 employees",
    "10000+ Employees") into a (low, high) range; None when unparsable."""
    if not label:
        return None
    numbers = [float(number) for number in re.findall(r"\d+", label.replace(",", ""))]
    if not numbers:
        return None
    if "+" in label:
        return (numbers[0], math.inf)
    if len(numbers) == 1:
        return (numbers[0], numbers[0])
    return (numbers[0], numbers[1])


def _experience_years(text: str | None) -> tuple[float, float] | None:
    """Parse an experience_range like "3-6 years" or "5+ years" to (low, high)."""
    if not text:
        return None
    numbers = [float(number) for number in re.findall(r"\d+(?:\.\d+)?", text)]
    if not numbers:
        lowered = text.lower()
        return (0.0, 0.0) if "fresher" in lowered or "entry" in lowered else None
    if "+" in text:
        return (numbers[0], math.inf)
    if len(numbers) == 1:
        return (numbers[0], numbers[0])
    return (numbers[0], numbers[1])


def _work_mode_matches(job: JobPost, modes: set[WorkMode]) -> bool | None:
    """True/False when the job's work mode is known, None when it is not.

    Unknown stays None (kept by the caller): boards that only expose a
    remote/not-remote heuristic cannot tell hybrid from on-site, and
    guessing would silently drop good jobs.
    """
    text = (job.work_from_home_type or "").lower()
    if "hybrid" in text:
        actual = WorkMode.HYBRID
    elif "remote" in text or "work from home" in text or "wfh" in text:
        actual = WorkMode.REMOTE
    elif "office" in text or "on-site" in text or "onsite" in text:
        actual = WorkMode.ON_SITE
    elif job.is_remote:
        actual = WorkMode.REMOTE
    else:
        return None
    return actual in modes


def _apply_post_filters(
    rows: list[JobPost], scraper_input: ScraperInput
) -> tuple[list[JobPost], list[str]]:
    """Filter fetched rows on dimensions their board did not apply itself.

    Returns the kept rows plus human-readable notes (surfaced to callers as
    warnings) for each dimension that actually dropped or kept-unknown jobs,
    so a post-filter never masquerades as a board-side filter.
    """
    modes = scraper_input.effective_work_modes()
    mode_set = set(modes)
    salary_min, salary_max = scraper_input.salary_min, scraper_input.salary_max
    experience_min = scraper_input.experience_min or 0
    experience_max = (
        scraper_input.experience_max
        if scraper_input.experience_max is not None
        else math.inf
    )
    dropped = {
        "salary": 0,
        "experience": 0,
        "seniority": 0,
        "skills": 0,
        "title": 0,
        "work_mode": 0,
        "company_rating": 0,
        "company_sizes": 0,
    }
    unknown = {
        "salary": 0,
        "experience": 0,
        "seniority": 0,
        "company_rating": 0,
        "company_sizes": 0,
    }
    kept: list[JobPost] = []
    for job in rows:
        site = job.site or ""
        # Salary: native boards already applied their bounds (HelloWork only
        # the minimum, so its maximum is still checked here).
        if salary_min is not None or salary_max is not None:
            check_min = salary_min is not None and site not in _SALARY_MIN_NATIVE
            check_max = salary_max is not None and site not in _SALARY_BOTH_NATIVE
            if check_min or check_max:
                factor = annual_factor[job.interval.value] if job.interval else 1
                low = job.min_amount * factor if job.min_amount is not None else None
                high = job.max_amount * factor if job.max_amount is not None else None
                if low is None and high is None:
                    unknown["salary"] += 1
                    if not scraper_input.salary_include_undisclosed:
                        dropped["salary"] += 1
                        continue
                elif (
                    check_min
                    and high is not None
                    and salary_min is not None
                    and high < salary_min
                ) or (
                    check_max
                    and low is not None
                    and salary_max is not None
                    and low > salary_max
                ):
                    dropped["salary"] += 1
                    continue
        if (
            scraper_input.experience_min is not None
            or scraper_input.experience_max is not None
        ):
            years = _experience_years(job.experience_range)
            if years is None:
                unknown["experience"] += 1
            elif years[1] < experience_min or years[0] > experience_max:
                dropped["experience"] += 1
                continue
        # Seniority is only known from LinkedIn job-page criteria today;
        # every other board either applies it natively or warns unsupported.
        if scraper_input.seniority and site == Site.LINKEDIN.value:
            if not job.job_level:
                unknown["seniority"] += 1
            elif not any(
                token in job.job_level
                for level in scraper_input.seniority
                for token in _SENIORITY_TOKENS[level]
            ):
                dropped["seniority"] += 1
                continue
        # Employer size: Glassdoor applies it natively; elsewhere the size
        # label the board returned is parsed and band-overlapped, and jobs
        # without a parsable label are kept (unknown). Indeed needs this
        # because its native employee.size filter matches nothing (probed).
        if scraper_input.company_sizes and site != "glassdoor":
            employee_range = _employee_range(job.company_num_employees)
            if employee_range is None:
                unknown["company_sizes"] += 1
            elif not any(
                employee_range[1] >= _COMPANY_SIZE_BANDS[size][0]
                and employee_range[0] <= _COMPANY_SIZE_BANDS[size][1]
                for size in scraper_input.company_sizes
            ):
                dropped["company_sizes"] += 1
                continue
        # Glassdoor applies minRating natively; elsewhere the rating the
        # board returned is compared, and unrated jobs are kept (unknown).
        if scraper_input.min_company_rating is not None and site != "glassdoor":
            if job.company_rating is None:
                unknown["company_rating"] += 1
            elif job.company_rating < scraper_input.min_company_rating:
                dropped["company_rating"] += 1
                continue
        if scraper_input.required_skills:
            haystack = " ".join([*(job.skills or []), job.description or ""]).lower()
            if any(
                skill.lower() not in haystack for skill in scraper_input.required_skills
            ):
                dropped["skills"] += 1
                continue
        if scraper_input.exclude_title_keywords:
            if any(
                word.lower() in job.title.lower()
                for word in scraper_input.exclude_title_keywords
            ):
                dropped["title"] += 1
                continue
        if modes and (
            site == Site.LINKEDIN.value
            or (site in _SINGLE_MODE_BOARDS and len(modes) > 1)
        ):
            match = _work_mode_matches(job, mode_set)
            if (
                match is None
                and site == Site.LINKEDIN.value
                and modes == [WorkMode.REMOTE]
                and job.is_remote is False
            ):
                # LinkedIn's is_remote is a title/location heuristic, but for
                # a remote-only request it is the only signal without a
                # fetched workplace type, so False counts as a mismatch.
                match = False
            if match is False:
                dropped["work_mode"] += 1
                continue
        kept.append(job)
    notes = [
        f"post-filter dropped {count} jobs on {name}"
        for name, count in dropped.items()
        if count
    ]
    if unknown["salary"] and not scraper_input.salary_include_undisclosed:
        notes.append(
            f"post-filter excluded {unknown['salary']} jobs with undisclosed salary"
        )
    if unknown["experience"]:
        notes.append(
            f"{unknown['experience']} jobs had no experience data and were "
            "kept despite the experience filter"
        )
    if unknown["company_sizes"]:
        notes.append(
            f"{unknown['company_sizes']} jobs had no parsable company size "
            "and were kept despite the company-size filter"
        )
    if unknown["company_rating"]:
        notes.append(
            f"{unknown['company_rating']} jobs had no company rating and "
            "were kept despite the rating filter"
        )
    if unknown["seniority"]:
        notes.append(
            f"{unknown['seniority']} LinkedIn jobs had no seniority level "
            "and were kept despite the seniority filter"
        )
    return kept, notes


column_types = {
    name: {
        str: "str",
        float: "float64",
        int: "int64",
        bool: "bool",
        date: "object",
    }.get((get_args(field.annotation) or (field.annotation,))[0], "str")
    for name, field in JobPost.model_fields.items()
}


def scrape_jobs(
    site_name: str | Site | Iterable[str | Site] | None = None,
    search_term: str | None = None,
    google_search_term: str | None = None,
    location: str | None = None,
    distance: int | None = 50,
    is_remote: bool | None = False,
    job_type: str | JobType | None = None,
    easy_apply: bool | None = None,
    results_wanted: int | None = 15,
    country_indeed: str | Country | None = "usa",
    proxies: str | Iterable[str] | None = None,
    ca_cert: str | Path | None = None,
    description_format: str | DescriptionFormat | None = "markdown",
    linkedin_fetch_description: bool | None = False,
    linkedin_company_ids: Iterable[int] | None = None,
    offset: int | None = 0,
    hours_old: int | None = None,
    enforce_annual_salary: bool | None = False,
    verbose: int | None = 1,
    user_agent: str | None = None,
    fetch_description: bool | None = False,
    # Advanced filters: see docs/advanced-filters/ for which board honours
    # which parameter natively and which are post-filtered from returned data.
    work_mode: Iterable[WorkMode] | WorkMode | str | None = None,
    seniority: Iterable[Seniority] | Seniority | str | None = None,
    experience_min: int | None = None,
    experience_max: int | None = None,
    salary_min: float | None = None,
    salary_max: float | None = None,
    salary_include_undisclosed: bool | None = False,
    required_skills: Iterable[str] | str | None = None,
    exclude_title_keywords: Iterable[str] | str | None = None,
    classification_ids: Iterable[str] | str | None = None,
    industry_ids: Iterable[str] | str | None = None,
    department_ids: Iterable[str] | str | None = None,
    company_names: Iterable[str] | str | None = None,
    company_ids: Iterable[str] | str | None = None,
    min_company_rating: float | None = None,
    deadline_within_days: int | None = None,
    company_sizes: Iterable[int] | int | None = None,
    education: Iterable[str] | str | None = None,
    organization_types: Iterable[str] | str | None = None,
    sort_by: str | None = None,
    gender: Iterable[str] | str | None = None,
    dedupe: bool = False,
    under_10_applicants: bool = False,
) -> pd.DataFrame:
    """
    Scrapes job data from job boards concurrently
    :param linkedin_fetch_description: Deprecated since 1.2.0: use fetch_description;
        will be removed in 2.0.
    :param work_mode: on_site/remote/hybrid (supersedes is_remote when set).
    :param seniority: no_experience/entry/mid/senior/executive.
    :param organization_types: government/semi_government/ngo/private/
        international/other (BDJobs).
    :param sort_by: relevance/date_desc/date_asc (Glassdoor date_desc).
    :param salary_min/salary_max: annual amounts in each listing's currency.
    :return: Pandas DataFrame containing job data
    :raises ValueError: an argument is invalid
    """
    arguments = dict(locals())
    try:
        scraper_input = ScraperInput.model_validate(
            {
                name: value
                for name, value in arguments.items()
                if not (value is None or isinstance(value, str) and not value)
            }
        )
    except ValidationError as e:
        messages = []
        for error in e.errors():
            name, value = error["loc"][0], error["input"]
            shown = type(value).__name__ if name == "proxies" else repr(value)
            messages.append(f"Invalid {name}: {shown}. {error['msg']}")
        raise ValueError("; ".join(messages)) from None
    if scraper_input.linkedin_fetch_description:
        warnings.warn(
            "linkedin_fetch_description is deprecated; use fetch_description",
            DeprecationWarning,
            stacklevel=2,
        )
    configure_logging(None if verbose is None else scraper_input.verbose)

    def scrape_site(site: Site) -> tuple[str, Scraper, list[JobPost]]:
        scraper = SCRAPER_MAPPING[site]()
        scraped_data = scraper.scrape(scraper_input)
        scraper.log.info("finished scraping")
        return site.value, scraper, scraped_data

    with ThreadPoolExecutor() as executor:
        results = list(
            executor.map(scrape_site, dict.fromkeys(scraper_input.site_name))
        )

    rows = [
        (job.annualised() if scraper_input.enforce_annual_salary else job).model_copy(
            update={"site": site}
        )
        for site, _, jobs in results
        for job in jobs
    ]
    rows, post_filter_notes = _apply_post_filters(rows, scraper_input)
    if scraper_input.dedupe and rows:
        # Cross-board duplicates: the same posting syndicated on several
        # boards (e.g. Glassdoor imports Indeed's feed). Conservative
        # key incl. posted date so distinct openings sharing
        # title/company/location are rarely merged.
        seen_keys: set[tuple[str, str, str, str]] = set()
        unique: list[JobPost] = []
        dropped = 0
        for job in rows:

            def norm(value: str | None) -> str:
                return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()

            key = (
                norm(job.title),
                norm(job.company),
                norm(job.location.display_location() if job.location else None),
                str(job.date_posted),
            )
            if key in seen_keys:
                dropped += 1
                continue
            seen_keys.add(key)
            unique.append(job)
        rows = unique
        if dropped:
            post_filter_notes.append(
                f"dedupe dropped {dropped} cross-board duplicate jobs"
            )

    jobs_df: pd.DataFrame = pd.DataFrame(
        [job.model_dump() for job in rows], columns=list(JobPost.model_fields)
    )
    if rows:
        jobs_df = jobs_df.sort_values(
            by=["site", "date_posted"], ascending=[True, False]
        ).reset_index(drop=True)
    else:
        jobs_df = jobs_df.astype(column_types)
    warnings_by_site = {site: s.warnings for site, s, _ in results if s.warnings}
    if post_filter_notes:
        warnings_by_site["post_filter"] = post_filter_notes
    jobs_df.attrs = {
        "errors": {site: s.error for site, s, _ in results if s.error},
        "warnings": warnings_by_site,
    }
    return jobs_df
