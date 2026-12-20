from __future__ import annotations

import random
import re
import time
from datetime import datetime

from jobspy.instahyre.constant import base_url, detail_url, search_url, size_bands
from jobspy.model import (
    Country,
    JobPost,
    JobType,
    Location,
    Scraper,
    ScraperInput,
    WorkMode,
)
from jobspy.util import (
    TLSRotating,
    check_status,
    create_session,
    description_fields,
    ldjson_jobposting,
    too_old,
)

_REFERER = {"Referer": f"{base_url}/search-jobs/"}

# job_type wire codes (site constants: BOTH 0 / FULL_TIME 1 / INTERNSHIP 2).
_JOB_TYPE_CODES = {JobType.FULL_TIME: 1, JobType.INTERNSHIP: 2}

# jobLocations is an exact match on Instahyre's own city labels (probed
# 2026-12-21: "Bangalore" -> 4,248 jobs; "Bengaluru", "Bangalore, India"
# and country-level "India" -> 0, with meta.location_counts echoing the
# bad input beside the real cities). Normalize common forms before sending
# and drop country-level input so an all-India search is not zeroed out.
_COUNTRY_LEVEL_LOCATIONS = {"india", "bharat", "all india", "anywhere in india"}
_LOCATION_ALIASES = {
    "bengaluru": "Bangalore",
    "bangalore": "Bangalore",
    "bombay": "Mumbai",
    "mumbai": "Mumbai",
    "madras": "Chennai",
    "chennai": "Chennai",
    "new delhi": "Delhi",
    "delhi": "Delhi",
    "delhi ncr": "Delhi",
    "hyderabad": "Hyderabad",
    "pune": "Pune",
    "remote": "Work From Home",
    "wfh": "Work From Home",
    "work from home": "Work From Home",
}


def _normalize_location(location: str | None) -> tuple[str | None, str | None]:
    """Return the native jobLocations value and an optional warning."""
    raw = " ".join((location or "").split())
    if not raw:
        return None, None
    primary = raw.split(",")[0].strip()
    key = " ".join(primary.split()).lower()
    if key in _COUNTRY_LEVEL_LOCATIONS or raw.lower() in _COUNTRY_LEVEL_LOCATIONS:
        return None, (
            f"location '{raw}' is country-level; Instahyre filters by city, "
            "so searching all-India locations"
        )
    canonical = _LOCATION_ALIASES.get(key, primary)
    if canonical != raw:
        return canonical, f"location '{raw}' mapped to Instahyre city '{canonical}'"
    return canonical, None


def _empty_location_warning(location: str, payload: object) -> str | None:
    """Name canonical cities when an unmatched jobLocations value returns 0."""
    if not isinstance(payload, dict):
        return None
    meta = payload.get("meta")
    if not isinstance(meta, dict):
        return None
    counts = meta.get("location_counts")
    if not isinstance(counts, list):
        return None
    valid = [
        str(item.get("name"))
        for item in counts
        if isinstance(item, dict) and item.get("name") and item.get("count")
    ][:8]
    if not valid:
        return None
    return (
        f"instahyre returned 0 jobs for location '{location}'; its filter matches "
        f"Instahyre city labels exactly (e.g. {', '.join(valid)})"
    )


def _company_name_matches(company: str | None, names: list[str]) -> bool:
    """Exact normalized company match; a word-boundary prefix also counts
    (same rule as BDJobs/ZipRecruiter post-filters)."""

    def norm(value: str | None) -> str:
        return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()

    actual = norm(company)
    return any(
        actual == norm(name) or actual.startswith(norm(name) + " ") for name in names
    )


class Instahyre(Scraper):
    """Instahyre public JSON search (opt-in board).

    The SPA's candidate_opportunities/job_search feed answers
    unauthenticated requests with a same-origin Referer (probed round
    18; the /api/v1/job_search alias 404s)."""

    delay = (2, 5)

    def scrape(self, scraper_input: ScraperInput) -> list[JobPost]:
        self.scraper_input = scraper_input
        self.session = create_session(TLSRotating(scraper_input.proxies), scraper_input)
        for name in (
            "seniority",
            "deadline_within_days",
            "education",
            "organization_types",
            "under_10_applicants",
            "easy_apply",
            "company_ids",
            "salary_min",
            "salary_max",
        ):
            if getattr(scraper_input, name):
                self.warn(f"{name} isn't supported, ignoring it")
        modes = scraper_input.effective_work_modes()
        if WorkMode.HYBRID in modes:
            self.warn("work_mode hybrid isn't supported, ignoring it")
        params = self._search_params()
        job_list: list[JobPost] = []
        seen: set[object] = set()
        offset = scraper_input.offset
        first_fetch = True

        while len(job_list) < scraper_input.results_wanted:
            if not first_fetch:
                time.sleep(random.uniform(*self.delay))
            first_fetch = False
            self.log.info(f"search offset: {offset}")
            fetched = False
            for attempt in range(3):
                try:
                    response = self.session.get(
                        search_url,
                        params=params | {"offset": offset},
                        headers=_REFERER,
                        timeout=30,
                    )
                    check_status(response)
                    payload = response.json()
                    fetched = True
                    break
                except Exception as e:
                    if attempt == 2:
                        self.fail(str(e))
                    else:
                        time.sleep(random.uniform(*self.delay))
            if not fetched:
                break
            objects = payload.get("objects") or []
            if (
                offset == scraper_input.offset
                and not objects
                and "jobLocations" in params
            ):
                warning = _empty_location_warning(str(params["jobLocations"]), payload)
                if warning:
                    self.warn(warning)
            total = (payload.get("meta") or {}).get("total_count") or 0
            new_objects = [obj for obj in objects if obj.get("id") not in seen]
            seen.update(obj.get("id") for obj in objects)
            for raw in new_objects:
                if len(job_list) >= scraper_input.results_wanted:
                    break
                job_post = self._process_job(raw)
                if job_post:
                    job_list.append(job_post)
            offset += len(objects)
            if not objects or offset >= total:
                break

        return job_list[: scraper_input.results_wanted]

    def _search_params(self) -> dict[str, str | int | list[str]]:
        scraper_input = self.scraper_input
        params: dict[str, str | int | list[str]] = {}
        if scraper_input.search_term:
            params["skills"] = scraper_input.search_term
        if scraper_input.location:
            native_location, note = _normalize_location(scraper_input.location)
            if native_location:
                params["jobLocations"] = native_location
            if note:
                self.warn(note)
        # years=Y keeps jobs whose experience band admits Y years
        # (workex_min <= Y <= workex_max, probed round 18) — only an
        # exact single-year request maps natively; ranges post-filter
        # on detail workex instead.
        exp_min, exp_max = scraper_input.experience_min, scraper_input.experience_max
        if exp_min is not None and exp_min == exp_max:
            params["years"] = exp_min
        if scraper_input.department_ids:
            params["job_functions"] = list(scraper_input.department_ids)
        if scraper_input.industry_ids:
            params["industry_types"] = list(scraper_input.industry_ids)
        # job_categories honoured (round 18 audit: 32 -> 49 of 17,645);
        # repeated keys like the other list params.
        if scraper_input.classification_ids:
            params["job_categories"] = list(scraper_input.classification_ids)
        if scraper_input.company_names:
            params["companies"] = list(scraper_input.company_names)
        if scraper_input.job_type in _JOB_TYPE_CODES:
            params["job_type"] = _JOB_TYPE_CODES[scraper_input.job_type]
        elif scraper_input.job_type:
            self.warn(
                f"job_type {scraper_input.job_type.value} isn't supported, ignoring it"
            )
        return params

    def _fetch_detail(self, job_id: object) -> dict[str, object] | None:
        try:
            response = self.session.get(
                f"{detail_url}/{job_id}", headers=_REFERER, timeout=30
            )
            check_status(response)
            data = response.json()
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _posted_date(self, job_url: str) -> datetime | None:
        """datePosted from the job page's JSON-LD (search/detail payloads
        carry no date — probed round 18). None when unavailable."""
        try:
            response = self.session.get(job_url, headers=_REFERER, timeout=30)
            check_status(response)
            posting = ldjson_jobposting(response.text)
            raw = posting.get("datePosted") if posting else None
            if isinstance(raw, str):
                return datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except Exception:
            pass
        return None

    def _process_job(
        self, raw: dict[str, object], detail: dict[str, object] | None = None
    ) -> JobPost | None:
        employer = raw.get("employer") or {}
        if not isinstance(employer, dict):
            employer = {}
        company_name = employer.get("company_name") or raw.get("hiring_company_name")
        company_name = str(company_name) if company_name else None
        if self.scraper_input.company_names and not _company_name_matches(
            company_name, self.scraper_input.company_names
        ):
            return None
        locations_value = raw.get("locations")
        if isinstance(locations_value, list):
            places = [str(p).strip() for p in locations_value if str(p).strip()]
        else:
            places = [
                p.strip() for p in str(locations_value or "").split(",") if p.strip()
            ]
        is_remote = any("work from home" in p.lower() for p in places)
        modes = self.scraper_input.effective_work_modes()
        if modes == [WorkMode.REMOTE] and not is_remote:
            return None
        if modes == [WorkMode.ON_SITE] and is_remote:
            return None
        # Gender preference (0=all, 1=male-only, 2=female-only on rows).
        if self.scraper_input.gender:
            gender = raw.get("gender")
            wanted = {"male": 1, "female": 2}
            if isinstance(gender, int) and gender in wanted.values():
                if not any(wanted[g] == gender for g in self.scraper_input.gender):
                    return None
        job_id = raw.get("id")
        experience_range = None
        exp_min = self.scraper_input.experience_min
        exp_max = self.scraper_input.experience_max
        needs_detail = (
            self.scraper_input.fetch_description
            or exp_min is not None
            or exp_max is not None
        )
        if detail is None and needs_detail and job_id is not None:
            detail = self._fetch_detail(job_id)
        if detail is not None:
            workex_min, workex_max = detail.get("workex_min"), detail.get("workex_max")
            if isinstance(workex_min, (int, float)) and isinstance(
                workex_max, (int, float)
            ):
                experience_range = f"{workex_min:g}-{workex_max:g} years"
                # Exact range post-filter over the detail band; the
                # native years= param (single-year requests) already
                # narrowed, ranges land here for edge refinement.
                if exp_min is not None and workex_max < exp_min:
                    return None
                if exp_max is not None and workex_min > exp_max:
                    return None
            elif isinstance(workex_min, (int, float)):
                experience_range = f"{workex_min:g}+ years"
        posted_dt = None
        job_url = str(raw.get("public_url") or "")
        if self.scraper_input.hours_old and job_url:
            posted_dt = self._posted_date(job_url)
            if posted_dt is not None and too_old(
                posted_dt.timestamp(), self.scraper_input.hours_old
            ):
                return None
        keywords_raw = raw.get("keywords")
        keywords = keywords_raw if isinstance(keywords_raw, list) else []
        employee_count = employer.get("employee_count")
        size_label = (
            size_bands.get(employee_count) if isinstance(employee_count, int) else None
        )
        return JobPost(
            id=f"in-{job_id}" if job_id is not None else None,
            title=str(raw.get("title") or (detail or {}).get("title") or ""),
            company=company_name,
            company_logo=str(employer.get("profile_image_src") or "") or None,
            company_num_employees=size_label,
            location=Location(
                city=places[0] if places and not is_remote else None,
                country=Country.INDIA,
            ),
            job_url=job_url
            or str(raw.get("opportunity_url") or "")
            or f"{base_url}/job-{job_id}",
            date_posted=posted_dt.date() if posted_dt else None,
            job_type=(
                [JobType.INTERNSHIP] if detail and detail.get("is_internship") else None
            ),
            is_remote=is_remote,
            work_from_home_type="Remote" if is_remote else None,
            skills=([str(s) for s in keywords] if keywords else None),
            experience_range=experience_range,
        ).model_copy(
            update=description_fields(
                str(detail.get("description") or "") if detail else None,
                self.scraper_input.description_format,
            )
        )

    def fetch_job(self, job_id: str) -> JobPost | None:
        """One job by in-<id>, numeric id, or full job URL, via
        employer_public_jobs/{id} plus the page's JSON-LD date."""
        match = re.search(r"(?:^in-|job-)(\d+)", job_id)
        digits = match.group(1) if match else (job_id if job_id.isdigit() else None)
        if not digits:
            self.warn(f"job '{job_id}' not found")
            return None
        self.session = create_session(
            TLSRotating(self.scraper_input.proxies), self.scraper_input
        )
        detail = self._fetch_detail(int(digits))
        if detail is None or str(detail.get("id")) != digits:
            self.warn(f"job '{job_id}' not found")
            return None
        post = self._process_job(detail, detail)
        if post is not None and post.date_posted is None:
            posted_dt = self._posted_date(post.job_url)
            if posted_dt is not None:
                post = post.model_copy(update={"date_posted": posted_dt.date()})
        return post
