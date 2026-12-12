from __future__ import annotations

import math
import random
import re
import time
from datetime import datetime

from jobspy.model import (
    Compensation,
    CompensationInterval,
    Country,
    JobPost,
    JobType,
    Location,
    Scraper,
    ScraperInput,
)
from jobspy.naukri.constant import (
    company_params,
    education_course_ids,
    gid_header,
    headers,
    india_time,
    internship_params,
    job_page_headers,
    job_type_labels,
    jobs_per_page,
    place_levels,
    place_params,
    search_params,
    work_mode_types,
)
from jobspy.naukri.model import (
    Job,
    JobDetails,
    JobSearch,
    Places,
    Row,
    Salary,
    Shared,
)
from jobspy.naukri.util import generate_nkparam
from jobspy.util import (
    TLSRotating,
    check_status,
    create_session,
    description_fields,
    plain_converter,
    too_old,
    utc_date,
)


def _retry_after_seconds(response: object) -> float | None:
    """Retry-After header as seconds (delta-seconds or HTTP-date)."""
    from email.utils import parsedate_to_datetime

    raw = getattr(response, "headers", {}).get("retry-after")
    if not raw:
        return None
    raw = str(raw).strip()
    if raw.isdigit():
        return float(raw)
    try:
        when = parsedate_to_datetime(raw)
        if when is not None:
            return max(0.0, when.timestamp() - time.time())
    except (TypeError, ValueError):
        pass
    return None


class Naukri(Scraper):
    # Warmed sessions cached across scrape calls (round 17): Akamai
    # scores a returning warmed session higher than a cold one every
    # time, so reusing the session (cookies bound to its TLS
    # fingerprint) is worth more than re-warming per scrape. Keyed by
    # the proxy tuple; concurrent scrapes share the session object
    # (curl_cffi sessions tolerate sequential reuse, the norm here).
    _session_cache: dict[tuple[str, ...], TLSRotating] = {}

    # Process-wide rate-limit cooldown (round 19): Naukri's edge
    # answers 429/503 with Retry-After (600s observed). Retrying inside
    # the window (or starting a new scrape) resets/extends it, so the
    # cooled-until timestamp is shared across calls in this process.
    _rate_limited_until: float = 0.0

    def _get_session(self) -> TLSRotating:
        key = tuple(self.scraper_input.proxies or ())
        session = self._session_cache.get(key)
        if session is None:
            session = create_session(TLSRotating(list(key) or None), self.scraper_input)
            self._session_cache[key] = session
            self.session = session
            self._warm_session()
        else:
            self.session = session
        return session

    base_url = "https://www.naukri.com"
    search_url = f"{base_url}/jobapi/v3/search"
    job_page_url = f"{base_url}/jobapi/v4/job"
    places_url = "https://taxonomy-suggest.naukri.com/suggest/taxonomyCommonSuggester"
    delay = (3, 7)

    def _warm_session(self) -> None:
        """Seed Akamai cookies with a homepage visit (best-effort).

        Naukri's edge binds sensor cookies to the TLS session; cold
        sessions' first searches often 406 while the same session
        after warming passes (probed round 17: direct 0/6 vs
        homepage-warmed 1/6 on a throttled IP; production actors warm
        the SEO search page the same way). Failures are ignored —
        the retry loop handles real failures.
        """
        try:
            self.session.get(self.base_url, timeout=30)
        except Exception:
            pass

    def _rotate_session(self) -> None:
        """Drop the cached session and warm a fresh one (round 18).

        Community actors rotate sessions between attempts: a 406 often
        flags the session (cookies/token), not just the address, and a
        fresh warmed session with a new token is the cheapest reset.
        Evicting the cache entry makes the replacement the cached
        session for later scrapes too.
        """
        key = tuple(self.scraper_input.proxies or ())
        self._session_cache.pop(key, None)
        self._get_session()

    def scrape(self, scraper_input: ScraperInput) -> list[JobPost]:
        self.scraper_input = scraper_input
        remaining = type(self)._rate_limited_until - time.time()
        if remaining > 0:
            self.fail(
                f"response status code 503 (rate limited): retry after "
                f"{math.ceil(remaining)}s (Retry-After honoured; no "
                "request sent)"
            )
            return []
        self._get_session()
        params = self._search_params()
        job_list: list[JobPost] = []
        seen: set[object] = set()
        first_page = page = scraper_input.offset // jobs_per_page + 1
        skip = scraper_input.offset % jobs_per_page
        # Deep-pagination state (round 14): city partitions are built
        # from the first response's citiesGid cluster once the main
        # search exhausts (see loop-end advance below).
        clusters: dict[str, object] | None = None
        deep_cities: list[str] | None = None
        deep_index = 0
        # sid chain (round 18): echo the last response's sid on later
        # pages like the web frontend; reset per deep partition.
        sid: str | None = None

        def advance_deep() -> bool:
            nonlocal deep_cities, deep_index, params, page, sid
            sid = None
            if deep_cities is None:
                cities = (clusters or {}).get("citiesGid")
                if not isinstance(cities, list):
                    return False
                ranked = sorted(
                    (c for c in cities if isinstance(c, dict) and c.get("id")),
                    key=lambda c: c.get("count") or 0,
                    reverse=True,
                )
                deep_cities = [str(c["id"]) for c in ranked[:8]]
            if deep_index >= len(deep_cities):
                return False
            params = self._search_params({"cityTypeGid": deep_cities[deep_index]})
            deep_index += 1
            page = first_page
            return True

        while len(job_list) < scraper_input.results_wanted:
            if page > first_page:
                time.sleep(random.uniform(*self.delay))
            self.log.info(f"search page: {page}")
            # Retry transient failures (406 token/rate-limit, 429/5xx)
            # with a freshly generated nkparam before giving up.
            fetched = False
            stop = False
            past_end = False
            for attempt in range(3):
                try:
                    response = self.session.get(
                        self.search_url,
                        params=params
                        | {"pageNo": page}
                        | (
                            {"seoKey": f"{self._seo_slug}-jobs-{page}"}
                            if getattr(self, "_seo_slug", "")
                            else {}
                        )
                        | ({"sid": sid} if sid else {}),
                        # gid_header is required for facet params to apply (see constant.py).
                        headers=headers
                        | gid_header
                        | {"nkparam": generate_nkparam("srp")},
                    )
                    if response.status_code == 400 and page > 1:
                        stop = True  # past the last page
                        past_end = True
                        break
                    if response.status_code in (429, 503):
                        # Honour Retry-After (600s observed round 19):
                        # sleeping less than the window -- or letting a
                        # later scrape retry inside it -- keeps the
                        # edge block alive. Cooldown is process-wide.
                        wait = _retry_after_seconds(response)
                        if wait is None:
                            wait = 30.0 * (2**attempt)
                        type(self)._rate_limited_until = time.time() + wait
                        if attempt == 2:
                            self.fail(
                                f"response status code {response.status_code} "
                                f"(rate limited): retry after {math.ceil(wait)}s"
                            )
                            stop = True
                        else:
                            time.sleep(min(wait, 900.0))
                        continue
                    if response.status_code == 406:
                        if attempt == 2:
                            self.fail(
                                "response status code 406 (recaptcha required): "
                                "the address is rate limited, or the request token was "
                                "rejected (the public key in jobspy/naukri/constant.py "
                                "may be out of date)"
                            )
                            stop = True
                        else:
                            # Rotate to a fresh warmed session before
                            # retrying: a 406 often flags the session
                            # mid-scrape (community actors rotate per
                            # attempt, round 18).
                            self._rotate_session()
                            time.sleep(random.uniform(*self.delay))
                        continue
                    check_status(response)
                    result = JobSearch.model_validate(response.json())
                    if result.sid:
                        sid = result.sid
                    if result.clusters:
                        clusters = result.clusters
                    jobs = result.jobDetails or []
                    last_page = math.ceil(result.noOfJobs / jobs_per_page)
                    new_jobs = [job for job in jobs if job.get("jobId") not in seen]
                    seen.update(job.get("jobId") for job in jobs)
                    fetched = True
                    break
                except Exception as e:
                    if attempt == 2:
                        self.fail(str(e))
                        stop = True
                    else:
                        time.sleep(random.uniform(*self.delay))
            if stop or not fetched:
                # 400 past-the-end stops advance into city partitions
                # too; hard failures (406 final) do not.
                if past_end and advance_deep():
                    continue
                break

            fresh = False
            for job in new_jobs[skip if page == first_page else 0 :]:
                try:
                    posted = Row.model_validate(job).createdDate / 1000
                    if too_old(posted, scraper_input.hours_old):
                        continue
                    fresh = True
                    job_post = self._process_job(job)
                except Exception as e:
                    self.log.warning(f"skipping job: {e}")
                    continue
                if job_post:
                    job_list.append(job_post)
                    if len(job_list) >= scraper_input.results_wanted:
                        break

            if not fresh or page >= last_page:
                if advance_deep():
                    continue
                break
            page += 1

        return job_list

    def _search_params(
        self, overrides: dict[str, str | int] | None = None
    ) -> dict[str, str | int | list[str]]:
        # Full web-request param set (k/seoKey/src/latLong ride along on
        # real browser calls; facet params only apply with the gid
        # header, and the complete shape sticks closest to that traffic).
        term = self.scraper_input.search_term or ""
        slug = re.sub(r"[^a-z0-9]+", "-", term.lower()).strip("-")
        self._seo_slug = slug
        params: dict[str, str | int | list[str]] = search_params | {
            "keyword": term,
            "k": term,
            # Real SRP calls always carry sort (r=relevance default,
            # seen in frontend captures round 18); date sorts override.
            "sort": "r",
            "src": "jobsearchDesk",
            "nignbevent_src": "jobsearchDeskGNB",
            "latLong": "",
            # Real browser requests suffix seoKey with the page number
            # (probed via community captures round 17); scrape loop
            # rewrites it per page.
            **({"seoKey": f"{slug}-jobs-1"} if slug else {}),
        }
        job_type = self.scraper_input.job_type
        if job_type == JobType.INTERNSHIP:
            params |= internship_params
        elif job_type:
            self.warn(f"job_type {job_type.value} isn't supported, ignoring it")
        if location := self._location():
            params["location"] = location
        if hours_old := self.scraper_input.hours_old:
            params |= {"jobAge": math.ceil(hours_old / 24), "sort": "f"}
        # sort=f is Naukri's freshness (newest-first) ordering; sorts
        # "d"/"date" returned relevance-identical pages (probed round 9)
        # and no ascending order exists, so date_asc warns.
        if self.scraper_input.sort_by == "date_desc":
            params["sort"] = "f"
        elif self.scraper_input.sort_by == "date_asc":
            self.warn("sort_by date_asc isn't supported, ignoring it")
        # Repeated wfhType params union the modes (probed); comma-joined
        # values do not work, hence a list when several modes are requested.
        modes = self.scraper_input.effective_work_modes()
        if len(modes) == 1:
            params["wfhType"] = work_mode_types[modes[0]]
        elif modes:
            params["wfhType"] = [work_mode_types[mode] for mode in modes]
        # experience is Naukri's own param (probed): it keeps jobs whose
        # experience range includes that many years. Its expmax partner is
        # ignored by the API (probed), so experience_max is post-filtered.
        if self.scraper_input.experience_min is not None:
            params["experience"] = self.scraper_input.experience_min
        # Salary is in whole lakhs: decimals truncate (probed 5.5 == 5), and
        # maxSalary is ignored unless minSalary is also sent (probed), hence
        # the explicit 0. Undisclosed-salary jobs stay in salary results.
        if self.scraper_input.salary_min is not None:
            params["minSalary"] = int(self.scraper_input.salary_min // 100_000)
        if self.scraper_input.salary_max is not None:
            params.setdefault("minSalary", 0)
            params["maxSalary"] = int(self.scraper_input.salary_max // 100_000)
        # Facet ids (probed 2026-12-12 with the gid header sent in scrape()):
        # each returns almost exactly its response-cluster count. Cluster-key
        # names from the response (citiesGid, functionalAreaGid, ...) are
        # NOT the request parameter names and are silently ignored, which is
        # why these differ. Discover valid ids via list_filter_options.
        if department_ids := self.scraper_input.department_ids:
            params["functionAreaIdGid"] = list(department_ids)
        if industry_ids := self.scraper_input.industry_ids:
            params["industryTypeIdGid"] = list(industry_ids)
        if classification_ids := self.scraper_input.classification_ids:
            # Naukri's role-category taxonomy (glbl_RoleCat cluster).
            params["glbl_qcrc"] = list(classification_ids)
        # Top-company group ids (topGroupId cluster), not single companies.
        # company_names resolve to the same ids via the taxonomy
        # suggester (see constant.py); unresolved names warn.
        top_companies = list(self.scraper_input.company_ids or [])
        for company_name in self.scraper_input.company_names or []:
            if (resolved := self._resolve_company_id(company_name)) is not None:
                top_companies.append(resolved)
            else:
                self.warn(f"company '{company_name}' not resolved, ignoring it")
        if top_companies:
            params["qctopGroupId"] = list(dict.fromkeys(top_companies))
        # Education levels -> course-id unions (see constant.py);
        # levels without Naukri course ids warn individually.
        if education := self.scraper_input.education:
            course_params: dict[str, list[str]] = {}
            for level in education:
                if level in education_course_ids:
                    param, ids = education_course_ids[level]
                    course_params.setdefault(param, []).extend(ids)
                else:
                    self.warn(f"education {level} isn't supported, ignoring it")
            for param, ids in course_params.items():
                params[param] = list(dict.fromkeys(ids))
        for name in (
            "seniority",
            "deadline_within_days",
            "company_sizes",
            "organization_types",
            "gender",
            "under_10_applicants",
        ):
            if getattr(self.scraper_input, name):
                self.warn(f"{name} isn't supported, ignoring it")
        if overrides:
            params.update(overrides)
        return params

    def _location(self) -> str | None:
        location = self.scraper_input.location
        parts = [part.strip() for part in (location or "").split(",")]
        places = list(dict.fromkeys(filter(None, parts)))
        if len(places) < 2:
            return location
        try:
            levels = {place: self._place_level(place) for place in places}
        except Exception as e:
            self.warn(f"location '{location}' not looked up, searching each place: {e}")
            return location
        finally:
            self.session.cookies.clear()
        narrowest = max((n for n in levels.values() if n is not None), default=None)
        return ", ".join(p for p in places if levels[p] in (None, narrowest))

    def _place_level(self, place: str) -> int | None:
        response = self.session.get(
            self.places_url, params=place_params | {"query": place, "astext": place}
        )
        check_status(response)
        return max(
            (
                place_levels[match.type]
                for match in Places.model_validate(response.json()).title
                if match.type in place_levels
                and place.lower() in map(str.lower, match.name)
            ),
            default=None,
        )

    def _resolve_company_id(self, name: str) -> str | None:
        """Company name -> qctopGroupId id via the taxonomy suggester.

        Only an exact normalized name match among the suggestions wins —
        the suggester's first hit for an unknown name is a different
        company. Memoized per instance; failures resolve to None.
        """
        cache: dict[str, str | None] = getattr(self, "_company_ids", {})
        self._company_ids = cache
        key = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
        if key in cache:
            return cache[key]
        resolved: str | None = None
        session = getattr(self, "session", None)
        if session is not None:
            try:
                response = session.get(
                    self.places_url,
                    params=company_params | {"query": name, "astext": name},
                )
                titles = (response.json().get("resultList") or {}).get("title") or []
            except Exception:
                titles = []
            for entry in titles if isinstance(titles, list) else []:
                if not isinstance(entry, dict):
                    continue
                names = entry.get("name") or []
                ids = entry.get("id") or []
                if ids and any(
                    re.sub(r"[^a-z0-9]+", " ", str(candidate).lower()).strip() == key
                    for candidate in names
                ):
                    resolved = str(ids[0])
                    break
        cache[key] = resolved
        return resolved

    def _process_job(self, raw: dict[str, object]) -> JobPost | None:
        job = Job.model_validate(raw)
        if self.scraper_input.easy_apply and job.companyApplyJob:
            return None

        job_id = job.jobId
        posted = job.createdDate / 1000
        details = self._shared_fields(job)
        if self.scraper_input.fetch_description:
            posted, page = self._fetch_details(job_id) or (posted, {})
            if too_old(posted, self.scraper_input.hours_old):
                return None
            details |= {name: value for name, value in page.items() if value}

        labels = {label.type: label.label for label in job.placeholders}
        # e.g. "Hybrid - Pune, Bengaluru", "Remote", "India"
        work_mode, _, city = labels["location"].rpartition(" - ")
        if city == "Remote":
            work_mode = "Remote"

        return JobPost(
            id=f"nk-{job_id}",
            title=job.title,
            company=job.companyName,
            company_url=f"{self.base_url}/{job.staticUrl}" if job.staticUrl else None,
            location=Location(
                city=None if city in ("Remote", "India") else city,
                country=Country.INDIA,
            ),
            job_url=self.base_url + job.jdURL,
            date_posted=utc_date(posted),
            is_remote=work_mode == "Remote",
            work_from_home_type=work_mode or "Work from office",
            **self._parse_salary(job.salaryDetail, labels["salary"]).model_dump(),
            company_logo=job.logoPathV3,
            skills=job.tagsAndSkills.split(",") if job.tagsAndSkills else None,
            experience_range=job.experienceText,
            company_rating=job.AggregateRating,
            company_reviews_count=job.ReviewsCount,
        ).model_copy(update=details)

    @staticmethod
    def _shared_fields(job: Shared) -> dict[str, object]:
        """The fields a search row and a job page both carry."""
        if job.jobType == "internship":
            job_type = [JobType.INTERNSHIP]
        elif job.employmentType is None:
            raise ValueError("no employment type")
        else:
            parts = job.employmentType.split(", ")
            job_type = [
                job_type_labels[part] for part in parts if part in job_type_labels
            ]
        return {
            "job_type": job_type or None,
            "vacancy_count": job.vacancy or None,
            "job_url_direct": job.applyRedirectUrl or None,
        }

    @staticmethod
    def _parse_salary(salary: Salary, label: str) -> Compensation:
        if not salary.hideSalary:
            return Compensation(
                interval=CompensationInterval.YEARLY,
                min_amount=salary.minimumSalary,
                max_amount=salary.maximumSalary,
                currency=salary.currency,
            )
        if stipend := re.fullmatch(r"([\d,]+)/month", label):
            amount = float(stipend[1].replace(",", ""))
            return Compensation(
                interval=CompensationInterval.MONTHLY,
                min_amount=amount,
                max_amount=amount,
                currency="INR",
            )
        return Compensation()

    def _fetch_details(self, job_id: str) -> tuple[float, dict[str, object]] | None:
        try:
            response = self.session.get(
                f"{self.job_page_url}/{job_id}",
                headers=job_page_headers | {"nkparam": generate_nkparam(job_id)},
            )
            if response.status_code == 406:
                raise ValueError("response status code 406: rate limited")
            check_status(response)
            job = JobDetails.model_validate(response.json()["jobDetails"])
            posted = datetime.strptime(job.createdDate, "%Y-%m-%d %H:%M:%S")
            fields = description_fields(
                job.description, self.scraper_input.description_format
            )
            details = self._shared_fields(job) | {
                **fields,
                "company_industry": job.industry,
                "job_function": job.functionalArea,
                "company_description": plain_converter(job.details),
                "company_addresses": job.address or None,
            }
            return posted.replace(tzinfo=india_time).timestamp(), details
        except Exception as e:
            self.warn(f"job {job_id}: {e}")
            return None

    def fetch_job(self, job_id: str) -> JobPost | None:
        """One job by id (with or without the nk- prefix).

        Warms the session with a search call first (v4 answers 303 to
        cold sessions, as during scrape), then reads the v4 payload:
        _process_job handles it when the payload matches the search
        row model, with a manual fallback from payload fields.
        """
        raw_id = job_id[3:] if job_id.startswith("nk-") else job_id
        if not raw_id.isdigit():
            self.warn(f"job '{job_id}' not found")
            return None
        if type(self)._rate_limited_until > time.time():
            self.warn(
                f"job '{job_id}': rate limited, retry after "
                f"{math.ceil(type(self)._rate_limited_until - time.time())}s"
            )
            return None
        self._get_session()
        # Warm + v4 retry cycle: a throttled warm search (406) leaves
        # the session cold and v4 answers 303, so retry the pair with
        # fresh nkparams (as scrape retries do, round 12).
        payload: dict[str, object] = {}
        for attempt in range(3):
            try:
                self.session.get(
                    self.search_url,
                    params={**self._search_params(), "pageNo": 1},
                    headers=headers | gid_header | {"nkparam": generate_nkparam("srp")},
                )
                response = self.session.get(
                    f"{self.job_page_url}/{raw_id}",
                    headers=job_page_headers | {"nkparam": generate_nkparam(raw_id)},
                )
                if response.status_code in (429, 503):
                    wait = _retry_after_seconds(response) or 30.0 * (2**attempt)
                    type(self)._rate_limited_until = time.time() + wait
                    if attempt == 2:
                        self.warn(
                            f"job '{job_id}': rate limited, retry after "
                            f"{math.ceil(wait)}s"
                        )
                        return None
                    time.sleep(min(wait, 900.0))
                    continue
                check_status(response)
                payload = response.json().get("jobDetails") or {}
                if payload.get("title"):
                    break
            except Exception as e:
                if attempt == 2:
                    self.warn(f"job '{job_id}': {e}")
                    return None
                time.sleep(random.uniform(*self.delay))
        if not payload.get("title"):
            self.warn(f"job '{job_id}' not found")
            return None
        fetched = self._fetch_details(raw_id)
        try:
            post = self._process_job(payload)
        except Exception:
            post = None
        if post is not None:
            if fetched:
                post = post.model_copy(update=fetched[1])
            return post
        if not fetched:
            return None
        posted, fields = fetched
        jd_url = payload.get("jdURL")
        return JobPost(
            id=f"nk-{raw_id}",
            title=str(payload.get("title") or ""),
            company=str(payload.get("companyName") or "") or None,
            location=Location(country=Country.INDIA),
            job_url=f"{self.base_url}{jd_url}"
            if jd_url
            else f"{self.job_page_url}/{raw_id}",
            date_posted=utc_date(posted),
        ).model_copy(
            update={k: v for k, v in fields.items() if k in JobPost.model_fields}
        )
