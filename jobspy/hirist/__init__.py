from __future__ import annotations

import math
import random
import re
import time

from jobspy.hirist.constant import (
    base_url,
    city_ids,
    country,
    detail_url,
    jobs_per_page,
    search_url,
)
from jobspy.hirist.model import Job, SearchResponse
from jobspy.model import (
    Compensation,
    CompensationInterval,
    JobPost,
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
    too_old,
    utc_date,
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


class Hirist(Scraper):
    delay = (2, 5)

    def scrape(self, scraper_input: ScraperInput) -> list[JobPost]:
        self.scraper_input = scraper_input
        self.session = create_session(TLSRotating(scraper_input.proxies), scraper_input)
        params = self._search_params()
        job_list: list[JobPost] = []
        seen: set[object] = set()
        first_page = page = scraper_input.offset // jobs_per_page + 1
        skip = scraper_input.offset % jobs_per_page

        while len(job_list) < scraper_input.results_wanted:
            if page > first_page:
                time.sleep(random.uniform(*self.delay))
            self.log.info(f"search page: {page}")
            fetched = False
            for attempt in range(3):
                try:
                    response = self.session.get(
                        search_url,
                        params=params | {"pageNo": page},
                        headers={"Referer": f"{base_url}/"},
                    )
                    check_status(response)
                    result = SearchResponse.model_validate(response.json())
                    rows = result.data or []
                    last_page = result.totalPages or page
                    new_jobs = [job for job in rows if job.id not in seen]
                    seen.update(job.id for job in rows)
                    fetched = True
                    break
                except Exception as e:
                    if attempt == 2:
                        self.fail(str(e))
                    else:
                        time.sleep(random.uniform(*self.delay))
            if not fetched:
                break

            for job in new_jobs[skip if page == first_page else 0 :]:
                job_post = self._process_job(job)
                if job_post:
                    # Descriptions live only on the detail endpoint
                    # (round 17); fetch per job when requested.
                    if scraper_input.fetch_description:
                        detail = self._fetch_detail(job.id)
                        if detail is not None and detail.introText:
                            job_post = job_post.model_copy(
                                update=description_fields(
                                    detail.introText,
                                    scraper_input.description_format,
                                )
                            )
                    job_list.append(job_post)
                    if len(job_list) >= scraper_input.results_wanted:
                        break

            if not new_jobs or page >= last_page:
                break
            page += 1

        return job_list

    def _search_params(self) -> dict[str, str | int]:
        scraper_input = self.scraper_input
        params: dict[str, str | int] = {"query": scraper_input.search_term or ""}
        if scraper_input.location:
            place = scraper_input.location.split(",")[0].strip()
            if place.isdigit():
                params["loc"] = place
            elif place.lower() in city_ids:
                params["loc"] = city_ids[place.lower()]
            elif place.lower() != "india":
                self.warn(
                    f"location '{place}' not resolved to a Hirist city id, "
                    "searching all India"
                )
        if scraper_input.experience_min is not None:
            params["minexp"] = scraper_input.experience_min
        if scraper_input.experience_max is not None:
            params["maxexp"] = scraper_input.experience_max
        if hours_old := scraper_input.hours_old:
            params["posting"] = math.ceil(hours_old / 24)
        # categoryId honoured, comma-union (round 17: 1→313 & 1,16→553
        # of 1125 baseline; absurd id → 0). Maps to classification_ids.
        if scraper_input.classification_ids:
            params["categoryId"] = ",".join(
                str(cid) for cid in scraper_input.classification_ids
            )
        if scraper_input.company_names:
            self.warn("company_names is post-filtered on exact company name")
        if scraper_input.company_ids:
            self.warn("company_ids is post-filtered on company id")
        modes = scraper_input.effective_work_modes()
        if modes == [WorkMode.REMOTE]:
            pass  # handled in _process_job (workFromHome known per row)
        elif modes:
            self.warn("work_mode isn't supported, ignoring it")
        for name in (
            "seniority",
            "industry_ids",
            "department_ids",
            "deadline_within_days",
            "education",
            "organization_types",
            "sort_by",
            "gender",
            "under_10_applicants",
            "easy_apply",
        ):
            if getattr(scraper_input, name):
                self.warn(f"{name} isn't supported, ignoring it")
        return params

    def _process_job(self, job: Job) -> JobPost | None:
        if too_old((job.createdTimeMs or 0) / 1000, self.scraper_input.hours_old):
            return None
        company = job.companyData
        company_name = company.companyName if company else None
        if self.scraper_input.company_names and not _company_name_matches(
            company_name, self.scraper_input.company_names
        ):
            return None
        if self.scraper_input.company_ids and (
            company is None
            or str(company.companyId) not in self.scraper_input.company_ids
        ):
            return None
        is_remote = bool(job.workFromHome)
        if (
            self.scraper_input.effective_work_modes() == [WorkMode.REMOTE]
            and not is_remote
        ):
            return None
        salary = Compensation()
        if not job.hideSal and job.minSal and job.maxSal:
            # Hirist publishes LPA (lakh INR/year); store annual INR.
            salary = Compensation(
                interval=CompensationInterval.YEARLY,
                min_amount=job.minSal * 100_000,
                max_amount=job.maxSal * 100_000,
                currency="INR",
            )
        experience_range = None
        if job.min is not None or job.max is not None:
            if job.min is not None and job.max is not None:
                experience_range = f"{job.min}-{job.max} years"
            elif job.min is not None:
                experience_range = f"{job.min}+ years"
            else:
                experience_range = f"{job.max} years"
        city = None
        if job.locations:
            city = job.locations[0].name
        ambition = company.ambitionBoxInfo if company else None
        rating = job.minRatingAb or (ambition.aggregateRating if ambition else None)
        return JobPost(
            id=f"hi-{job.id}",
            title=job.title or "",
            company=company_name,
            company_logo=(company.logo or company.logoPath) if company else None,
            company_rating=rating,
            company_industry=ambition.primaryIndustry if ambition else None,
            company_num_employees=ambition.totalEmployeesIndia if ambition else None,
            company_reviews_count=(
                company.ambitionBoxInfo.reviewsCount
                if company and company.ambitionBoxInfo
                else None
            ),
            location=Location(city=city, country=country),
            job_url=job.jobDetailUrl or f"{base_url}/j/{job.id}",
            date_posted=utc_date((job.createdTimeMs or 0) / 1000),
            is_remote=is_remote,
            work_from_home_type="Remote" if is_remote else None,
            skills=[tag.name for tag in (job.tags or []) if tag.name] or None,
            experience_range=experience_range,
            listing_type="premium" if job.premium else None,
            **salary.model_dump(),
        ).model_copy(
            update=description_fields(
                job.introText, self.scraper_input.description_format
            )
        )

    def _fetch_detail(self, raw_id: int) -> Job | None:
        """One job via /job/detail?jobcode= (round 17: unauthenticated,
        full JD in introText; round-14 probes missed this param name)."""
        try:
            response = self.session.get(
                detail_url,
                params={"jobcode": raw_id},
                headers={"Referer": f"{base_url}/"},
                timeout=30,
            )
            check_status(response)
            return Job.model_validate(response.json().get("data") or {})
        except Exception:
            return None

    def fetch_job(self, job_id: str) -> JobPost | None:
        """One job by numeric id, hi-<id>, or full job URL, via
        Gladiator's /job/detail?jobcode= endpoint (round 17)."""
        raw = job_id.removeprefix("hi-")
        match = re.search(r"-(\d+)$", raw) if "/" in raw else None
        digits = match.group(1) if match else raw
        if not digits.isdigit():
            self.warn(f"job '{job_id}' not found")
            return None
        self.session = create_session(
            TLSRotating(self.scraper_input.proxies), self.scraper_input
        )
        detail = self._fetch_detail(int(digits))
        if detail is None or detail.id != int(digits):
            self.warn(f"job '{job_id}' not found")
            return None
        return self._process_job(detail)
