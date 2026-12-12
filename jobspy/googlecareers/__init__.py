from __future__ import annotations

import json
import math
import random
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlencode

from jobspy.googlecareers.constant import base_url, jobs_per_page, seniority_levels
from jobspy.model import (
    JobPost,
    Location,
    Scraper,
    ScraperInput,
    Seniority,
    WorkMode,
)
from jobspy.util import (
    TLSRotating,
    check_status,
    create_session,
    description_fields,
    extract_emails_from_text,
    too_old,
)

_LEVELS = {value: Seniority(value) for value in seniority_levels.values()}


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _company_name_matches(company: str | None, names: list[str]) -> bool:
    """Exact normalized company match; a word-boundary prefix also counts
    (same rule as BDJobs/ZipRecruiter post-filters)."""

    def norm(value: str | None) -> str:
        return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()

    actual = norm(company)
    return any(
        actual == norm(name) or actual.startswith(norm(name) + " ") for name in names
    )


def _ds1_data(html: str, key: str = "ds:1") -> list[object] | None:
    """An AF_initDataCallback payload by key (ds:1 = job list on
    results pages; ds:0 = the single job on job pages, round 18).

    Found by shape, not key alone: the JSON value runs to the first
    `, sideChannel:` that lets it parse (career-ops technique, probed
    round 18 — descriptions can contain the marker text)."""
    marker = re.search(rf"AF_initDataCallback\(\{{key:\s*'{key}'", html)
    if not marker:
        return None
    start = html.find("data:", marker.start())
    if start == -1:
        return None
    start += len("data:")
    idx = start
    for _ in range(20):
        end = html.find(", sideChannel:", idx)
        if end == -1:
            return None
        try:
            data = json.loads(html[start:end])
        except ValueError:
            idx = end + 1
            continue
        return data if isinstance(data, list) else None
    return None


class GoogleCareers(Scraper):
    """Google's own careers board (google.com/about/careers).

    Distinct from Site.GOOGLE (the JS-walled Jobs aggregation): the
    careers results page is server-rendered with the full job set in
    an AF_initDataCallback ds:1 blob — plain HTTP, no login (probed
    round 18). Opt-in board, like Wellfound/Hirist/CutShort."""

    delay = (2, 5)

    def scrape(self, scraper_input: ScraperInput) -> list[JobPost]:
        self.scraper_input = scraper_input
        self.session = create_session(TLSRotating(scraper_input.proxies), scraper_input)
        if scraper_input.company_names:
            self.warn("company_names is post-filtered on exact company name")
        for name in (
            "classification_ids",
            "industry_ids",
            "department_ids",
            "deadline_within_days",
            "company_sizes",
            "education",
            "organization_types",
            "gender",
            "under_10_applicants",
            "easy_apply",
            "salary_min",
            "salary_max",
            "company_ids",
            "experience_min",
            "experience_max",
            "distance",
        ):
            if getattr(scraper_input, name):
                self.warn(f"{name} isn't supported, ignoring it")
        modes = scraper_input.effective_work_modes()
        if WorkMode.HYBRID in modes:
            self.warn("work_mode hybrid isn't supported, ignoring it")
        if scraper_input.sort_by == "date_asc":
            self.warn("sort_by date_asc isn't supported, ignoring it")
        job_list: list[JobPost] = []
        seen: set[str] = set()
        first_page = page = scraper_input.offset // jobs_per_page + 1
        skip = scraper_input.offset % jobs_per_page
        wanted = min(scraper_input.results_wanted, 1000)

        while len(job_list) < wanted:
            if page > first_page:
                time.sleep(random.uniform(*self.delay))
            self.log.info(f"search page: {page}")
            fetched = False
            for attempt in range(3):
                try:
                    response = self.session.get(
                        self._search_url(page), allow_redirects=True, timeout=30
                    )
                    check_status(response)
                    data = _ds1_data(response.text)
                    if data is None:
                        raise ValueError("no ds:1 job data on Google Careers page")
                    fetched = True
                    break
                except Exception as e:
                    if attempt == 2:
                        self.fail(str(e))
                    else:
                        time.sleep(random.uniform(*self.delay))
            if not fetched:
                break
            if data is None:
                break
            jobs = data[0] if data and isinstance(data[0], list) else []
            total = data[2] if len(data) > 2 and isinstance(data[2], int) else 0
            last_page = math.ceil(total / jobs_per_page) if total else page
            new_jobs = [
                job
                for job in jobs
                if isinstance(job, list) and str(job[0] if job else "") not in seen
            ]
            seen.update(str(job[0]) for job in jobs if isinstance(job, list) and job)
            for raw in new_jobs[skip if page == first_page else 0 :]:
                job_post = self._process_job(raw)
                if job_post:
                    job_list.append(job_post)
                    if len(job_list) >= wanted:
                        break
            if not new_jobs or page >= last_page:
                break
            page += 1

        return job_list

    def _search_url(self, page: int) -> str:
        scraper_input = self.scraper_input
        params: dict[str, str | int] = {}
        query = scraper_input.google_search_term or scraper_input.search_term
        if query:
            params["q"] = query
        if scraper_input.location:
            params["location"] = scraper_input.location
        if scraper_input.sort_by == "date_desc":
            params["sort_by"] = "date"
        if page > 1:
            params["page"] = page
        return f"{base_url}/?{urlencode(params)}" if params else f"{base_url}/"

    def _process_job(self, job: list[object]) -> JobPost | None:
        # Positional ds:1 record (indices probed round 18 against the
        # live payload; borgius/jobspy-js and career-ops agree).
        # Sanity-check the load-bearing slots: a shifted index must
        # skip the row, never silently mis-map it.
        if len(job) <= 20:
            return None
        raw_id, title = job[0], job[1]
        if not (isinstance(raw_id, str) and raw_id.isdigit()):
            return None
        if not (isinstance(title, str) and title.strip()):
            return None
        posted_epoch = None
        posted_slot = job[12]
        if isinstance(posted_slot, list) and posted_slot:
            candidate = posted_slot[0]
            if (
                isinstance(candidate, int)
                and 946684800
                <= candidate
                <= int(datetime.now(timezone.utc).timestamp()) + 86400
            ):
                posted_epoch = candidate
        if posted_epoch is not None and too_old(
            posted_epoch, self.scraper_input.hours_old
        ):
            return None
        company = job[7] if isinstance(job[7], str) and job[7] else "Google"
        if self.scraper_input.company_names and not _company_name_matches(
            company, self.scraper_input.company_names
        ):
            return None
        level = seniority_levels.get(job[20]) if isinstance(job[20], int) else None
        seniority = _LEVELS[level] if level else None
        if (
            seniority is not None
            and self.scraper_input.seniority
            and seniority not in self.scraper_input.seniority
        ):
            return None
        city = state = country = None
        is_remote = False
        locations = job[9]
        if isinstance(locations, list) and locations:
            first = locations[0]
            if isinstance(first, list) and first:
                display = str(first[0] or "")
                is_remote = "remote" in display.lower()
                if len(first) > 2 and isinstance(first[2], str):
                    city = first[2]
                if len(first) > 4 and isinstance(first[4], str):
                    state = first[4]
                if len(first) > 5 and isinstance(first[5], str):
                    from jobspy.indeed.constant import countries as _countries

                    country = _countries.get(first[5].upper(), first[5])
        modes = self.scraper_input.effective_work_modes()
        if modes == [WorkMode.REMOTE] and not is_remote:
            return None
        if modes == [WorkMode.ON_SITE] and is_remote:
            return None
        sections = []
        for slot in (10, 3, 4, 19):
            section = job[slot]
            if isinstance(section, list) and len(section) > 1 and section[1]:
                sections.append(str(section[1]))
        description_html = "\n".join(sections) or None
        return JobPost(
            id=f"gc-{raw_id}",
            title=title.strip(),
            company=company,
            location=Location(city=city, state=state, country=country),
            job_url=f"{base_url}/{raw_id}-{_slugify(title)}",
            date_posted=(
                datetime.fromtimestamp(posted_epoch, timezone.utc).date()
                if posted_epoch
                else None
            ),
            job_level=seniority.value if seniority else None,
            is_remote=is_remote,
            work_from_home_type="Remote" if is_remote else None,
            emails=extract_emails_from_text(description_html),
        ).model_copy(
            update=description_fields(
                description_html, self.scraper_input.description_format
            )
        )

    def fetch_job(self, job_id: str) -> JobPost | None:
        """One job by gc-<id>, numeric id, or full careers URL.

        The single-job page (results/<id>) embeds the same ds:1 block
        with the job (probed round 18)."""
        raw = job_id.removeprefix("gc-")
        match = re.search(r"/results/(\d+)", raw)
        digits = match.group(1) if match else raw
        if not digits.isdigit():
            self.warn(f"job '{job_id}' not found")
            return None
        self.session = create_session(
            TLSRotating(self.scraper_input.proxies), self.scraper_input
        )
        try:
            response = self.session.get(
                f"{base_url}/{digits}", allow_redirects=True, timeout=30
            )
            check_status(response)
            # Job pages carry the job itself in ds:0 (data[0] is the
            # record); ds:1 holds similar jobs (probed round 18).
            data = _ds1_data(response.text, key="ds:0")
            raw_job = None
            if data and isinstance(data[0], list) and data[0]:
                if isinstance(data[0][0], str) and data[0][0].isdigit():
                    raw_job = data[0]
                else:
                    raw_job = next(
                        (
                            job
                            for job in data[0]
                            if isinstance(job, list) and str(job[0]) == digits
                        ),
                        None,
                    )
            if raw_job is None:
                data = _ds1_data(response.text)
                jobs = data[0] if data and isinstance(data[0], list) else []
                raw_job = next(
                    (
                        job
                        for job in jobs
                        if isinstance(job, list) and str(job[0]) == digits
                    ),
                    None,
                )
            if raw_job is None:
                self.warn(f"job '{job_id}' not found")
                return None
            return self._process_job(raw_job)
        except Exception as e:
            self.warn(f"job '{job_id}': {e}")
            return None
