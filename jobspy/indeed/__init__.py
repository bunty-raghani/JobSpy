from __future__ import annotations

import json
import re
import time
from urllib.parse import urlsplit

from jobspy.indeed.constant import (
    countries,
    country_codes,
    default_distance,
    education_codes,
    full_time_is_permanent_in,
    headers,
    hybrid_key,
    job_search_query,
    job_type_codes,
    jobs_per_page,
    languages,
    occupation_partition_keys,
    permanent_key,
    remote_key,
    seniority_codes,
    subdomains,
)
from jobspy.indeed.model import Employer, Job, JobSearch
from jobspy.indeed.util import (
    employer_key_from_autocomplete,
    get_compensation,
    get_job_type,
    is_job_remote,
)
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
    RequestsRotating,
    TLSRotating,
    check_status,
    create_session,
    description_fields,
    ldjson_fields,
    ldjson_jobposting,
    utc_date,
)

# jobData-by-keys query (OmkarCloud's IndeedJobData shape, probed
# round 15): field selections mirror job_search_query so the search
# Job model validates the detail payload unchanged.
_JOB_DATA_QUERY = """
    query IndeedJobData($keys: [ID!]!) {
        jobData(jobKeys: $keys) {
            results {
                job {
                    key
                    title
                    sourceEmployerName
                    dateOnIndeed
                    datePublished
                    description { html text }
                    location { countryCode admin1Code city admin1Name postalCode formatted { short } }
                    compensation {
                        estimated { currencyCode baseSalary { unitOfWork range {
                            ... on Range { min max }
                            ... on AtLeast { min }
                            ... on AtMost { max }
                            ... on Exactly { value } } } }
                        baseSalary { unitOfWork range {
                            ... on Range { min max }
                            ... on AtLeast { min }
                            ... on AtMost { max }
                            ... on Exactly { value } } }
                        currencyCode
                    }
                    attributes { key label }
                    occupations { key label }
                    recruit { viewJobUrl detailedSalary workSchedule }
                    employer {
                        relativeCompanyPageUrl
                        name
                        ugcStats { ratings { overallRating { value count } } }
                        dossier {
                            employerDetails { addresses industry employeesLocalizedLabel revenueLocalizedLabel briefDescription ceoName }
                            images { squareLogoUrl }
                            links { corporateWebsite }
                        }
                    }
                }
            }
        }
    }
"""


class Indeed(Scraper):
    api_url = "https://apis.indeed.com/graphql"
    # Employer keys resolved from company_names in scrape() (see there).
    _employer_keys: list[str] = []

    def scrape(self, scraper_input: ScraperInput) -> list[JobPost]:
        self.scraper_input = scraper_input
        country_code = country_codes[scraper_input.country_indeed]
        domain = subdomains.get(scraper_input.country_indeed, country_code.lower())
        self.base_url = f"https://{domain}.indeed.com"
        language = languages.get(country_code, "en")
        self.session = create_session(
            RequestsRotating(scraper_input.proxies),
            scraper_input,
            headers
            | {
                "indeed-co": country_code,
                "indeed-locale": f"{language}-{country_code}",
            },
        )
        # Resolve company names to employer keys before building filters;
        # unresolved names warn instead of silently widening the search.
        self._employer_keys = []
        if scraper_input.company_names:
            for name in scraper_input.company_names:
                key = self._resolve_employer_key(name, country_code)
                if key:
                    self._employer_keys.append(key)
                else:
                    self.warn(f"company '{name}' not resolved, ignoring it")
        filters = self._build_filters()
        job_list: list[JobPost] = []
        seen: set[object] = set()
        skip = scraper_input.offset
        cursor = None
        page = 1
        deep_occupations: list[str] | None = None
        deep_index = 0
        deep_sectors = ["CS9YK", "PCZE9", "NKR5F"]
        deep_bands = ["0:60000", "60000:100000", "100000:150000", "150000:10000000"]

        while len(job_list) < scraper_input.results_wanted:
            self.log.info(f"search page: {page}")
            # Retry transient GraphQL failures before giving up
            # (round 14, as on BDJobs/LinkedIn).
            fetched = False
            for attempt in range(3):
                try:
                    response = self.session.post(
                        self.api_url,
                        json={"query": self._build_query(filters, cursor)},
                    )
                    check_status(response)
                    data = response.json()
                    search = (data.get("data") or {}).get("jobSearch")
                    if not search:
                        raise ValueError(f"API error: {data.get('errors')}")
                    job_search = JobSearch.model_validate(search)
                    jobs = {
                        result.job["key"]: result.job
                        for result in job_search.results
                        if result.job
                    }
                    new_jobs = [job for key, job in jobs.items() if key not in seen]
                    seen.update(jobs)
                    cursor = job_search.nextCursor
                    fetched = True
                    break
                except Exception as e:
                    if attempt == 2:
                        self.fail(str(e))
                    else:
                        time.sleep(2 * (attempt + 1))
            if not fetched:
                break

            for job in new_jobs[skip:]:
                try:
                    job_list.append(self._process_job(job))
                except Exception as e:
                    self.log.warning(f"skipping job: {e}")
                    continue
                if len(job_list) >= scraper_input.results_wanted:
                    break
            skip = max(skip - len(new_jobs), 0)

            if not new_jobs or not cursor:
                # Deep-pagination splits (rounds 14-15): cursors stop
                # after ~1,000 results; partition by top occupations,
                # then by documented sector SUIDs (each only when the
                # caller set no filter of that kind).
                if deep_occupations is None:
                    # Static tier-1 roots: the facets query's
                    # occupations facet returns empty for keyword
                    # searches (probed round 19), so partitions come
                    # from the official SUID reference list.
                    deep_occupations = list(occupation_partition_keys)
                if not self.scraper_input.classification_ids and deep_index < len(
                    deep_occupations
                ):
                    filters = self._build_filters(
                        {"occupations": deep_occupations[deep_index]}
                    )
                    deep_index += 1
                elif not self.scraper_input.industry_ids and deep_sectors:
                    filters = self._build_filters(
                        {"companySectors": deep_sectors.pop(0)}
                    )
                elif (
                    self.scraper_input.salary_min is None
                    and self.scraper_input.salary_max is None
                    and deep_bands
                ):
                    # Salary-band partitions are disjoint by disclosed
                    # base salary (probed round 15 counts per band).
                    filters = self._build_filters({"salary": deep_bands.pop(0)})
                else:
                    break
                cursor = None
                continue
            page += 1

        return job_list

    def fetch_job(self, job_id: str) -> JobPost | None:
        """One job by key (with or without in- prefix) or viewjob URL,
        from the public job page's JSON-LD JobPosting (probed round 14:
        indeedJobAttribute does not exist on Indeed's Job type, so
        skills stay description-based as in search)."""
        match = re.search(r"[?&]jk=([0-9a-f]+)", job_id)
        raw_id = match.group(1) if match else job_id.removeprefix("in-")
        if not re.fullmatch(r"[0-9a-f]+", raw_id):
            self.warn(f"job '{job_id}' not found")
            return None
        country = self.scraper_input.country_indeed
        country_code = country_codes[country]
        domain = subdomains.get(country, country_code.lower())
        self.base_url = f"https://{domain}.indeed.com"
        language = languages.get(country_code, "en")
        # Primary path (round 15): mobile GraphQL jobData by key — the
        # same backend search uses. Job pages are only a fallback:
        # they intermittently 403 and sometimes omit JSON-LD entirely.
        gql_session = create_session(
            RequestsRotating(self.scraper_input.proxies),
            self.scraper_input,
            headers
            | {
                "indeed-co": country_code,
                "indeed-locale": f"{language}-{country_code}",
            },
        )
        for attempt in range(3):
            try:
                gql_response = gql_session.post(
                    self.api_url,
                    json={
                        "operationName": "IndeedJobData",
                        "variables": {"keys": [raw_id]},
                        "query": _JOB_DATA_QUERY,
                    },
                )
                check_status(gql_response)
                results = (
                    (gql_response.json().get("data") or {}).get("jobData") or {}
                ).get("results") or []
                job = next(
                    (
                        r.get("job")
                        for r in results
                        if isinstance(r, dict) and r.get("job")
                    ),
                    None,
                )
                if job:
                    return self._process_job(job)
                break
            except Exception:
                if attempt == 2:
                    break
                time.sleep(2 * (attempt + 1))
        # Job pages 401 to plain requests and 403 with the GraphQL
        # session headers attached; a bare TLS-rotating browser
        # session passes (probed round 14).
        session = create_session(
            TLSRotating(self.scraper_input.proxies), self.scraper_input
        )
        url = f"{self.base_url}/viewjob?jk={raw_id}"
        # Job pages intermittently 403 under probing bursts; retry
        # the fetch a few times before giving up (round 15).
        posting = None
        for attempt in range(3):
            try:
                response = session.get(url, allow_redirects=True)
                check_status(response)
                posting = ldjson_jobposting(response.text)
                if posting and posting.get("title"):
                    break
                posting = None
            except Exception as e:
                if attempt == 2:
                    self.warn(f"job '{job_id}': {e}")
                    return None
                time.sleep(2 * (attempt + 1))
        if not posting or not posting.get("title"):
            self.warn(f"job '{job_id}' not found")
            return None
        fields = ldjson_fields(posting)
        description_html = fields.pop("description_html", None)
        return JobPost(
            id=f"in-{raw_id}",
            job_url=url,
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

    def _resolve_employer_key(self, name: str, country_code: str) -> str | None:
        """Company name -> indeedEmployerKey via Indeed's public autocomplete.

        The endpoint is the same one the search box uses; rows carry the
        employerKey and the /cmp/<slug> URL matched in
        employer_key_from_autocomplete. Best-effort: any failure returns
        None and the caller warns (the search itself must not fail).
        """
        try:
            params: dict[str, str | int] = {
                "query": name,
                "country": country_code,
                "language": "en",
                "count": 20,
            }
            response = self.session.get(
                "https://autocomplete.indeed.com/api/v0/suggestions/company",
                params=params,
                headers={"accept": "application/json"},
            )
            check_status(response)
            return employer_key_from_autocomplete(response.json(), name)
        except Exception as error:
            self.log.warning(f"company autocomplete for '{name}' failed: {error}")
            return None

    def _build_query(self, filters: str, cursor: str | None) -> str:
        search_term = self.scraper_input.search_term
        location = self.scraper_input.location
        distance = self.scraper_input.distance
        if distance is None:
            distance = default_distance
        return job_search_query.format(
            what=(
                f"what: {json.dumps(search_term, ensure_ascii=False)}"
                if search_term
                else ""
            ),
            location=(
                f"location: {{where: {json.dumps(location, ensure_ascii=False)}, radius: {distance}, radiusUnit: MILES}}"
                if location
                else ""
            ),
            limit=jobs_per_page,
            cursor=f'cursor: "{cursor}"' if cursor else "",
            filters=filters,
        )

    def _build_filters(self, overrides: dict[str, str] | None = None) -> str:
        overrides = overrides or {}

        def attribute(key: str, match: str = "") -> str:
            return f'{{ keyword: {{ field: "attributes", keys: ["{key}"]{match} }} }}'

        filters = []
        if self.scraper_input.hours_old:
            filters.append(
                f'{{ date: {{ field: "dateOnIndeed", start: "{self.scraper_input.hours_old}h" }} }}'
            )

        job_type = self.scraper_input.job_type
        keys = list(job_type_codes[job_type]) if job_type in job_type_codes else []
        if job_type and not keys:
            self.warn(f"job_type {job_type.value} isn't supported, ignoring it")
        if (
            job_type == JobType.FULL_TIME
            and self.scraper_input.country_indeed == full_time_is_permanent_in
        ):
            keys.append(permanent_key)
        if len(keys) > 1:
            any_key = ", ".join(attribute(key) for key in keys)
            filters.append(
                f"{{ composite: {{ filters: [{any_key}], operation: OR }} }}"
            )
        elif keys:
            filters.append(attribute(keys[0]))
        # Work-mode attribute filters (probed 2026-12-12): remote/hybrid are
        # attribute keys; on-site is the absence of both. A composite AND of
        # remote + MUST_NOT hybrid returned zero jobs when probed, so the
        # legacy remote clause stays as two top-level filters. Only single
        # modes and the remote|hybrid union are expressible; other mixes
        # (anything with on-site plus another mode) warn and are ignored.
        modes = self.scraper_input.effective_work_modes()
        if modes == [WorkMode.REMOTE]:
            filters.append(attribute(remote_key))
            filters.append(attribute(hybrid_key, ", match: MUST_NOT"))
        elif modes == [WorkMode.HYBRID]:
            filters.append(attribute(hybrid_key))
        elif modes == [WorkMode.ON_SITE]:
            filters.append(attribute(remote_key, ", match: MUST_NOT"))
            filters.append(attribute(hybrid_key, ", match: MUST_NOT"))
        elif set(modes) == {WorkMode.REMOTE, WorkMode.HYBRID}:
            filters.append(
                "{ composite: { filters: ["
                f"{attribute(remote_key)}, {attribute(hybrid_key)}"
                "], operation: OR } }"
            )
        elif modes:
            self.warn(
                "work_mode combination isn't supported, ignoring it "
                "(Indeed cannot express on-site mixed with another mode)"
            )
        # Seniority is an attribute code per level (see constant.py; the
        # web UI's "explvl" field is rejected by this endpoint and
        # glassdoor.seniorityKey is permission-gated, both probed).
        # Several levels OR together — one keyword filter with several
        # keys would AND them and match nothing.
        if seniority := self.scraper_input.seniority:
            if self.scraper_input.country_indeed != Country.USA:
                # Seniority attribute codes exist only in the US market's
                # index (probed round 12: GB/AU/IN return zero jobs with
                # them under any locale header, while the US market
                # matches regardless of locale/location). Sending them
                # elsewhere silently zeroes results, so warn + skip.
                # Education codes below are global (verified GB/AU/IN).
                self.warn(
                    "seniority isn't supported outside the US market, ignoring it"
                )
            else:
                codes = list(
                    dict.fromkeys(seniority_codes[level] for level in seniority)
                )
                code_filters = [attribute(code) for code in codes]
                if len(code_filters) == 1:
                    filters.append(code_filters[0])
                else:
                    filters.append(
                        "{ composite: { filters: ["
                        + ", ".join(code_filters)
                        + "], operation: OR } }"
                    )
        # Native salary range (probed): annualised base salary, string(Long)
        # bounds, overlap semantics; undisclosed-pay jobs are included by
        # this filter (probed), unlike our post-filter policy elsewhere.
        salary_parts = []
        if "salary" in overrides:
            # Deep-pagination salary-band partition (round 15): override
            # bounds encoded "lo:hi"; only used when the caller set no
            # salary bounds (see scrape() advance logic).
            low, high = overrides["salary"].split(":")
            salary_parts = [f'min: "{low}"', f'max: "{high}"']
        if self.scraper_input.salary_min is not None and "salary" not in overrides:
            salary_parts.append(f'min: "{int(self.scraper_input.salary_min)}"')
        if self.scraper_input.salary_max is not None and "salary" not in overrides:
            salary_parts.append(f'max: "{int(self.scraper_input.salary_max)}"')
        if salary_parts:
            filters.append(
                '{ range: { field: "compensation.baseAnnualSalary", '
                + ", ".join(salary_parts)
                + " } }"
            )
        for name in ("experience_min", "experience_max"):
            if getattr(self.scraper_input, name):
                self.warn(f"{name} isn't supported, ignoring it")
        # Industry sectors are Indeed SUIDs from its official reference
        # table (docs.indeed.com/employers/reference/company-sector;
        # e.g. CS9YK = Internet & Web Services, PCZE9 = Software
        # Development, NKR5F = Information Technology). Probed live:
        # CS9YK returned 34 of 100 baseline jobs, a bogus key returned 0.
        # Several sectors go as a composite OR (one keyword filter with
        # several keys would require all of them on one employer).
        if (industry_ids := self.scraper_input.industry_ids) and (
            "companySectors" not in overrides
        ):
            sector_filters = [
                f'{{ keyword: {{ field: "companySectors", keys: ["{sector}"] }} }}'
                for sector in industry_ids
            ]
            if len(sector_filters) == 1:
                filters.append(sector_filters[0])
            else:
                filters.append(
                    "{ composite: { filters: ["
                    + ", ".join(sector_filters)
                    + "], operation: OR } }"
                )
        # Occupations are Indeed taxonomy SUIDs (EHPW9 = Technology in the
        # official occupation reference). Discriminating probe: Technology
        # occupation + a nurse query returned zero jobs. Several ids OR.
        if (classification_ids := self.scraper_input.classification_ids) and (
            "occupations" not in overrides
        ):
            occupation_filters = [
                f'{{ keyword: {{ field: "occupations", keys: ["{code}"] }} }}'
                for code in classification_ids
            ]
            if len(occupation_filters) == 1:
                filters.append(occupation_filters[0])
            else:
                filters.append(
                    "{ composite: { filters: ["
                    + ", ".join(occupation_filters)
                    + "], operation: OR } }"
                )
        if "companySectors" in overrides:
            # Deep-pagination sector partition (round 15): second-level
            # partitions after occupations, using documented sector
            # SUIDs (Internet & Web Services / Software Development /
            # Information Technology).
            filters.append(
                f'{{ keyword: {{ field: "companySectors", keys: ["{overrides["companySectors"]}"] }} }}'
            )
        if "occupations" in overrides:
            # Deep-pagination partition (round 14): one occupation SUID
            # per fresh search, fetched from the facets query in scrape().
            filters.append(
                f'{{ keyword: {{ field: "occupations", keys: ["{overrides["occupations"]}"] }} }}'
            )
        # Employer keys: direct company_ids plus names resolved via the
        # company autocomplete in scrape() (probed: Amazon.com's key
        # returned only Amazon jobs). OR across keys (one employer, one key).
        employer_keys = list(
            dict.fromkeys(
                [
                    *(self.scraper_input.company_ids or []),
                    *self._employer_keys,
                ]
            )
        )
        if employer_keys:
            key_filters = [
                f'{{ keyword: {{ field: "indeedEmployerKey", keys: ["{key}"] }} }}'
                for key in employer_keys
            ]
            if len(key_filters) == 1:
                filters.append(key_filters[0])
            else:
                filters.append(
                    "{ composite: { filters: ["
                    + ", ".join(key_filters)
                    + "], operation: OR } }"
                )
        # employee.size: syntactically valid ERv1_* enum values exist but
        # matched zero jobs in every probed form (dead filter on this
        # endpoint), so company_sizes is post-filtered by scrape_jobs from
        # each job's returned size label instead. Companies can also be
        # searched via search_term "company:Name".
        for name in (
            "department_ids",
            "deadline_within_days",
            "organization_types",
            "sort_by",
            "gender",
            "under_10_applicants",
        ):
            if getattr(self.scraper_input, name):
                self.warn(f"{name} isn't supported, ignoring it")

        # Education levels are attribute-code groups (see constant.py);
        # composite-OR of single-key filters (AND-in-one-filter matched
        # zero jobs when probed).
        if education := self.scraper_input.education:
            codes = list(
                dict.fromkeys(
                    code for level in education for code in education_codes[level]
                )
            )
            code_filters = [attribute(code) for code in codes]
            if len(code_filters) == 1:
                filters.append(code_filters[0])
            else:
                filters.append(
                    "{ composite: { filters: ["
                    + ", ".join(code_filters)
                    + "], operation: OR } }"
                )
        if self.scraper_input.easy_apply:
            filters.append(
                '{ keyword: { field: "indeedApplyScope", keys: ["DESKTOP"] } }'
            )
        return f"filters: [{', '.join(filters)}]" if filters else ""

    def _process_job(self, raw: dict[str, object]) -> JobPost:
        job = Job.model_validate(raw)
        fields = description_fields(job.html, self.scraper_input.description_format)

        employer = job.employer or Employer()
        company_page = employer.relativeCompanyPageUrl
        location = job.location
        country_code = location.countryCode
        apply_url = job.viewJobUrl
        if apply_url and f".{urlsplit(apply_url).hostname}".endswith(".indeed.com"):
            apply_url = None
        return JobPost(
            id=f"in-{job.key}",
            title=job.title,
            company=employer.name or job.sourceEmployerName,
            company_url=f"{self.base_url}{company_page}" if company_page else None,
            company_url_direct=employer.corporateWebsite,
            location=Location(
                city=location.city,
                state=location.admin1Code,
                country=country_code and countries.get(country_code, country_code),
            ),
            job_type=get_job_type(job.attributes, self.scraper_input.country_indeed),
            **get_compensation(job.compensation).model_dump(),
            date_posted=utc_date(job.dateOnIndeed / 1000),
            job_url=f"{self.base_url}/viewjob?jk={job.key}",
            job_url_direct=apply_url,
            is_remote=is_job_remote(job.attributes),
            company_addresses=employer.addresses[0] if employer.addresses else None,
            company_industry=(
                employer.industry.replace("Iv1", "").replace("_", " ").title().strip()
                if employer.industry
                else None
            ),
            company_num_employees=employer.employeesLocalizedLabel,
            company_revenue=employer.revenueLocalizedLabel,
            company_description=employer.briefDescription,
            company_logo=employer.squareLogoUrl,
            company_rating=employer.value if employer.count else None,
            company_reviews_count=employer.count or None,
        ).model_copy(update=fields)
