from __future__ import annotations

import math
import random
import re
import time
from datetime import date
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from bs4.element import Tag
from requests import Response

from jobspy.linkedin.constant import (
    currencies,
    empty_page,
    headers,
    hourly_threshold,
    jobs_per_page,
    lower_limit,
    max_results,
    monthly_threshold,
    pay_intervals,
    salary_range,
    upper_limit,
)
from jobspy.linkedin.util import criteria, is_job_remote, parse_location
from jobspy.model import (
    Compensation,
    CompensationInterval,
    Country,
    JobPost,
    Location,
    Scraper,
    ScraperInput,
    Seniority,
    WorkMode,
    annual_factor,
)
from jobspy.util import (
    RequestsRotating,
    check_status,
    create_session,
    description_fields,
    get_enum_from_job_type,
    plain_converter,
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


# LinkedIn throttles the guest endpoint per IP with 429 (and its
# nonstandard 999 twin). The throttle clears after roughly a minute of
# quiet (upstream README; re-probed 2026-12-13: paced sequential calls
# succeed from an IP that 429s on bursts, and curl_cffi impersonation
# fared worse than plain requests, so the transport stays requests).
# Retries therefore escalate 5s/15s/45s — the previous flat 3-7s
# retries exhausted inside the throttle window and gave up.
_THROTTLE_STATUSES = {429, 999}
_THROTTLE_WAITS = (5.0, 15.0, 45.0)
_THROTTLE_CAP = 300.0


# Mirrors jobspy._SENIORITY_TOKENS (kept local to avoid a circular
# import: jobspy/__init__ imports this module first).
_SENIORITY_TOKENS = {
    Seniority.NO_EXPERIENCE: ("internship", "entry"),
    Seniority.ENTRY: ("entry", "associate", "internship"),
    Seniority.MID: ("mid", "associate"),
    Seniority.SENIOR: ("senior",),
    Seniority.EXECUTIVE: ("director", "executive", "vp", "chief", "partner"),
}


def _workplace_from_text(title: str, description: str | None) -> WorkMode | None:
    """Workplace mode from clear title/description phrases.

    Guest detail pages often omit the Workplace type criterion
    entirely (community-measured round 15), so strict phrases are the
    fallback signal: hybrid mentions first (they contain both remote
    and office words), then remote, then on-site. Vague perks
    ("flexibility to work from home") deliberately do not match.
    """
    text = f"{title} {(description or '')}".lower()
    if "hybrid" in text and ("role" in text or "position" in text or "work" in text):
        return WorkMode.HYBRID
    if re.search(r"\d+\s*days?\s+(a week\s+)?in the office", text):
        return WorkMode.HYBRID
    if any(
        phrase in text
        for phrase in (
            "fully remote",
            "remote-first",
            "remote position",
            "remote role",
            "100% remote",
        )
    ):
        return WorkMode.REMOTE
    if any(
        phrase in text
        for phrase in (
            "on-site position",
            "on-site role",
            "onsite position",
            "onsite role",
            "in-office position",
            "in-office role",
        )
    ):
        return WorkMode.ON_SITE
    return None


def _salary_sanity_warning(display: str, pay: Compensation) -> str | None:
    """Flag pay text that is almost certainly a unit-entry error on the post.

    A live page displayed "₹55.00/yr - ₹70.00/yr" for a 14+ year Principal
    role (2026-12-21); keeping the parsed figures without a warning led an
    agent to verify the page manually. Ordinary Indian annual pay is never
    under ₹10,000, so anything below that is surfaced in `warnings`.
    """
    if (
        not display.strip()
        or pay.currency != "INR"
        or pay.interval != CompensationInterval.YEARLY
        or pay.max_amount is None
        or pay.max_amount >= 10_000
    ):
        return None
    return (
        f"LinkedIn shows salary as '{display.strip()}', which is implausibly low "
        "per year and is likely a unit-entry error on the posting — verify the "
        "pay band with the recruiter"
    )


class LinkedIn(Scraper):
    base_url = "https://www.linkedin.com"
    delay = (3, 7)

    # Process-wide rate-limit cooldown (same pattern as Naukri): the
    # MCP server is long-lived, so a throttle seen by one scrape must
    # stop later scrapes from hammering inside the window — they fail
    # fast with the remaining wait instead of extending the throttle.
    _rate_limited_until: float = 0.0
    # Adaptive pacing state: _pace() sleeps delay * _delay_scale;
    # throttling doubles the scale (cap 4x), sustained success relaxes
    # it back toward 1x (community scrapers converge on the same shape).
    _delay_scale: float = 1.0
    _success_streak: int = 0

    def _pace(self) -> None:
        """Jittered pause between requests (pages and detail fetches)."""
        time.sleep(random.uniform(*self.delay) * self._delay_scale)

    def _note_throttle(self, wait: float) -> None:
        until = time.time() + wait
        if until > type(self)._rate_limited_until:
            type(self)._rate_limited_until = until
        self._delay_scale = min(self._delay_scale * 2, 4.0)
        self._success_streak = 0

    def _note_success(self) -> None:
        self._success_streak += 1
        if self._success_streak >= 10:
            self._success_streak = 0
            self._delay_scale = max(1.0, self._delay_scale / 2)

    def _get(self, url: str, params: dict[str, str | int] | None = None) -> Response:
        """GET with throttle-aware retries.

        429/999 responses honour Retry-After (capped) or escalate
        5s/15s/45s with jitter, and record the process-wide cooldown.
        Other statuses go through check_status; transport errors retry
        at the normal pace. Detail fetches degrade to {} on failure in
        the caller, so card-level jobs survive a throttled detail page.
        """
        last_error: Exception | None = None
        for attempt in range(4):
            try:
                response = (
                    self.session.get(url, params=params)
                    if params is not None
                    else self.session.get(url)
                )
            except Exception as e:
                last_error = e
                if attempt < 3:
                    time.sleep(random.uniform(*self.delay) * self._delay_scale)
                continue
            status = getattr(response, "status_code", 0)
            if status in _THROTTLE_STATUSES:
                wait = _retry_after_seconds(response)
                if wait is None:
                    wait = _THROTTLE_WAITS[min(attempt, len(_THROTTLE_WAITS) - 1)]
                wait = min(wait * random.uniform(0.9, 1.1), _THROTTLE_CAP)
                self._note_throttle(wait)
                last_error = ValueError(
                    f"response status code {status} (rate limited): retry "
                    f"after ~{math.ceil(wait)}s (use proxies for larger searches)"
                )
                if attempt < 3:
                    time.sleep(wait)
                continue
            check_status(response)
            self._note_success()
            return response
        assert last_error is not None
        raise last_error

    def scrape(self, scraper_input: ScraperInput) -> list[JobPost]:
        self.scraper_input = scraper_input
        remaining = type(self)._rate_limited_until - time.time()
        if remaining > 0:
            self.fail(
                f"response status code 429 (rate limited): retry after "
                f"{math.ceil(remaining)}s (no request sent; use proxies "
                "for larger searches)"
            )
            return []
        self._delay_scale = 1.0
        self._success_streak = 0
        self.session = create_session(
            RequestsRotating(scraper_input.proxies, clear_cookies=True),
            scraper_input,
            headers,
        )
        for name in ("is_remote", "job_type"):
            if getattr(scraper_input, name):
                self.warn(f"{name} isn't supported, ignoring it")
        # LinkedIn's public guest search ignores f_E/f_JT/f_WT/f_SB2 even
        # though the signed-in site accepts them (probed 2026-12-12: adding
        # f_E returned identical results). Only keywords/location/distance/
        # f_AL/f_C/f_TPR are honoured, so level/type filters can only be
        # post-filtered from job-page criteria (see scrape_jobs).
        # Work mode/seniority post-filter from job-page criteria; the
        # details are fetched automatically for those searches in
        # _process_job, so no manual fetch_description is needed.
        if scraper_input.work_mode:
            self.warn("work_mode is post-filtered from job-page workplace criteria")
        for name in (
            "experience_min",
            "experience_max",
            "classification_ids",
            "industry_ids",
            "department_ids",
            "company_names",
            "company_ids",
            "deadline_within_days",
            "company_sizes",
            "education",
            "organization_types",
            "sort_by",
            "gender",
        ):
            if getattr(scraper_input, name):
                self.warn(f"{name} isn't supported, ignoring it")
        params = self._search_params()
        job_list: list[JobPost] = []
        seen = set()
        first_start = start = scraper_input.offset
        page = 1

        while len(job_list) < scraper_input.results_wanted and start < max_results:
            if start > first_start:
                self._pace()
            self.log.info(f"search page: {page}")
            try:
                response = self._get(
                    f"{self.base_url}/jobs-guest/jobs/api/seeMoreJobPostings/search",
                    params={**params, "start": start},
                )
            except Exception as e:
                self.fail(str(e))
                break

            soup = BeautifulSoup(response.text, "html.parser")
            job_cards = soup.find_all(class_="base-search-card")
            if not job_cards:
                if response.text.strip() != empty_page:
                    self.fail("unexpected page with no jobs (blocked?)")
                elif start:
                    self.log.warning(
                        f"empty page at start={start} (the end of the results, or throttled)"
                    )
                break

            new_cards = []
            for job_card in job_cards:
                job_id = str(job_card.get("data-entity-urn", "")).split(":")[-1]
                if job_id and job_id not in seen:
                    seen.add(job_id)
                    new_cards.append((job_id, job_card))

            for job_id, job_card in new_cards:
                try:
                    job_post = self._process_job(job_card, job_id)
                except Exception as e:
                    self.log.warning(f"skipping job: {e}")
                    continue
                if job_post:
                    job_list.append(job_post)
                    if len(job_list) >= scraper_input.results_wanted:
                        break

            if not new_cards or len(job_cards) < jobs_per_page:
                break
            start += jobs_per_page
            page += 1

        return job_list

    def _search_params(self) -> dict[str, str | int]:
        scraper_input = self.scraper_input
        params: dict[str, str | int | None] = {
            "keywords": scraper_input.search_term,
            "location": scraper_input.location,
            "distance": scraper_input.distance,
        }
        if scraper_input.easy_apply:
            params["f_AL"] = "true"
        # f_EA (under 10 applicants) is one of the few filters the
        # guest endpoint still honours (probed round 15: 0/10 overlap
        # with unfiltered).
        if scraper_input.under_10_applicants:
            params["f_EA"] = "true"
        if scraper_input.linkedin_company_ids:
            params["f_C"] = ",".join(map(str, scraper_input.linkedin_company_ids))
        if scraper_input.hours_old:
            params["f_TPR"] = f"r{scraper_input.hours_old * 3600}"
        return {name: value for name, value in params.items() if value is not None}

    def _process_job(self, job_card: Tag, job_id: str) -> JobPost | None:
        title_tag = job_card.find("h3", class_="base-search-card__title")
        if title_tag is None:
            raise ValueError("no title")
        title = title_tag.get_text(strip=True)

        company_tag = job_card.find("h4", class_="base-search-card__subtitle")
        if company_tag is None:
            raise ValueError("no company")
        company_link = company_tag.find("a", href=True)
        location_tag = job_card.find("span", class_="job-search-card__location")
        if location_tag is None:
            raise ValueError("no location")
        location = parse_location(location_tag.text.strip())
        time_tag = job_card.find("time")
        try:
            date_posted = (
                date.fromisoformat(str(time_tag["datetime"])) if time_tag else None
            )
        except (TypeError, KeyError, ValueError):
            date_posted = None
        # Details (seniority/workplace criteria) are fetched when a
        # filter needs them, not only for descriptions (round 13).
        needs_details = (
            self.scraper_input.fetch_description
            or self.scraper_input.seniority
            or self.scraper_input.work_mode
        )
        job_details = self._fetch_details(job_id) if needs_details else {}

        # In-scrape seniority/work-mode filtering (round 15): the
        # generic post-filter in scrape_jobs would drop mismatches
        # after results_wanted raw jobs were collected, starving rare
        # matches (community-measured: contract roles took ~49 scans
        # for the first hit). Dropping known mismatches here lets the
        # paging loop scan further — scan budget decoupled from result
        # budget. Unknown criteria stay kept (generic engine notes).
        if self.scraper_input.seniority and (level := job_details.get("job_level")):
            if not any(
                token in str(level)
                for seniority_level in self.scraper_input.seniority
                for token in _SENIORITY_TOKENS[seniority_level]
            ):
                return None
        modes = self.scraper_input.effective_work_modes()
        if modes:
            workplace_text = str(job_details.get("work_from_home_type") or "")
            if not workplace_text:
                phrase_mode = _workplace_from_text(
                    title, str(job_details.get("description") or "")
                )
                if phrase_mode is not None:
                    workplace_text = {
                        WorkMode.REMOTE: "Remote",
                        WorkMode.HYBRID: "Hybrid",
                        WorkMode.ON_SITE: "Work from office",
                    }[phrase_mode]
                    job_details["work_from_home_type"] = workplace_text
            lowered = workplace_text.lower()
            actual = (
                WorkMode.HYBRID
                if "hybrid" in lowered
                else WorkMode.REMOTE
                if "remote" in lowered
                else WorkMode.ON_SITE
                if "office" in lowered or "on-site" in lowered or "onsite" in lowered
                else None
            )
            if actual is not None and actual not in modes:
                return None

        return JobPost(
            id=f"li-{job_id}",
            title=title,
            company=company_tag.get_text(strip=True),
            company_url=str(company_link["href"]).split("?")[0]
            if company_link
            else None,
            location=location,
            is_remote=is_job_remote(title, location),
            date_posted=date_posted,
            job_url=f"{self.base_url}/jobs/view/{job_id}",
        ).model_copy(update=job_details)

    def fetch_job(self, job_id: str) -> JobPost | None:
        """One job by id (with or without li- prefix) or jobs/view URL.

        Title/company/location come from the job page header; pay and
        criteria from _fetch_details (a second page fetch, as in
        scrape with fetch_description).
        """
        match = re.search(r"/jobs/view/(\d+)", job_id)
        raw_id = match.group(1) if match else job_id.removeprefix("li-")
        if not raw_id.isdigit():
            self.warn(f"job '{job_id}' not found")
            return None
        remaining = type(self)._rate_limited_until - time.time()
        if remaining > 0:
            self.warn(
                f"job '{job_id}': rate limited, retry after "
                f"~{math.ceil(remaining)}s (no request sent)"
            )
            return None
        self.session = create_session(
            RequestsRotating(self.scraper_input.proxies, clear_cookies=True),
            self.scraper_input,
            headers,
        )
        try:
            response = self._get(f"{self.base_url}/jobs/view/{raw_id}")
            soup = BeautifulSoup(response.text, "html.parser")
            title_tag = soup.select_one("h1.top-card-layout__title")
            title = title_tag.get_text(strip=True) if title_tag else ""
            if not title:
                self.warn(f"job '{job_id}' not found")
                return None
            company_tag = soup.select_one(".topcard__org-name-link")
            location_tag = soup.select_one(".topcard__flavor--bullet")
            location = (
                parse_location(location_tag.get_text(strip=True))
                if location_tag
                else Location()
            )
        except Exception as e:
            self.warn(f"job '{job_id}': {e}")
            return None
        details = self._fetch_details(raw_id)
        return JobPost(
            id=f"li-{raw_id}",
            title=title,
            company=company_tag.get_text(strip=True) if company_tag else None,
            company_url=(
                str(company_tag["href"]).split("?")[0] if company_tag else None
            ),
            location=location,
            is_remote=is_job_remote(title, location),
            job_url=f"{self.base_url}/jobs/view/{raw_id}",
        ).model_copy(update=details)

    @staticmethod
    def _parse_salary(text: str) -> Compensation:
        """ "$117,000.00/yr - $234,000.00/yr" """
        match = re.fullmatch(
            r"([^\d\s]+) ?([\d,]+\.\d\d)(/\w+) - [^\d\s]+ ?([\d,]+\.\d\d)/\w+",
            " ".join(text.split()),
        )
        if not match:
            return Compensation()
        currency, low, interval, high = match.groups()
        return Compensation(
            interval=pay_intervals.get(interval),
            min_amount=float(low.replace(",", "")),
            max_amount=float(high.replace(",", "")),
            currency=currencies.get(currency, currency),
        )

    @staticmethod
    def _guess_salary(description: str | None) -> Compensation:
        """The first "$min - $max" of the text; the interval from the size of the amounts"""
        match = salary_range.search(description or "")
        if not match:
            return Compensation()
        low, high = (float(match[i].replace(",", "")) for i in (1, 3))
        if match[2] or match[4]:
            low, high = (round(x * 1000, 2) if x < 1000 else x for x in (low, high))
        if low < 1:
            return Compensation()
        if low < hourly_threshold:
            interval, below = CompensationInterval.HOURLY, hourly_threshold
        elif low < monthly_threshold:
            interval, below = CompensationInterval.MONTHLY, monthly_threshold
        else:
            interval, below = CompensationInterval.YEARLY, upper_limit + 1
        factor = annual_factor[interval.value]
        if high >= below or not (
            lower_limit <= low * factor < high * factor <= upper_limit
        ):
            return Compensation()
        return Compensation(
            interval=interval, min_amount=low, max_amount=high, currency="USD"
        )

    def _fetch_details(self, job_id: str) -> dict[str, object]:
        """
        The job page's description, pay, logo and criteria; empty when the page can't be read
        """
        # Detail fetches are the burst source in a scrape (one per card
        # when descriptions/filters need them), so pace them like pages;
        # _get's throttle retries then degrade to {} (card-level job kept).
        self._pace()
        try:
            response = self._get(f"{self.base_url}/jobs/view/{job_id}")
        except Exception as e:
            self.warn(f"job {job_id}: {e}")
            return {}
        path = urlparse(response.url).path
        if not path.startswith("/jobs/view/"):
            self.warn(f"job {job_id}: redirected to {path}")
            return {}

        soup = BeautifulSoup(response.text, "html.parser")
        div_content = soup.find("div", class_="show-more-less-html__markup")
        if div_content:
            div_content.attrs.clear()
        html = div_content.prettify(formatter="html") if div_content else None
        fields = description_fields(html, self.scraper_input.description_format)
        logo_image = soup.find("img", class_="artdeco-entity-image")
        salary_tag = soup.find("div", class_="compensation__salary")
        employment_type = criteria(soup, "Employment type")
        job_type = (
            get_enum_from_job_type(employment_type.lower().replace("-", ""))
            if employment_type
            else None
        )
        job_level = criteria(soup, "Seniority level")
        salary_text = salary_tag.get_text() if salary_tag else ""
        pay = self._parse_salary(salary_text)
        sanity_warning = _salary_sanity_warning(salary_text, pay)
        if sanity_warning:
            self.warn(f"job {job_id}: {sanity_warning}")
        source = None
        if pay == Compensation() and self.scraper_input.country_indeed == Country.USA:
            pay, source = self._guess_salary(plain_converter(html)), "description"
        return {
            **fields,
            **pay.model_dump(),
            "salary_source": source,
            "job_type": [job_type] if job_type else None,
            "job_level": job_level.lower() if job_level else None,
            "job_function": criteria(soup, "Job function"),
            "company_industry": criteria(soup, "Industries"),
            # Present on some job pages; lets the work_mode post-filter tell
            # hybrid/on-site apart instead of guessing from the title.
            "work_from_home_type": criteria(soup, "Workplace type"),
            "company_logo": logo_image.get("data-delayed-url") if logo_image else None,
        }
