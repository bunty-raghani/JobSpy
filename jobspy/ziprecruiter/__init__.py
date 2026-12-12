from __future__ import annotations

import json
import math
import random
import re
import time
from datetime import date, timedelta

from jobspy.model import (
    Compensation,
    Country,
    JobPost,
    JobType,
    Location,
    Scraper,
    ScraperInput,
)
from jobspy.util import (
    TLSRotating,
    check_status,
    create_session,
    description_fields,
    get_enum_from_job_type,
    ldjson_fields,
    ldjson_jobposting,
    too_old,
)
from jobspy.ziprecruiter.constant import (
    broad_locations,
    deep_location_partitions,
    experience_level_codes,
    job_type_codes,
    jobs_per_page,
    location_type_codes,
    pay_intervals,
)
from jobspy.ziprecruiter.model import EmploymentType, Job, JobDetails, JobSearch, Pay
from jobspy.ziprecruiter.util import direct_url, page_values

# Search-card education levels (probed 2026-12-12 round 11: card ints
# cross-checked against the detail page's EDUCATION_LEVEL_* strings for
# the same jobs; levels are ZipRecruiter-predicted expectations).
_EDUCATION_LEVELS = {
    1: "none",
    2: "high_school",
    3: "associate",
    4: "bachelor",
    5: "master",
    6: "doctoral",
}


def _card_education_levels(education: dict[str, object] | None) -> set[str]:
    """Unified education levels a search card lists (required + preferred)."""
    levels: set[str] = set()
    educations = (education or {}).get("educations")
    if not isinstance(educations, list):
        return levels
    for entry in educations:
        if isinstance(entry, dict):
            level = _EDUCATION_LEVELS.get(entry.get("level"))  # type: ignore[arg-type]
            if level:
                levels.add(level)
    return levels


def _experience_range_from_months(months: int | None) -> str | None:
    """Detail monthsOfExperience -> experience_range text ("2 years")."""
    if months is None:
        return None
    return f"{months / 12:g} years"


def _valid_through(html: str) -> date | None:
    """Application deadline from the job page's JSON-LD JobPosting."""
    for match in re.finditer(
        r'<script type="application/ld\+json">(.*?)</script>', html, re.S
    ):
        try:
            data = json.loads(match.group(1))
        except Exception:
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, dict) and item.get("validThrough"):
                try:
                    return date.fromisoformat(str(item["validThrough"])[:10])
                except ValueError:
                    return None
    return None


def _company_name_matches(company: str | None, names: list[str]) -> bool:
    """Exact normalized company match; a word-boundary prefix also counts."""

    def norm(value: str | None) -> str:
        return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()

    actual = norm(company)
    return any(
        actual == norm(name) or actual.startswith(norm(name) + " ") for name in names
    )


def _company_slug(company_url: str | None) -> str | None:
    """The /co/<slug>/Jobs slug SearchAPI also uses as company_id."""
    match = re.search(r"/co/([^/]+)/", company_url or "")
    return match.group(1) if match else None


class ZipRecruiter(Scraper):
    base_url = "https://www.ziprecruiter.com"
    delay = (3, 7)

    def scrape(self, scraper_input: ScraperInput) -> list[JobPost]:
        self.scraper_input = scraper_input
        # TLSRotating defaults to chrome impersonation (the previous
        # safari pin added nothing: both fingerprints get the same
        # zrbc 307 redirect on search, probed round 11).
        self.session = create_session(TLSRotating(scraper_input.proxies), scraper_input)
        variants = self._filter_variants()
        fanout_count = len(variants)
        # Deep-pagination splits (round 14): ZipRecruiter stops paging
        # after ~10 pages; when still short, partition by employment
        # type (each a fresh search; measured to beat work-mode
        # partitions, whose top pages overlap the main search heavily).
        if not scraper_input.job_type:
            variants = variants + [
                {"refine_by_employment": code} for code in job_type_codes.values()
            ]
        # Second deep level (round 15): for nationwide searches, metro
        # partitions after employment splits (each metro search has its
        # own page cap; measured to lift the ~344-row US ceiling).
        location = scraper_input.location or ""
        if location.strip().lower() in broad_locations:
            variants = variants + [
                {"location": metro} for metro in deep_location_partitions
            ]
        variant_index = 0
        # Per-variant cumulative quota (see Glassdoor.scrape): each
        # fan-out variant fills an equal share, later ones backfill;
        # deep variants fill whatever remains.
        variant_target = math.ceil(scraper_input.results_wanted / fanout_count)
        params = self._search_params(variants[0])
        job_list: list[JobPost] = []
        seen: set[object] = set()
        first_page = page = scraper_input.offset // jobs_per_page + 1
        skip = scraper_input.offset % jobs_per_page

        while len(job_list) < scraper_input.results_wanted:
            if page > first_page:
                time.sleep(random.uniform(*self.delay))
            self.log.info(f"search page: {page}")
            # Retry transient blocks (429/5xx) before giving up: the
            # edge throttles bursts from one IP (probed round 11-12).
            fetched = False
            for attempt in range(3):
                try:
                    # /jobs-search/1 redirects to /jobs-search, and every
                    # search now 307-redirects to itself with a zrbc token
                    # (probed round 11); TLSRotating sessions default to
                    # allow_redirects=False, which check_status rejects.
                    path = "/jobs-search" if page == 1 else f"/jobs-search/{page}"
                    response = self.session.get(
                        self.base_url + path, params=params, allow_redirects=True
                    )
                    check_status(response)
                    search = JobSearch.model_validate(
                        page_values(response.text, "jobKeysMap", "jobCards", "jobCount")
                    )
                    last_page = math.ceil(search.jobCount / jobs_per_page)
                    jobs = {job.get("listingKey"): job for job in search.jobs}
                    new_jobs = [job for key, job in jobs.items() if key not in seen]
                    seen.update(jobs)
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
                try:
                    job_post = self._process_job(job)
                except Exception as e:
                    self.log.warning(f"skipping job: {e}")
                    continue
                if job_post:
                    job_list.append(job_post)
                    if len(job_list) >= variant_target:
                        break

            if not new_jobs or page >= last_page or len(job_list) >= variant_target:
                # Variant exhausted (or quota share reached): advance
                # to the next fan-out variant or finish.
                variant_index += 1
                if variant_index >= len(variants):
                    break
                params = self._search_params(variants[variant_index])
                variant_target = (
                    math.ceil(
                        scraper_input.results_wanted
                        * (variant_index + 1)
                        / fanout_count
                    )
                    if variant_index < fanout_count
                    else scraper_input.results_wanted
                )
                page = first_page
                continue
            page += 1

        return job_list

    def _filter_variants(self) -> list[dict[str, str] | None]:
        """One location-type override per requested work mode.

        refine_by_location_type honours one value, so several modes
        fan out into one paginated search per mode (merged deduped).
        """
        modes = self.scraper_input.effective_work_modes()
        if len(modes) <= 1 or any(mode not in location_type_codes for mode in modes):
            return [None]
        return [
            {"refine_by_location_type": location_type_codes[mode]} for mode in modes
        ]

    def _search_params(
        self, overrides: dict[str, str] | None = None
    ) -> dict[str, str | int]:
        overrides = overrides or {}
        search_term = self.scraper_input.search_term
        job_type = self.scraper_input.job_type
        if job_type == JobType.INTERNSHIP:
            if "internship" not in (search_term or "").lower():
                search_term = f"{search_term or ''} internship".strip()
        elif job_type and job_type not in job_type_codes:
            self.warn(f"job_type {job_type.value} isn't supported, ignoring it")
        params: dict[str, str | int | None] = {
            "search": search_term,
            "location": self.scraper_input.location,
            "radius": self.scraper_input.distance,
        }
        if hours_old := self.scraper_input.hours_old:
            params["days"] = math.ceil(hours_old / 24)
        if job_type in job_type_codes and "refine_by_employment" not in overrides:
            params["refine_by_employment"] = job_type_codes[job_type]
        # One location type per search (see constant.py for probed
        # values); several modes fan out via _filter_variants.
        modes = self.scraper_input.effective_work_modes()
        if (
            len(modes) == 1
            and modes[0] in location_type_codes
            and "refine_by_location_type" not in overrides
        ):
            params["refine_by_location_type"] = location_type_codes[modes[0]]
        elif modes and "refine_by_location_type" not in overrides:
            self.warn("work_mode isn't supported, ignoring it")
        # Salary bounds are annual and match on ZipRecruiter's shown range,
        # estimates included (probed: 500000 floor -> 3 of 539 jobs).
        if self.scraper_input.salary_min is not None:
            params["refine_by_salary"] = int(self.scraper_input.salary_min)
        if self.scraper_input.salary_max is not None:
            params["refine_by_salary_ceil"] = int(self.scraper_input.salary_max)
        # Experience levels (probed values in constant.py); several levels
        # go as one comma list (junior,senior returned 443 of 539, between
        # the singles' 173 and 373). Unmapped levels (executive) warn.
        if seniority := self.scraper_input.seniority:
            codes = []
            for level in seniority:
                if level in experience_level_codes:
                    codes.append(experience_level_codes[level])
                else:
                    self.warn(f"seniority {level.value} isn't supported, ignoring it")
            if codes:
                params["refine_by_experience_level"] = ",".join(codes)
        # No company/deadline search parameters exist (the search page's
        # refine_by_* set is salary/employment/location/experience/
        # apply-type only, probed round 11); those filters post-filter
        # on returned card/detail fields in _process_job.
        if self.scraper_input.company_names:
            self.warn("company_names is post-filtered on exact company name")
        if self.scraper_input.company_ids:
            self.warn("company_ids is post-filtered on company slug")
        if self.scraper_input.deadline_within_days is not None:
            self.warn("deadline_within_days is post-filtered on detail expiry dates")
        for name in (
            "classification_ids",
            "industry_ids",
            "department_ids",
            "organization_types",
            "sort_by",
            "gender",
            "under_10_applicants",
        ):
            if getattr(self.scraper_input, name):
                self.warn(f"{name} isn't supported, ignoring it")
        if self.scraper_input.easy_apply:
            params["refine_by_apply_type"] = "has_zipapply"
        params.update(overrides)
        return {name: value for name, value in params.items() if value}

    def _process_job(self, raw: object) -> JobPost | None:
        job = Job.model_validate(raw)
        posted = job.postedAtUtc
        if too_old(posted.timestamp(), self.scraper_input.hours_old):
            return None
        job_type = self._parse_job_type(job.employmentTypes)
        if self.scraper_input.job_type == JobType.INTERNSHIP and (
            JobType.INTERNSHIP not in (job_type or [])
        ):
            return None
        # Card-level post-filters (known values only; unknown kept):
        # education expectations, exact company name, company slug.
        if self.scraper_input.education:
            levels = _card_education_levels(job.education)
            if levels and not (levels & set(self.scraper_input.education)):
                return None
        if self.scraper_input.company_names and not _company_name_matches(
            job.name, self.scraper_input.company_names
        ):
            return None
        if self.scraper_input.company_ids:
            slug = _company_slug(job.companyUrl)
            if slug is None or slug.lower() not in {
                company_id.lower() for company_id in self.scraper_input.company_ids
            }:
                return None

        country = Country.CANADA if job.countryCode == "CA" else Country.USA
        apply_url = job.applyButtonConfig.externalApplyUrl
        job_post = JobPost(
            id=f"zr-{job.listingKey}",
            title=job.title,
            company=job.name,
            company_url=self.base_url + job.companyUrl if job.companyUrl else None,
            company_logo=job.logoUrl,
            location=Location(city=job.city, state=job.stateCode, country=country),
            job_url=self.base_url + job.rawCanonicalZipJobPageUrl,
            job_url_direct=direct_url(apply_url) if apply_url else None,
            date_posted=posted.date(),
            job_type=job_type,
            # REMOTE or REMOTE_OPTIONAL
            is_remote=any("REMOTE" in t.name for t in job.locationTypes),
            **self._parse_salary(job.pay).model_dump(),
        )
        # Details are also fetched when a filter needs detail-only
        # fields: deadline (JSON-LD validThrough), experience bounds
        # (monthsOfExperience -> experience_range, generic post-filter)
        # and company sizes (companySizeDisplay, generic post-filter).
        if (
            self.scraper_input.fetch_description
            or self.scraper_input.deadline_within_days is not None
            or self.scraper_input.experience_min is not None
            or self.scraper_input.experience_max is not None
            or self.scraper_input.company_sizes
        ):
            details = self._fetch_details(job.listingKey, job_post.job_url)
            valid_through = details.pop("_valid_through", None)
            if (
                self.scraper_input.deadline_within_days is not None
                and isinstance(valid_through, date)
                and valid_through
                > date.today() + timedelta(days=self.scraper_input.deadline_within_days)
            ):
                return None
            job_post = job_post.model_copy(update=details)
        return job_post

    @staticmethod
    def _parse_job_type(types: list[EmploymentType]) -> list[JobType] | None:
        names = (t.name.split("NAME_")[1].replace("_", "").lower() for t in types)
        return [
            t
            for name in names
            if (t := get_enum_from_job_type(name.replace("contractor", "contract")))
        ] or None

    @staticmethod
    def _parse_salary(pay: Pay) -> Compensation:
        if not pay.visible:
            return Compensation()
        if pay.currency is None:
            raise ValueError("no pay currency")
        return Compensation(
            interval=pay_intervals.get(pay.interval or ""),
            min_amount=pay.min,
            max_amount=pay.max,
            currency=pay.currency.removeprefix("PAY_CURRENCY_"),
        )

    def fetch_job(self, job_id: str) -> JobPost | None:
        """One job from its full job-page URL (listing keys alone cannot
        reconstruct the slug URL ZipRecruiter requires). Base fields
        come from the page's JSON-LD JobPosting; _fetch_details adds
        description/company widgets/benefits on a second fetch of the
        same page, as in scrape with fetch_description."""
        if not job_id.startswith("http"):
            self.warn("zip_recruiter get_job needs a full job URL")
            return None
        self.session = create_session(
            TLSRotating(self.scraper_input.proxies), self.scraper_input
        )
        try:
            response = self.session.get(job_id, allow_redirects=True)
            check_status(response)
            posting = ldjson_jobposting(response.text)
            if not posting or not posting.get("title"):
                self.warn(f"job '{job_id}' not found")
                return None
        except Exception as e:
            self.warn(f"job '{job_id}': {e}")
            return None
        fields = ldjson_fields(posting)
        description_html = fields.pop("description_html", None)
        jid_match = re.search(r"[?&]jid=([^&]+)", response.url)
        post = JobPost(
            id=f"zr-{jid_match.group(1)}" if jid_match else None,
            job_url=response.url,
            title=str(fields.get("title") or ""),
        ).model_copy(
            update={
                **description_fields(
                    description_html if isinstance(description_html, str) else None,
                    self.scraper_input.description_format,
                ),
                **fields,
            }
        )
        details = self._fetch_details(None, response.url)
        details.pop("_valid_through", None)
        return post.model_copy(
            update={k: v for k, v in details.items() if k in JobPost.model_fields}
        )

    def _fetch_details(self, job_id: str | None, job_url: str) -> dict[str, object]:
        # Detail pages are throttled harder than search (429s observed
        # round 11-12); retry with backoff before degrading to {}.
        job = None
        fields: dict[str, object] = {}
        response = None
        for attempt in range(3):
            try:
                response = self.session.get(job_url, allow_redirects=True)
                check_status(response)
                job = JobDetails.model_validate(
                    page_values(response.text, "jobDetails")["jobDetails"]
                )
                fields = description_fields(
                    job.htmlFullDescription, self.scraper_input.description_format
                )
                break
            except Exception as e:
                if attempt == 2:
                    self.warn(f"job {job_id}: {e}")
                    return {}
                time.sleep(random.uniform(*self.delay))
        assert job is not None and response is not None

        industries = job.canonicalIndustries
        website = job.canonicalWebsite
        rating = job.rating
        result = {
            **fields,
            "company_industry": industries[0] if industries else None,
            "company_url_direct": f"https://{website}" if website else None,
            "company_num_employees": job.companySizeDisplay,
            "company_addresses": job.hqLocation,
            "company_description": job.about or job.description,
            "company_rating": round(rating / 2, 2) if rating else None,
        }
        if (months := job.monthsOfExperience) is not None:
            result["experience_range"] = _experience_range_from_months(months)
        # Detail benefits carry string enum names (cards carry ints);
        # strip the BENEFIT_TYPE_NAME_ prefix into JobPost.benefits.
        if job.benefits:
            labels = [
                str(entry.get("name", "")).removeprefix("BENEFIT_TYPE_NAME_")
                for entry in job.benefits
                if isinstance(entry, dict) and entry.get("name")
            ]
            if labels:
                result["benefits"] = [
                    label.replace("_", " ").title() for label in labels
                ]
        if (valid_through := _valid_through(response.text)) is not None:
            result["_valid_through"] = valid_through
        return result
