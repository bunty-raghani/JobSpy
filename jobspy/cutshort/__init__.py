from __future__ import annotations

import json
import math
import random
import re
import time
from datetime import datetime

from bs4 import BeautifulSoup

from jobspy.cutshort.constant import base_url, city_slugs, jobs_per_page
from jobspy.model import (
    Compensation,
    CompensationInterval,
    Country,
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
    ldjson_jobposting,
    too_old,
)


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


def _listing_jobs(html: str) -> tuple[list[dict[str, object]], int]:
    """(jobs,total) from a CutShort listing page's dehydrated state.

    The jobs ride in the React-Query `jobListData` query payload
    (pageProps.dehydratedState.queries[0].state.data.data.pageData),
    verified live round 15 — DOM cards carry the same rows but the
    JSON is structured and complete.
    """
    soup = BeautifulSoup(html, "html.parser")
    script = soup.find("script", id="__NEXT_DATA__")
    if script is None or not script.string:
        return [], 0
    try:
        data = json.loads(script.string)
    except ValueError:
        return [], 0
    queries = (
        (
            ((data.get("props") or {}).get("pageProps") or {}).get("dehydratedState")
            or {}
        ).get("queries")
    ) or []
    for query in queries:
        key = query.get("queryKey") or []
        state_data = ((query.get("state") or {}).get("data") or {}).get("data") or {}
        page_data = state_data.get("pageData") or {}
        if key and key[0] == "jobListData" and isinstance(page_data, dict):
            jobs = page_data.get("jobs") or []
            return (
                [job for job in jobs if isinstance(job, dict)],
                int(page_data.get("liveJobCount") or 0),
            )
    return [], 0


class CutShort(Scraper):
    delay = (2, 5)

    def scrape(self, scraper_input: ScraperInput) -> list[JobPost]:
        self.scraper_input = scraper_input
        if not scraper_input.search_term:
            self.warn("search_term is required on CutShort (role/skill search)")
            return []
        self.session = create_session(TLSRotating(scraper_input.proxies), scraper_input)
        if scraper_input.company_names:
            self.warn("company_names is post-filtered on exact company name")
        if scraper_input.company_ids:
            self.warn("company_ids is post-filtered on company id")
        for name in (
            "seniority",
            "classification_ids",
            "industry_ids",
            "department_ids",
            "education",
            "organization_types",
            "gender",
            "under_10_applicants",
            "easy_apply",
        ):
            if getattr(scraper_input, name):
                self.warn(f"{name} isn't supported, ignoring it")
        # Listings are natively newest-first (probed round 17:
        # postedDate strictly descending), so date_desc needs no
        # parameter; only ascending warns.
        if scraper_input.sort_by == "date_asc":
            self.warn("sort_by date_asc isn't supported, ignoring it")
        if scraper_input.deadline_within_days is not None:
            self.warn("deadline_within_days is post-filtered on detail expiry dates")
        job_list: list[JobPost] = []
        seen: set[object] = set()
        first_page = page = scraper_input.offset // jobs_per_page + 1
        skip = scraper_input.offset % jobs_per_page
        self._path_override: str | None = None
        role_tried = False

        while len(job_list) < scraper_input.results_wanted:
            if page > first_page:
                time.sleep(random.uniform(*self.delay))
            self.log.info(f"search page: {page}")
            fetched = False
            retry_resolved = False
            for attempt in range(3):
                try:
                    response = self.session.get(
                        self._search_url(page), allow_redirects=True
                    )
                    if response.status_code == 404:
                        # One-shot slug resolution against the sitemap
                        # (round 17): unlisted free-text roles 404; the
                        # sitemap enumerates every listing slug.
                        if not role_tried:
                            role_tried = True
                            resolved = self._resolve_role_path()
                            if resolved:
                                self._path_override = resolved
                                retry_resolved = True
                                self.warn(
                                    f"role '{scraper_input.search_term}' resolved "
                                    f"to CutShort listing {resolved}"
                                )
                                break
                        self.warn(
                            f"role '{scraper_input.search_term}' not found on CutShort"
                        )
                        return job_list
                    check_status(response)
                    jobs, total = _listing_jobs(response.text)
                    fetched = True
                    break
                except Exception as e:
                    if attempt == 2:
                        self.fail(str(e))
                    else:
                        time.sleep(random.uniform(*self.delay))
            if not fetched:
                if retry_resolved:
                    continue
                break

            # Valid-but-empty listings (200 shell, no dehydrated jobs)
            # bypass the 404 path: resolve once against the sitemap.
            if page == first_page and not jobs and not total and not role_tried:
                role_tried = True
                resolved = self._resolve_role_path()
                if resolved:
                    self._path_override = resolved
                    self.warn(
                        f"role '{scraper_input.search_term}' resolved "
                        f"to CutShort listing {resolved}"
                    )
                    continue

            last_page = math.ceil(total / jobs_per_page) if total else page
            new_jobs = [job for job in jobs if job.get("_id") not in seen]
            seen.update(job.get("_id") for job in jobs)
            for raw in new_jobs[skip if page == first_page else 0 :]:
                job_post = self._process_job(raw)
                if job_post:
                    # Deadline lives only on the detail page's JSON-LD
                    # validThrough (round 17); fetched per job when set.
                    if (
                        scraper_input.deadline_within_days is not None
                        and self._deadline_exceeded(job_post.job_url)
                    ):
                        continue
                    job_list.append(job_post)
                    if len(job_list) >= scraper_input.results_wanted:
                        break

            if not new_jobs or page >= last_page:
                break
            page += 1

        return job_list

    def _resolve_role_path(self) -> str | None:
        """Best sitemap listing path for the requested role (round 17).

        Fetches the backend sitemap once (all listing slugs), then
        token-matches the term against role parts (slug minus
        remote- prefix, -in-<city> suffix and -jobs suffix). Prefers
        all term tokens present; ties go to the shortest slug, then a
        path matching the requested city when one is set.
        """
        try:
            response = self.session.get(
                f"{base_url}/backend-api/webpage/sitemap",
                headers={"accept": "application/json"},
                timeout=60,
            )
            check_status(response)
            sitemap = (response.json().get("data") or {}).get("pageData") or {}
            sections = sitemap.get("sitemap") or []
        except Exception:
            return None
        urls: list[str] = []

        def walk(node: object) -> None:
            if isinstance(node, dict):
                url = node.get("url")
                if isinstance(url, str) and url.startswith("/jobs/"):
                    urls.append(url)
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        for section in sections:
            if isinstance(section, dict) and section.get("id") == "job_listings":
                walk(section.get("value"))
                break
        term_tokens = {
            t for t in _slugify(self.scraper_input.search_term or "").split("-") if t
        }
        if not term_tokens or not urls:
            return None
        city_suffix = ""
        if self.scraper_input.location:
            place = self.scraper_input.location.split(",")[0].strip().lower()
            if place in city_slugs:
                city_suffix = f"-in-{city_slugs[place]}"
        best: tuple[int, int, int, str] | None = None
        for url in urls:
            slug = url.removeprefix("/jobs/")
            role = slug.removesuffix("-jobs")
            role = role.removeprefix("remote-")
            role = role.split("-in-")[0]
            role_tokens = {t for t in role.split("-") if t}
            if not term_tokens <= role_tokens and not role_tokens <= term_tokens:
                continue
            score = (
                0 if city_suffix and slug.endswith(city_suffix) else 1,
                -len(term_tokens & role_tokens),
                len(slug),
                url,
            )
            if best is None or score < best:
                best = score
        return best[3] if best else None

    def _search_url(self, page: int) -> str:
        if getattr(self, "_path_override", None):
            return f"{base_url}{self._path_override}?page={page}"
        scraper_input = self.scraper_input
        slug = _slugify(scraper_input.search_term or "")
        # Remote-only searches use CutShort's dedicated remote- listing
        # (probed round 15: /jobs/remote-python-jobs).
        if scraper_input.effective_work_modes() == [WorkMode.REMOTE]:
            slug = f"remote-{slug}"
        path = f"/jobs/{slug}-jobs"
        if scraper_input.location:
            place = scraper_input.location.split(",")[0].strip().lower()
            if place in city_slugs:
                path += f"-in-{city_slugs[place]}"
            elif place != "india":
                self.warn(
                    f"location '{place}' not resolved to a CutShort city, "
                    "searching all India"
                )
        return f"{base_url}{path}?page={page}"

    def _deadline_exceeded(self, job_url: str) -> bool:
        """True when the detail page's validThrough is beyond the
        deadline window; unknown/unparseable stays (False, kept)."""
        assert self.scraper_input.deadline_within_days is not None
        try:
            response = self.session.get(job_url, allow_redirects=True, timeout=30)
            check_status(response)
            posting = ldjson_jobposting(response.text)
            valid_through = posting.get("validThrough") if posting else None
            if not isinstance(valid_through, str):
                return False
            expiry = datetime.fromisoformat(valid_through.replace("Z", "+00:00"))
            from datetime import timedelta, timezone

            limit = datetime.now(timezone.utc) + timedelta(
                days=self.scraper_input.deadline_within_days
            )
            return expiry > limit
        except Exception:
            return False

    def _process_job(self, raw: dict[str, object]) -> JobPost | None:
        company = raw.get("companyDetails") or raw.get("companyId") or {}
        if not isinstance(company, dict):
            company = {}
        company_name = company.get("name")
        if self.scraper_input.company_names and not _company_name_matches(
            str(company_name) if company_name else None,
            self.scraper_input.company_names,
        ):
            return None
        if self.scraper_input.company_ids and str(company.get("_id")) not in (
            self.scraper_input.company_ids
        ):
            return None
        # Posted date rides in jobFactSummary (round 17: nested field
        # missed by the round-15 key scan); drives date_posted +
        # hours_old filtering.
        posted_dt = None
        fact_summary = raw.get("jobFactSummary")
        if isinstance(fact_summary, dict):
            posted_raw = fact_summary.get("postedDate")
            if isinstance(posted_raw, str):
                try:
                    posted_dt = datetime.fromisoformat(
                        posted_raw.replace("Z", "+00:00")
                    )
                except ValueError:
                    posted_dt = None
        if posted_dt is not None and too_old(
            posted_dt.timestamp(), self.scraper_input.hours_old
        ):
            return None
        remote_type = str(raw.get("remoteType") or "").lower()
        modes = self.scraper_input.effective_work_modes()
        if modes and remote_type:
            # Probed values: remote_only / remote_okay (+ onsite/hybrid
            # spellings unknown — substring rules only drop known
            # mismatches; unknown values are kept).
            if modes == [WorkMode.REMOTE] and "remote" not in remote_type:
                return None
            if modes == [WorkMode.ON_SITE] and "remote" in remote_type:
                return None
            if modes == [WorkMode.HYBRID] and (
                remote_type == "remote_only" or "onsite" in remote_type
            ):
                return None
        work_from_home_type = (
            "Remote"
            if remote_type == "remote_only"
            else "Hybrid"
            if remote_type == "remote_okay" or "hybrid" in remote_type
            else "Work from office"
            if "onsite" in remote_type
            else None
        )
        salary = Compensation()
        salary_range = raw.get("salaryRange")
        if isinstance(salary_range, dict) and salary_range.get("min"):
            salary = Compensation(
                interval=CompensationInterval.YEARLY,
                min_amount=float(salary_range.get("min") or 0) or None,
                max_amount=float(salary_range.get("max") or 0) or None,
                currency=str(salary_range.get("currency") or "INR"),
            )
        else:
            text = str(raw.get("salaryRangeText") or "")
            amounts = [
                float(n) * 100_000 for n in re.findall(r"(\d+(?:\.\d+)?)\s*L", text)
            ]
            if amounts:
                salary = Compensation(
                    interval=CompensationInterval.YEARLY,
                    min_amount=amounts[0],
                    max_amount=amounts[1] if len(amounts) > 1 else amounts[0],
                    currency="INR",
                )
        exp_range = raw.get("expRange") or {}
        experience_range = None
        if isinstance(exp_range, dict):
            exp_min, exp_max = exp_range.get("min"), exp_range.get("max")
            if isinstance(exp_min, (int, float)) and isinstance(exp_max, (int, float)):
                experience_range = f"{exp_min:g}-{exp_max:g} years"
            elif isinstance(exp_min, (int, float)):
                experience_range = f"{exp_min:g}+ years"
        locations = raw.get("locations") or []
        city = None
        if isinstance(locations, list) and locations:
            city = str(locations[0]).split(",")[0].strip() or None
        description = raw.get("sanitizedComment")
        skills = raw.get("allSkills")
        job_type = None
        role_types = raw.get("roleTypes")
        if isinstance(role_types, list):
            for role_type in role_types:
                normalized = str(role_type).lower().replace("_", "").replace("-", "")
                job_type = get_enum_from_job_type(normalized)
                if job_type is not None:
                    break
        return JobPost(
            id=f"cs-{raw.get('_id')}" if raw.get("_id") else None,
            title=str(raw.get("headline") or ""),
            company=str(company_name) if company_name else None,
            company_logo=company.get("logo"),
            company_num_employees=str(company.get("size") or "") or None,
            date_posted=posted_dt.date() if posted_dt else None,
            location=Location(city=city, country=Country.INDIA),
            job_type=[job_type] if job_type else None,
            job_url=str(raw.get("publicUrl") or "")
            or f"{base_url}/job/{raw.get('_id')}",
            is_remote="remote" in remote_type,
            work_from_home_type=work_from_home_type,
            skills=[str(s) for s in skills] if isinstance(skills, list) else None,
            experience_range=experience_range,
            **salary.model_dump(),
        ).model_copy(
            update=description_fields(
                description if isinstance(description, str) else None,
                self.scraper_input.description_format,
            )
        )

    def fetch_job(self, job_id: str) -> JobPost | None:
        """One job by full public URL (listing _ids alone cannot
        reconstruct the slug URL). Finds the job object inside the
        page's dehydrated state by matching publicUrl."""
        if not job_id.startswith("http"):
            self.warn("cutshort get_job needs a full job URL")
            return None
        self.session = create_session(
            TLSRotating(self.scraper_input.proxies), self.scraper_input
        )
        try:
            response = self.session.get(job_id, allow_redirects=True)
            check_status(response)
            jobs, _ = _listing_jobs(response.text)
            target = response.url.split("?")[0].rstrip("/")
            raw = next(
                (
                    job
                    for job in jobs
                    if str(job.get("publicUrl") or "").rstrip("/") == target
                ),
                None,
            )
            # Job detail pages embed the single job under a different
            # query key; fall back to any headline-bearing dict whose
            # publicUrl matches, searched deeply.
            if raw is None:
                raw = _find_job_dict(response.text, target)
            if raw is None:
                posting = ldjson_jobposting(response.text)
                if not posting or not posting.get("title"):
                    self.warn(f"job '{job_id}' not found")
                    return None
                return _post_from_ldjson(posting, response.url, self)
            return self._process_job(raw)
        except Exception as e:
            self.warn(f"job '{job_id}': {e}")
            return None


def _find_job_dict(html: str, target_url: str) -> dict[str, object] | None:
    """Deep-search __NEXT_DATA__ for a job dict with this publicUrl."""
    soup = BeautifulSoup(html, "html.parser")
    script = soup.find("script", id="__NEXT_DATA__")
    if script is None or not script.string:
        return None
    try:
        data = json.loads(script.string)
    except ValueError:
        return None
    found: list[dict[str, object]] = []

    def walk(obj: object) -> None:
        if isinstance(obj, dict):
            if str(obj.get("publicUrl") or "").rstrip("/") == target_url and obj.get(
                "headline"
            ):
                found.append(obj)
                return
            for value in obj.values():
                walk(value)
        elif isinstance(obj, list):
            for value in obj:
                walk(value)

    walk(data)
    return found[0] if found else None


def _post_from_ldjson(
    posting: dict[str, object], url: str, scraper: CutShort
) -> JobPost:
    from jobspy.util import ldjson_fields

    fields = ldjson_fields(posting)
    description_html = fields.pop("description_html", None)
    return JobPost(
        id=None,
        job_url=url,
        title=str(fields.get("title") or ""),
    ).model_copy(
        update={
            **description_fields(
                description_html if isinstance(description_html, str) else None,
                scraper.scraper_input.description_format,
            ),
            **fields,
        }
    )
