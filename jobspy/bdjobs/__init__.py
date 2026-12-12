from __future__ import annotations

import itertools
import math
import random
import re
import time
from datetime import date, datetime
from urllib.parse import urlparse

from jobspy.bdjobs.constant import (
    description_sections,
    gender_codes,
    job_level_codes,
    job_type_codes,
    job_type_labels,
    jobs_per_page,
    locations,
    organization_type_codes,
    search_params,
    workplace_codes,
)
from jobspy.bdjobs.model import Job, JobDetails, JobSearch
from jobspy.model import (
    Compensation,
    CompensationInterval,
    JobPost,
    JobType,
    Location,
    Scraper,
    ScraperInput,
    Seniority,
    WorkMode,
)
from jobspy.util import (
    RequestsRotating,
    check_status,
    create_session,
    description_fields,
    too_old,
)


def _workplace_mode(workplace: str | None) -> WorkMode | None:
    """BDJobs WorkPlace label -> work mode.

    Both hybrid spellings occur in the data ("Home,Office" and
    "Office,Home"), so the label is compared as a parts set.
    """
    parts = {
        part.strip().lower() for part in (workplace or "").split(",") if part.strip()
    }
    if parts == {"home"}:
        return WorkMode.REMOTE
    if parts == {"office"}:
        return WorkMode.ON_SITE
    if parts == {"home", "office"}:
        return WorkMode.HYBRID
    return None


_WORKPLACE_LABELS = {
    WorkMode.REMOTE: "Remote",
    WorkMode.ON_SITE: "Work from office",
    WorkMode.HYBRID: "Hybrid",
}

# eduRec free-text phrases per unified education level (probed samples:
# "Bachelor of Science (BSc)...", "Master of Law (LLM)...").
_EDUCATION_PHRASES = {
    "high_school": (
        "higher secondary",
        "secondary school",
        "high school",
        "hsc",
        "ssc",
    ),
    "associate": ("diploma",),
    "bachelor": ("bachelor", "bsc", "b.sc", "bba", "b.com", "honours", "honors"),
    "master": ("master", "msc", "m.sc", "mba", "m.com", "llm"),
    "doctoral": ("phd", "ph.d", "doctorate", "doctoral"),
}


def _education_text_matches(text: str | None, levels: list[str]) -> bool | None:
    """BDJobs eduRec text vs requested levels: True/False, None=unknown.

    eduRec is free HTML text; a job is dropped only when its text names
    none of the requested levels. Empty/"NA" text is unknown (kept),
    matching the other boards' label handling.
    """
    if not text or not text.strip() or text.strip() == "NA":
        return None
    lowered = re.sub(r"<[^>]+>|&[a-z#0-9]+;", " ", text).lower()
    return any(
        phrase in lowered for level in levels for phrase in _EDUCATION_PHRASES[level]
    )


def _company_name_matches(company: str | None, names: list[str]) -> bool:
    """Exact normalized company match; a word-boundary prefix also counts
    ("BRAC" matches "BRAC Bank PLC", but not "BRAC" inside another word).
    """

    def norm(value: str | None) -> str:
        return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()

    actual = norm(company)
    return any(
        actual == norm(name) or actual.startswith(norm(name) + " ") for name in names
    )


class BDJobs(Scraper):
    base_url = "https://bdjobs.com"
    search_url = "https://api.bdjobs.com/Jobs/api/JobSearch/GetJobSearch"
    details_url = "https://gateway.bdjobs.com/jobapply/api/JobSubsystem/Job-Details"
    delay = (2, 5)

    def scrape(self, scraper_input: ScraperInput) -> list[JobPost]:
        self.scraper_input = scraper_input
        self.session = create_session(
            RequestsRotating(scraper_input.proxies), scraper_input
        )
        variants = self._filter_variants()
        variant_index = 0
        # Per-variant cumulative quota (see Glassdoor.scrape): each
        # fan-out variant fills an equal share, later ones backfill.
        variant_target = math.ceil(scraper_input.results_wanted / len(variants))
        params = self._search_params(variants[0])
        job_list: list[JobPost] = []
        seen = set()
        page, skip = 1, scraper_input.offset

        while len(job_list) < scraper_input.results_wanted:
            if page > 1:
                time.sleep(random.uniform(*self.delay))
            self.log.info(f"search page: {page}")
            # BDJobs intermittently 503s unrelated pages (documented);
            # retry the page fetch before giving up on the board.
            fetched = False
            for attempt in range(3):
                try:
                    response = self.session.get(
                        self.search_url,
                        params=params | {"pg": page},
                    )
                    check_status(response)
                    result = JobSearch.model_validate(response.json())
                    jobs = result.data
                    if page == 1:
                        jobs = (result.premiumData or []) + jobs
                    last_page = result.totalpages
                    new_jobs = []
                    for job in jobs:
                        if job.get("Jobid") not in seen:
                            seen.add(job.get("Jobid"))
                            new_jobs.append(job)
                    fetched = True
                    break
                except Exception as e:
                    if attempt == 2:
                        self.fail(str(e))
                    else:
                        time.sleep(random.uniform(*self.delay))
            if not fetched:
                break

            for job in new_jobs[skip:]:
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
                variant_target = min(
                    scraper_input.results_wanted,
                    math.ceil(
                        scraper_input.results_wanted
                        * (variant_index + 1)
                        / len(variants)
                    ),
                )
                page = 1
                continue
            skip = max(skip - len(new_jobs), 0)
            page += 1 + skip // jobs_per_page
            skip %= jobs_per_page

        return job_list

    def _filter_variants(self) -> list[dict[str, str | int] | None]:
        """Single-value overrides for multi-value fan-out searches.

        category/industry/org/gender each honour one value (probed),
        so multi-value dimensions fan out into one paginated search
        per combination (cartesian product, capped at 12), merged
        deduped by scrape(). Beyond the cap: first-value + warning.
        """
        dimensions: list[tuple[str, list[str | int]]] = []
        if classification_ids := self.scraper_input.classification_ids:
            if len(classification_ids) > 1:
                dimensions.append(("category", list(classification_ids)))
        if industry_ids := self.scraper_input.industry_ids:
            if len(industry_ids) > 1:
                dimensions.append(("industry", list(industry_ids)))
        if organization_types := self.scraper_input.organization_types:
            if len(organization_types) > 1:
                dimensions.append(
                    (
                        "org",
                        [organization_type_codes[kind] for kind in organization_types],
                    )
                )
        if gender := self.scraper_input.gender:
            if len(gender) > 1:
                dimensions.append(("gender", [gender_codes[g] for g in gender]))
        if not dimensions:
            return [None]
        combinations = 1
        for _, values in dimensions:
            combinations *= len(values)
        if combinations > 12:
            self.warn(
                f"multiple multi-value filters with {combinations} combinations "
                "isn't supported, using only the first values"
            )
            return [None]
        keys = [key for key, _ in dimensions]
        return [
            dict(zip(keys, combo, strict=True))
            for combo in itertools.product(*[values for _, values in dimensions])
        ]

    def _search_params(
        self, overrides: dict[str, str | int] | None = None
    ) -> dict[str, str | int]:
        overrides = overrides or {}
        params = search_params | {"keyword": self.scraper_input.search_term or ""}
        place = (self.scraper_input.location or "").split(",")[0].strip().lower()
        if place in locations:
            params["location"] = locations[place]
        elif place and place != "bangladesh":
            self.warn(
                f"location '{self.scraper_input.location}' not found, "
                "searching all of Bangladesh"
            )
        if hours_old := self.scraper_input.hours_old:
            params["postedWithin"] = math.ceil(hours_old / 24) + 1
        job_type = self.scraper_input.job_type
        if job_type in job_type_codes:
            params["jobNature"] = job_type_codes[job_type]
        elif job_type:
            self.warn(f"job_type {job_type.value} isn't supported, ignoring it")
        # The workplace id only narrows (1 = Home+hybrid, 2 = Office+
        # hybrid, probed round 10); _process_job exact-filters on the
        # returned WorkPlace label, which covers hybrid and every mode
        # combination. When no single id covers the requested modes
        # (remote+on-site), no id is sent and the label filter alone
        # applies (later pages backfill).
        modes = self.scraper_input.effective_work_modes()
        if modes:
            mode_set = set(modes)
            if mode_set <= {WorkMode.REMOTE, WorkMode.HYBRID}:
                params["workplace"] = workplace_codes[WorkMode.REMOTE]
            elif mode_set <= {WorkMode.ON_SITE, WorkMode.HYBRID}:
                params["workplace"] = workplace_codes[WorkMode.ON_SITE]
        if self.scraper_input.company_names:
            # No company parameter exists on GetJobSearch (probed round
            # 10: companyName/company/employerName/companyId all return
            # baseline totals); names post-filter on the returned
            # companyName in _process_job.
            self.warn("company_names is post-filtered on exact company name")
        # jobLevel takes one value; an invalid value returns zero jobs
        # (probed), so only mapped levels are ever sent.
        if seniority := self.scraper_input.seniority:
            if len(seniority) > 1:
                self.warn(
                    "seniority with multiple values isn't supported, using only the first"
                )
            level = seniority[0]
            if level is Seniority.NO_EXPERIENCE:
                params["isFresher"] = "true"
            else:
                params["jobLevel"] = job_level_codes[level]
        # Wire names from BDJobs' own Angular client (probed 2026-12-12):
        # category/industry take ONE id (comma lists and repeats are
        # ignored or keep only the first); Salary/experience are
        # "min/max" pairs (monthly BDT / years) and an open-ended pair
        # errors, hence the 0 and 300000/30 defaults. Legacy names
        # (fcatId, catId, salaryMin, ...) remaining ignored are probed in
        # docs/advanced-filters/sites/bdjobs.md. Salary matching includes
        # undisclosed-pay jobs, like Naukri's bands.
        if (classification_ids := self.scraper_input.classification_ids) and (
            "category" not in overrides
        ):
            if len(classification_ids) > 1:
                self.warn(
                    "classification_ids with multiple values isn't supported, using only the first"
                )
            params["category"] = classification_ids[0]
        if (industry_ids := self.scraper_input.industry_ids) and (
            "industry" not in overrides
        ):
            if len(industry_ids) > 1:
                self.warn(
                    "industry_ids with multiple values isn't supported, using only the first"
                )
            params["industry"] = industry_ids[0]
        if (
            self.scraper_input.salary_min is not None
            or self.scraper_input.salary_max is not None
        ):
            salary_min = (
                int(self.scraper_input.salary_min / 12)
                if self.scraper_input.salary_min is not None
                else 0
            )
            salary_max = (
                int(self.scraper_input.salary_max / 12)
                if self.scraper_input.salary_max is not None
                else 300_000
            )
            params["Salary"] = f"{salary_min}/{salary_max}"
        if (
            self.scraper_input.experience_min is not None
            or self.scraper_input.experience_max is not None
        ):
            params["experience"] = (
                f"{self.scraper_input.experience_min or 0}/"
                f"{self.scraper_input.experience_max or 30}"
            )
        if (deadline := self.scraper_input.deadline_within_days) is not None:
            # Days until the application deadline (probed: deadlineDB of
            # returned jobs falls within the window).
            params["deadline"] = deadline
        # org takes one numeric id (see constant.py for the mapping and
        # its evidence); several types warn + first wins, like category.
        if (organization_types := self.scraper_input.organization_types) and (
            "org" not in overrides
        ):
            if len(organization_types) > 1:
                self.warn(
                    "organization_types with multiple values isn't supported, using only the first"
                )
            params["org"] = organization_type_codes[organization_types[0]]
        # gender takes one M/F value (see constant.py); both values
        # fan out via _filter_variants when gender is the only
        # multi-value dimension.
        if (gender := self.scraper_input.gender) and "gender" not in overrides:
            if len(gender) > 1:
                self.warn(
                    "gender with multiple values isn't supported, using only the first"
                )
            params["gender"] = gender_codes[gender[0]]
        for name in (
            "department_ids",
            "company_ids",
            "company_sizes",
            "sort_by",
            "under_10_applicants",
        ):
            if getattr(self.scraper_input, name):
                self.warn(f"{name} isn't supported, ignoring it")
        if self.scraper_input.easy_apply:
            self.warn("easy_apply isn't supported, ignoring it")
        params.update(overrides)
        return params

    def _process_job(self, raw: dict[str, object]) -> JobPost | None:
        job = Job.model_validate(raw)
        posted = datetime.fromisoformat(job.publishDate.replace("Z", "+00:00"))
        if too_old(posted.timestamp(), self.scraper_input.hours_old):
            return None
        # Exact work-mode filtering on the returned WorkPlace label:
        # the native workplace id includes hybrid jobs under both 1
        # and 2, so known-mode mismatches are dropped here (unknown
        # labels kept, later pages backfill). Same for education
        # (eduRec text) and company_names (exact companyName match).
        mode = _workplace_mode(job.WorkPlace)
        is_remote = mode is WorkMode.REMOTE
        modes = self.scraper_input.effective_work_modes()
        if mode is not None and modes and mode not in modes:
            return None
        if (
            self.scraper_input.education
            and _education_text_matches(job.eduRec, self.scraper_input.education)
            is False
        ):
            return None
        if self.scraper_input.company_names and not _company_name_matches(
            job.companyName, self.scraper_input.company_names
        ):
            return None

        job_id = job.Jobid
        fetch = self.scraper_input.fetch_description
        details = self._fetch_details(job_id) if fetch else {}

        city = (job.location or "").replace("Anywhere in Bangladesh", "").strip(", ")
        return JobPost(
            id=f"bd-{job_id}",
            title=job.jobTitle,
            company=job.companyName,
            location=Location(city=city or None, country="Bangladesh"),
            job_url=f"{self.base_url}/h/details/{job_id}",
            date_posted=posted.date(),
            job_type=self._parse_job_type(job.JobType),
            is_remote=is_remote,
            work_from_home_type=_WORKPLACE_LABELS.get(mode) if mode else None,
            **self._parse_salary(job.Salary).model_dump(),
            company_logo=job.logoUrl or None,
            vacancy_count=job.Vacancies,
            experience_range=job.experience if job.experience != "NA" else None,
        ).model_copy(update=details)

    @staticmethod
    def _parse_job_type(text: str) -> list[JobType] | None:
        labels = text.split(",")
        return [job_type_labels[t] for t in labels if t in job_type_labels] or None

    @staticmethod
    def _parse_salary(text: str) -> Compensation:
        match = re.fullmatch(r"Tk\. (\d+)(?: - (\d+))? \(Monthly\)", text)
        if not match:
            return Compensation()
        low, high = match.groups()
        return Compensation(
            interval=CompensationInterval.MONTHLY,
            min_amount=float(low),
            max_amount=float(high or low),
            currency="BDT",
        )

    def _fetch_details(self, job_id: str) -> dict[str, object]:
        try:
            response = self.session.get(
                self.details_url,
                params={"jobId": job_id, "ln": "1", "IsCorporate": "false"},
            )
            check_status(response)
            result = JobDetails.model_validate(response.json())
            if not result.data:
                self.warn(f"job {job_id}: {result.message}")
                return {}
            details = result.data[0]
            fields = description_fields(
                "".join(
                    f"<h4>{heading}</h4>{getattr(details, field)}"
                    for heading, field in description_sections
                    if getattr(details, field)
                ),
                self.scraper_input.description_format,
            )
            skills = details.SkillsRequired
            company_id = details.CompanyID
            company_url = None
            if company_id != "0" and not details.HaveAliasName:
                company_url = f"{self.base_url}/h/company-insight/{company_id}"
            website = details.CompanyWeb.strip()
            if " " in website:
                website = ""
            elif website and not website.startswith("http"):
                website = f"https://{website}"
            apply_link = re.search(r"href='([^']+)", details.ApplyURL)
            apply_url = apply_link.group(1) if apply_link else None
            host = urlparse(apply_url or "").hostname or ""
            if host == "bdjobs.com" or host.endswith(".bdjobs.com"):
                apply_url = None
            return {
                **fields,
                "skills": skills.split(", ") if skills else None,
                "job_url_direct": apply_url,
                "company_url": company_url,
                "company_url_direct": website or None,
                "company_addresses": details.CompanyAddress or None,
                "company_description": details.CompanyBusiness or None,
            }
        except Exception as e:
            self.warn(f"job {job_id}: {e}")
            return {}

    def fetch_job(self, job_id: str) -> JobPost | None:
        """One job by id (with or without bd- prefix) via the details
        gateway. Title/company come from the raw payload ("CompnayName"
        is BDJobs' own misspelling there); description fields come
        from _fetch_details (a second gateway call, as in scrape)."""
        raw_id = job_id[3:] if job_id.startswith("bd-") else job_id
        if not raw_id.isdigit():
            self.warn(f"job '{job_id}' not found")
            return None
        self.session = create_session(
            RequestsRotating(self.scraper_input.proxies), self.scraper_input
        )
        try:
            response = self.session.get(
                self.details_url,
                params={"jobId": raw_id, "ln": "1", "IsCorporate": "false"},
            )
            check_status(response)
            data = (response.json().get("data") or [{}])[0]
        except Exception as e:
            self.warn(f"job '{job_id}': {e}")
            return None
        title = data.get("JobTitle") or ""
        if not title:
            self.warn(f"job '{job_id}' not found")
            return None
        try:
            posted = date.fromisoformat(str(data.get("PostedOn") or "")[:10])
        except ValueError:
            posted = None
        fields = self._fetch_details(raw_id)
        return JobPost(
            id=f"bd-{raw_id}",
            title=str(title),
            company=data.get("CompnayName") or data.get("CompanyName"),
            location=Location(country="Bangladesh"),
            job_url=f"{self.base_url}/h/details/{raw_id}",
            date_posted=posted,
        ).model_copy(update=fields)
