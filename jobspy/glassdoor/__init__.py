from __future__ import annotations

import itertools
import math
import re
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from curl_cffi.requests import Response

from jobspy.glassdoor.constant import (
    details_alias,
    details_per_request,
    domains,
    headers,
    job_type_codes,
    jobs_per_page,
    location_types,
    pay_intervals,
    search_query,
    seniority_codes,
)
from jobspy.glassdoor.model import (
    Header,
    JobListings,
    JobView,
    Listing,
    Place,
)
from jobspy.model import (
    Compensation,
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
    get_enum_from_job_type,
)


def _normalize_company(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def _exclude_remote_tagged(jobs: list[JobPost]) -> list[JobPost]:
    """Drop jobs Glassdoor tagged remote; untagged jobs are kept.

    Glassdoor records no hybrid/on-site tag (probed 2026-12-12 round 8:
    hybrid-titled jobs carry neither remoteWorkTypes nor any
    remote/hybrid extracted attribute), so on-site filtering can only
    remove known-remote rows.
    """
    return [job for job in jobs if not job.is_remote]


def _education_label(view: dict[str, object]) -> str | None:
    """Detail view -> education label text ("Bachelor's degree"), if any."""
    header = view.get("header") or {}
    attribute = (
        header.get("indeedJobAttribute") or {} if isinstance(header, dict) else {}
    )
    labels = attribute.get("educationLabel") or []
    if isinstance(labels, list) and labels and str(labels[0]).strip():
        return str(labels[0]).strip()
    return None


# Education levels (unified field values) -> label substrings, probed on
# live detail views ("Bachelor's degree" is the common label shape).
_EDUCATION_PHRASES = {
    "high_school": ("high school",),
    "associate": ("associate",),
    "bachelor": ("bachelor",),
    "master": ("master",),
    "doctoral": ("doctor", "phd", "ph.d"),
}


def _education_matches(label: str, levels: list[str]) -> bool:
    lowered = label.lower()
    return any(
        phrase in lowered for level in levels for phrase in _EDUCATION_PHRASES[level]
    )


def _experience_range(view: dict[str, object]) -> str | None:
    """Detail view -> "N+" experience range from yearsOfExperienceLabel.

    The label is a single minimum-years number as text ("1", "2", "5";
    probed on live detail views) or empty when Glassdoor extracted none.
    """
    header = view.get("header") or {}
    attribute = (
        header.get("indeedJobAttribute") or {} if isinstance(header, dict) else {}
    )
    labels = attribute.get("yearsOfExperienceLabel") or []
    if isinstance(labels, list) and labels and str(labels[0]).strip().isdigit():
        return f"{labels[0]}+"
    return None


class Glassdoor(Scraper):
    def scrape(self, scraper_input: ScraperInput) -> list[JobPost]:
        self.scraper_input = scraper_input
        country = scraper_input.country_indeed
        if country not in domains:
            self.warn(f"country_indeed {country.value} isn't supported, skipping it")
            return []
        try:
            self.base_url = f"https://{domains[country]}"
            self.session = create_session(
                TLSRotating(scraper_input.proxies), scraper_input, headers
            )
            variants = self._filter_variants()
            fanout_count = len(variants)
            # Deep-pagination splits (round 14): Glassdoor stops paging
            # after ~30 pages; when still short, partition by employer
            # size band (each a fresh search). Only with no size filter.
            if not scraper_input.company_sizes:
                variants = variants + [{"employerSizes": band} for band in range(1, 6)]
            variant_index = 0
            # Per-variant cumulative quota: fan-out variants each fill
            # an equal share (later variants backfill shortfalls), so
            # multi-value searches return a mix instead of only the
            # first variant's results; deep variants fill the rest.
            variant_target = math.ceil(scraper_input.results_wanted / fanout_count)
            variables = self._search_variables(variants[0])
        except Exception as e:
            self.fail(str(e))
            return []
        if variables is None:
            return []

        job_list: list[JobPost] = []
        seen: set[int | None] = set()
        page, skip = 1, scraper_input.offset
        cursor: str | None = None

        while len(job_list) < scraper_input.results_wanted:
            self.log.info(f"search page: {page}")
            try:
                response = self._graph(
                    "JobSearchResultsQuery",
                    search_query,
                    {**variables, "pageNumber": page, "pageCursor": cursor},
                )
                check_status(response)
                answer = response.json()[0]
                result = (answer.get("data") or {}).get("jobListings")
                if not result:
                    raise ValueError(f"API error: {answer.get('errors')}")
                job_listings = JobListings.model_validate(result)
                listings = job_listings.jobListings or []
                cursors = job_listings.paginationCursors or []
                cursor = {c.pageNumber: c.cursor for c in cursors}.get(page + 1)
            except Exception as e:
                self.fail(str(e))
                break

            seen_before = len(seen)
            page_jobs: list[JobPost] = []
            for listing in listings:
                try:
                    entry = Listing.model_validate(listing)
                    job, job_id = entry.jobview, entry.listingId
                    if job_id in seen:
                        continue
                    seen.add(job_id)
                    if skip:
                        skip -= 1
                        continue
                    job_post = self._process_job(job)
                except Exception as e:
                    self.log.warning(f"skipping job: {e}")
                    continue
                if job_post:
                    page_jobs.append(job_post)
                    if len(job_list) + len(page_jobs) >= variant_target:
                        break

            # Details are also fetched when an experience or education
            # filter is set: Glassdoor only exposes those on the detail
            # view (indeedJobAttribute labels, probed). Experience then
            # goes through the generic post-filter like any board's range;
            # education has no JobPost field, so it is filtered here on
            # the label text (unknown labels are kept, like everywhere).
            if (
                scraper_input.fetch_description
                or scraper_input.experience_min is not None
                or scraper_input.experience_max is not None
                or scraper_input.education
            ) and page_jobs:
                details, education_labels = self._fetch_details(
                    [job.id for job in page_jobs if job.id]
                )
                page_jobs = [
                    job.model_copy(update=details[job.id] if job.id in details else {})
                    for job in page_jobs
                ]
                if scraper_input.education:
                    page_jobs = [
                        job
                        for job in page_jobs
                        if job.id not in education_labels
                        or _education_matches(
                            education_labels[job.id], scraper_input.education
                        )
                    ]
            # On-site has no native parameter (see _filters): drop the
            # rows Glassdoor tagged work-from-home; untagged rows (which
            # include hybrid jobs, indistinguishable here) are kept and
            # later pages backfill the count.
            if scraper_input.effective_work_modes() == [WorkMode.ON_SITE]:
                page_jobs = _exclude_remote_tagged(page_jobs)
            job_list += page_jobs

            if (
                len(job_list) >= variant_target
                or not cursor
                or len(seen) == seen_before
            ):
                # This variant is exhausted (or reached its quota
                # share): advance to the next fan-out variant
                # (multi-value dimensions, round 13) or finish.
                variant_index += 1
                if variant_index >= len(variants):
                    break
                try:
                    variables = self._search_variables(variants[variant_index])
                except Exception as e:
                    self.fail(str(e))
                    break
                if variables is None:
                    break
                variant_target = (
                    math.ceil(
                        scraper_input.results_wanted
                        * (variant_index + 1)
                        / fanout_count
                    )
                    if variant_index < fanout_count
                    else scraper_input.results_wanted
                )
                page, cursor = 1, None
                continue
            page += 1

        return job_list

    def fetch_job(self, job_id: str) -> JobPost | None:
        """One job by listing id (with or without the gd- prefix).

        Uses the same jobView selection as search plus description,
        warmed up with the location-autocomplete call cold sessions
        need before /graph answers (probed round 14).
        """
        raw_id = job_id[3:] if job_id.startswith("gd-") else job_id
        if not raw_id.isdigit():
            self.warn(f"job '{job_id}' not found")
            return None
        country = self.scraper_input.country_indeed
        if country not in domains:
            self.warn(f"country_indeed {country.value} isn't supported, skipping it")
            return None
        self.base_url = f"https://{domains[country]}"
        self.session = create_session(
            TLSRotating(self.scraper_input.proxies), self.scraper_input, headers
        )
        try:
            self.session.get(
                f"{self.base_url}/autocomplete/location"
                "?locationTypeFilters=CITY,STATE,COUNTRY&caller=jobs&term="
            )
            query = """query JobDetailQuery($jl: Long!) {
              jobView(listingId: $jl, contextHolder: {queryString: "q", pageTypeEnum: SERP}) {
                header { locationName locationType payCurrency payPeriod
                  payPeriodAdjustedPay { p10 p90 } adOrderSponsorshipLevel ageInDays
                  employer { id } employerNameFromSearch jobTypeKeys rating
                  remoteWorkTypes salarySource }
                job { jobTitleText listingId description }
                overview { headquarters overview { description }
                  primaryIndustry { industryName } revenue size squareLogoUrl website }
                map { country }
              }
            }"""
            response = self._graph("JobDetailQuery", query, {"jl": int(raw_id)})
            check_status(response)
            answer = response.json()[0]
            view = (answer.get("data") or {}).get("jobView")
            if not view:
                self.warn(f"job '{job_id}' not found")
                return None
            post = self._process_job(view)
            if post is None:
                self.warn(f"job '{job_id}' not found")
                return None
        except Exception as e:
            self.warn(f"job '{job_id}': {e}")
            return None
        details, _ = self._fetch_details([f"gd-{raw_id}"])
        return post.model_copy(update=details.get(f"gd-{raw_id}", {}))

    def _graph(
        self, operation: str, query: str, variables: dict[str, object]
    ) -> Response:
        return self.session.post(
            f"{self.base_url}/graph",
            json=[{"operationName": operation, "variables": variables, "query": query}],
        )

    def _filter_variants(self) -> list[dict[str, str | int] | None]:
        """Single-value overrides for multi-value fan-out searches.

        Glassdoor honours one value per filter (probed: comma/repeat
        keep first/last), so multi-value dimensions fan out into one
        paginated search per combination (cartesian product, capped
        at 12; the split-search technique production scrapers use),
        merged deduped by scrape(). Beyond the cap we fall back to
        [None] (first-value behaviour with a warning).
        """
        dimensions: list[tuple[str, Sequence[str | int]]] = []
        unresolved: list[str] = []
        if seniority := self.scraper_input.seniority:
            codes = list(dict.fromkeys(seniority_codes[level] for level in seniority))
            if len(codes) > 1:
                dimensions.append(("seniorityType", codes))
        if industry_ids := self.scraper_input.industry_ids:
            if len(industry_ids) > 1:
                dimensions.append(("industryNId", list(industry_ids)))
        if department_ids := self.scraper_input.department_ids:
            if len(department_ids) > 1:
                dimensions.append(("sgocId", list(department_ids)))
        if company_sizes := self.scraper_input.company_sizes:
            if len(company_sizes) > 1:
                dimensions.append(("employerSizes", list(company_sizes)))
        employer_ids = list(self.scraper_input.company_ids or [])
        if self.scraper_input.company_names and not employer_ids:
            for company_name in self.scraper_input.company_names:
                if (resolved := self._resolve_employer_id(company_name)) is not None:
                    employer_ids.append(resolved)
                else:
                    unresolved.append(company_name)
        if len(employer_ids) > 1:
            dimensions.append(("employerId", employer_ids))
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
        if any(key == "employerId" for key, _ in dimensions):
            for company_name in unresolved:
                self.warn(f"company '{company_name}' not resolved, ignoring it")
        keys = [key for key, _ in dimensions]
        return [
            dict(zip(keys, combo, strict=True))
            for combo in itertools.product(*[values for _, values in dimensions])
        ]

    def _search_variables(
        self, overrides: dict[str, str | int] | None = None
    ) -> dict[str, object] | None:
        """The search's variables, or None when the location isn't found."""
        variables: dict[str, object] = {
            "keyword": self.scraper_input.search_term,
            "numJobsToShow": jobs_per_page,
            "filterParams": self._filters(overrides),
        }
        location = self.scraper_input.location or ""
        place = self._place(location)
        if not location:
            return variables
        city, *parts = [part.strip() for part in location.split(",")]
        if not place and parts:
            names = [name for part in parts if (name := self._region(part))]
            if len(names) == len(parts):
                place = self._place(", ".join([city, *names]))
        if not place:
            self.fail(f"location '{location}' not found")
            return None
        location_id = place.locationId
        location_type = location_types[place.locationType]
        return {
            **variables,
            "locationId": location_id,
            "locationType": location_type,
            "parameterUrlInput": f"IL.0,12_I{location_type}{location_id}",
        }

    def _resolve_employer_id(self, name: str) -> str | None:
        """Company name -> employer id via Glassdoor's own autocomplete.

        A suggestion wins only on an exact normalized match against its
        shortName, name or label — guessing the first suggestion would
        silently filter to the wrong employer. Memoized per instance;
        failures resolve to None.
        """
        cache: dict[str, str | None] = getattr(self, "_employer_ids", {})
        self._employer_ids = cache
        key = _normalize_company(name)
        if key in cache:
            return cache[key]
        resolved: str | None = None
        session = getattr(self, "session", None)
        if session is not None:
            try:
                base_url = getattr(self, "base_url", "https://www.glassdoor.com")
                response = session.get(
                    f"{base_url}/autocomplete/employers?term={quote(name)}"
                )
                suggestions = response.json()
            except Exception:
                suggestions = []
            if isinstance(suggestions, list):
                for wanted in ("shortName", "name", "label"):
                    for entry in suggestions:
                        if not isinstance(entry, dict) or entry.get("id") is None:
                            continue
                        if _normalize_company(str(entry.get(wanted) or "")) == key:
                            resolved = str(entry["id"])
                            break
                    if resolved is not None:
                        break
        cache[key] = resolved
        return resolved

    def _place(self, term: str) -> Place | None:
        response = self.session.get(
            f"{self.base_url}/autocomplete/location"
            "?locationTypeFilters=CITY,STATE,COUNTRY&caller=jobs"
            f"&term={quote(term)}"
        )
        check_status(response)
        places = response.json()
        return Place.model_validate(places[0]) if places else None

    def _region(self, term: str) -> str | None:
        place = self._place(term)
        if not place:
            return None
        return place.stateName if place.locationType == "C" else place.label

    def _filters(
        self, overrides: dict[str, str | int] | None = None
    ) -> list[dict[str, str]]:
        # overrides carry one fan-out variant's single-value dimension
        # (see _filter_variants); guarded blocks below skip their
        # first-value warnings when their key is overridden.
        overrides = overrides or {}
        filters: dict[str, str | int | float] = {}
        if self.scraper_input.location and self.scraper_input.distance is not None:
            filters["radius"] = self.scraper_input.distance
        if hours_old := self.scraper_input.hours_old:
            filters["fromAge"] = math.ceil(hours_old / 24)
        job_type = self.scraper_input.job_type
        if job_type in job_type_codes:
            filters["jobType"] = job_type_codes[job_type]
        elif job_type:
            self.warn(f"job_type {job_type.value} isn't supported, ignoring it")
        # Only remote (1) is a verified remoteWorkType value. Round-8
        # distributional probes (2026-12-12): 0 returned the baseline id
        # set unchanged (30/30 overlap) and 2/3/5 returned the identical
        # all-WORK_FROM_HOME set as 1, so no native hybrid/on-site
        # selection exists (the production omkarcloud scraper likewise
        # only ever sends remoteWorkType=1). On-site therefore drops
        # WORK_FROM_HOME-tagged rows in scrape() instead; hybrid has no
        # tag anywhere (search rows or detail attributes, probed) and
        # warns.
        modes = self.scraper_input.effective_work_modes()
        if modes == [WorkMode.REMOTE]:
            filters["remoteWorkType"] = 1
        elif modes == [WorkMode.ON_SITE]:
            self.warn(
                "work_mode on_site is post-filtered: Glassdoor tags only "
                "work-from-home jobs, so tagged-remote jobs are dropped "
                "and hybrid jobs (untagged) are kept"
            )
        elif modes:
            self.warn("work_mode isn't supported, ignoring it")
        # Verified live 2026-12-12 (see docs/advanced-filters/sites/glassdoor.md):
        # minSalary keeps jobs whose pay range reaches the amount (estimates
        # included), maxSalary keeps jobs whose range starts at/below it,
        # minRating keeps employers rated at least that, employerId restricts
        # to one employer. Absurd values (999999999 / rating 4.9 / id 9079)
        # returned only matching jobs; lookalike keys (salaryMin, salaryMax,
        # companyRating, companyId-as-primary) returned unfiltered results.
        if self.scraper_input.salary_min is not None:
            filters["minSalary"] = int(self.scraper_input.salary_min)
        if self.scraper_input.salary_max is not None:
            filters["maxSalary"] = int(self.scraper_input.salary_max)
        if (rating := self.scraper_input.min_company_rating) is not None:
            filters["minRating"] = int(rating) if float(rating).is_integer() else rating
        # company_ids, and company_names resolved through Glassdoor's
        # employer autocomplete (the endpoint omkarcloud's scraper uses),
        # both feed employerId, which honours one id: extra entries
        # (comma lists or repeats) silently keep only the last (probed).
        employer_ids = list(self.scraper_input.company_ids or [])
        if self.scraper_input.company_names:
            if employer_ids:
                self.warn("company_names isn't supported with company_ids, ignoring it")
            else:
                for company_name in self.scraper_input.company_names:
                    if (
                        resolved := self._resolve_employer_id(company_name)
                    ) is not None:
                        employer_ids.append(resolved)
                    elif "employerId" not in overrides:
                        self.warn(f"company '{company_name}' not resolved, ignoring it")
        if employer_ids and "employerId" not in overrides:
            if len(employer_ids) > 1:
                source = (
                    "company_names"
                    if self.scraper_input.company_names
                    and not self.scraper_input.company_ids
                    else "company_ids"
                )
                self.warn(
                    f"{source} with multiple values isn't supported, using only the first"
                )
            filters["employerId"] = employer_ids[0]
        # seniorityType is the verified key (see constant.py); like
        # employerId it takes one value, so extra levels warn + first wins.
        if (seniority := self.scraper_input.seniority) and (
            "seniorityType" not in overrides
        ):
            if len(seniority) > 1:
                self.warn(
                    "seniority with multiple values isn't supported, using only the first"
                )
            filters["seniorityType"] = seniority_codes[seniority[0]]
        # Sector/industry, job-function and employer-size keys (found via
        # community scrapers, probed live 2026-12-12): industryNId takes a
        # SECTOR id (10013 = Information Technology; returned jobs all had
        # that sector's industries), sgocId a job-function id (1007 =
        # Engineering; an absurd id returns zero jobs), employerSizes a
        # band 1-5 (1 = 1-200 ... 5 = 5001+; returned sizes all in band).
        # Lookalikes (industryType, companySize, jobFunction, department)
        # returned unfiltered results. Each takes one value; extras warn.
        if (industry_ids := self.scraper_input.industry_ids) and (
            "industryNId" not in overrides
        ):
            if len(industry_ids) > 1:
                self.warn(
                    "industry_ids with multiple values isn't supported, using only the first"
                )
            filters["industryNId"] = industry_ids[0]
        if (department_ids := self.scraper_input.department_ids) and (
            "sgocId" not in overrides
        ):
            if len(department_ids) > 1:
                self.warn(
                    "department_ids with multiple values isn't supported, using only the first"
                )
            filters["sgocId"] = department_ids[0]
        if (company_sizes := self.scraper_input.company_sizes) and (
            "employerSizes" not in overrides
        ):
            if len(company_sizes) > 1:
                self.warn(
                    "company_sizes with multiple values isn't supported, using only the first"
                )
            filters["employerSizes"] = company_sizes[0]
        # experience_min/max need no warning: they are post-filtered from
        # the detail view's years label (fetched in scrape() when set).
        # sortBy=date_desc is honoured (probed 2026-12-12 round 7: first
        # page ages collapse to newest-first); date_asc and relevance
        # returned baseline-identical order, so date_asc warns instead
        # of pretending to sort oldest-first.
        if self.scraper_input.sort_by == "date_desc":
            filters["sortBy"] = "date_desc"
        elif self.scraper_input.sort_by == "date_asc":
            self.warn("sort_by date_asc isn't supported, ignoring it")
        for name in (
            "classification_ids",
            "deadline_within_days",
            "organization_types",
            "gender",
            "under_10_applicants",
        ):
            if getattr(self.scraper_input, name):
                self.warn(f"{name} isn't supported, ignoring it")
        if self.scraper_input.easy_apply:
            filters["applicationType"] = 1
        filters.update(overrides)
        return [
            {"filterKey": key, "values": str(value)} for key, value in filters.items()
        ]

    def _process_job(self, raw: dict[str, object]) -> JobPost | None:
        job = JobView.model_validate(raw)
        header = job.header
        age = header.ageInDays
        hours_old = self.scraper_input.hours_old
        if hours_old and age >= math.ceil(hours_old / 24):
            return None

        job_id = job.listingId
        company_id = header.id
        company = job.overview
        website = company.website
        if website and not website.startswith("http"):
            website = f"https://{website}"
        job_types = [
            job_type
            for key in header.jobTypeKeys or []
            if (job_type := get_enum_from_job_type(key.rpartition(".")[2]))
        ]
        return JobPost(
            id=f"gd-{job_id}",
            title=job.jobTitleText,
            company=header.employerNameFromSearch,
            company_url=(
                f"{self.base_url}/Overview/W-EI_IE{company_id}.htm"
                if company_id
                else None
            ),
            company_logo=company.squareLogoUrl,
            location=self._parse_location(header, job.country),
            job_url=f"{self.base_url}/job-listing/j?jl={job_id}",
            date_posted=datetime.now(timezone.utc).date() - timedelta(days=age),
            job_type=job_types or None,
            is_remote="WORK_FROM_HOME" in (header.remoteWorkTypes or [])
            or header.locationName == "Remote",
            **self._parse_salary(header).model_dump(),
            salary_source="estimated" if header.salarySource == "ESTIMATED" else None,
            listing_type=header.adOrderSponsorshipLevel.lower(),
            company_rating=header.rating or None,
            company_industry=company.industryName,
            company_url_direct=website or None,
            company_addresses=company.headquarters,
            company_num_employees=company.size,
            company_revenue=company.revenue,
            company_description=company.description,
        )

    @staticmethod
    def _parse_salary(header: Header) -> Compensation:
        pay = header.payPeriodAdjustedPay
        if not pay:
            return Compensation()
        return Compensation(
            interval=pay_intervals.get(header.payPeriod or ""),
            min_amount=round(pay.p10, 2),
            max_amount=round(pay.p90, 2),
            currency=header.payCurrency,
        )

    @staticmethod
    def _parse_location(header: Header, country: str | None) -> Location | None:
        """locationName is a city ("Chicago, IL", "Paris"), a state ("Oregon"), a country or "Remote"."""
        name, kind = header.locationName, header.locationType
        if not name or name == "Remote":
            return None
        if kind == "N":
            return Location(country=country or name)
        if kind == "S":
            return Location(state=name, country=country)
        city, *rest = name.split(", ")
        return Location(city=city, state=rest[-1] if rest else None, country=country)

    def _fetch_details(
        self, job_ids: list[str]
    ) -> tuple[dict[str, dict[str, object]], dict[str, str]]:
        """Description fields and education labels by job id, 25 jobs a request."""
        details: dict[str, dict[str, object]] = {}
        education_labels: dict[str, str] = {}
        try:
            for start in range(0, len(job_ids), details_per_request):
                aliases = "".join(
                    details_alias % (job_id[3:], job_id[3:])
                    for job_id in job_ids[start : start + details_per_request]
                )
                response = self._graph(
                    "JobDetails", f"query JobDetails {{{aliases}}}", {}
                )
                check_status(response)
                for alias, view in response.json()[0]["data"].items():
                    if view:
                        fields = description_fields(
                            view["job"]["description"],
                            self.scraper_input.description_format,
                        )
                        if (experience_range := _experience_range(view)) is not None:
                            fields["experience_range"] = experience_range
                        # skillsLabel populates JobPost.skills (probed
                        # round 14: labels like "C#", "System design");
                        # the SUID list alongside it is not used.
                        header = view.get("header") or {}
                        attribute = (
                            header.get("indeedJobAttribute") or {}
                            if isinstance(header, dict)
                            else {}
                        )
                        skill_labels = attribute.get("skillsLabel") or []
                        if isinstance(skill_labels, list) and skill_labels:
                            fields["skills"] = [str(s) for s in skill_labels]
                        details[f"gd-{alias[1:]}"] = fields
                        if (label := _education_label(view)) is not None:
                            education_labels[f"gd-{alias[1:]}"] = label
        except Exception as e:
            self.warn(f"job details: {e}")
        return details, education_labels
