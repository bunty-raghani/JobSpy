from __future__ import annotations

import json
import random
import re
import time

from bs4 import BeautifulSoup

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
    get_enum_from_job_type,
    ldjson_fields,
    ldjson_jobposting,
    too_old,
    utc_date,
)
from jobspy.wellfound.constant import base_url

_REMOTE_KINDS = {
    "REMOTE": (WorkMode.REMOTE, "Remote"),
    "ONSITE": (WorkMode.ON_SITE, "Work from office"),
    "ONSITE_OR_REMOTE": (WorkMode.HYBRID, "Hybrid"),
}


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


def _parse_compensation(text: str | None) -> Compensation:
    """Wellfound compensation strings ("$130k – $210k • 0.05% – 0.2%").

    Only the cash range before the bullet is parsed; equity ignored.
    Amounts carry k/m suffixes; currency comes from the symbol.
    """
    if not text:
        return Compensation()
    cash = text.split("•")[0]
    amounts = re.findall(r"(\d+(?:\.\d+)?)\s*([kKmM])?", cash)
    values = [
        float(number) * {"k": 1_000, "m": 1_000_000}.get(suffix.lower(), 1)
        for number, suffix in amounts
    ]
    if not values:
        return Compensation()
    currency = (
        "USD"
        if "$" in cash
        else "EUR"
        if "€" in cash
        else "GBP"
        if "£" in cash
        else "INR"
        if "₹" in cash
        else None
    )
    return Compensation(
        interval=CompensationInterval.YEARLY,
        min_amount=values[0],
        max_amount=values[1] if len(values) > 1 else values[0],
        currency=currency,
    )


def _apollo_state(html: str) -> dict[str, object] | None:
    """The __NEXT_DATA__ Apollo cache dict from a Wellfound SSR page."""
    soup = BeautifulSoup(html, "html.parser")
    script = soup.find("script", id="__NEXT_DATA__")
    if script is None or not script.string:
        return None
    try:
        data = json.loads(script.string)
    except ValueError:
        return None
    apollo = ((data.get("props") or {}).get("pageProps") or {}).get("apolloState") or {}
    return apollo.get("data") if isinstance(apollo, dict) else None


class Wellfound(Scraper):
    delay = (2, 5)

    def scrape(self, scraper_input: ScraperInput) -> list[JobPost]:
        self.scraper_input = scraper_input
        # Guest surfaces (probed round 16): /role/{slug}, /role/r/{slug}
        # (remote-open), /role/l/{slug}/{loc}, /location/{loc}, /remote.
        # A term is required unless a location or remote-only search
        # selects another surface.
        if (
            not scraper_input.search_term
            and not scraper_input.location
            and scraper_input.effective_work_modes() != [WorkMode.REMOTE]
        ):
            self.warn("search_term (role) or location is required on Wellfound")
            return []
        self.session = create_session(TLSRotating(scraper_input.proxies), scraper_input)
        if scraper_input.company_names:
            self.warn("company_names is post-filtered on exact company name")
        if scraper_input.company_ids:
            self.warn("company_ids is post-filtered on startup id")
        for name in (
            "seniority",
            "classification_ids",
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
        job_list: list[JobPost] = []
        seen: set[object] = set()
        first_page = page = scraper_input.offset // 20 + 1
        skip = scraper_input.offset % 20

        while len(job_list) < scraper_input.results_wanted:
            if page > first_page:
                time.sleep(random.uniform(*self.delay))
            self.log.info(f"search page: {page}")
            fetched = False
            for attempt in range(3):
                try:
                    response = self.session.get(
                        self._search_url(page), allow_redirects=True
                    )
                    if response.status_code == 404:
                        self.warn(
                            f"role '{scraper_input.search_term}' not found on Wellfound"
                        )
                        return job_list
                    check_status(response)
                    apollo = _apollo_state(response.text)
                    if apollo is None:
                        raise ValueError("no Apollo state on Wellfound page")
                    entries = _listing_entries(apollo)
                    fetched = True
                    break
                except Exception as e:
                    if attempt == 2:
                        self.fail(str(e))
                    else:
                        time.sleep(random.uniform(*self.delay))
            if not fetched:
                break

            new_entries = [
                entry for entry in entries if entry["listing"].get("id") not in seen
            ]
            seen.update(entry["listing"].get("id") for entry in entries)
            for entry in new_entries[skip if page == first_page else 0 :]:
                job_post = self._process_job(entry["listing"], entry["startup"])
                if job_post:
                    job_list.append(job_post)
                    if len(job_list) >= scraper_input.results_wanted:
                        break

            last_page = entries_last_page(apollo or {})
            if not new_entries or page >= last_page:
                break
            page += 1

        return job_list

    def _search_url(self, page: int) -> str:
        slug = _slugify(self.scraper_input.search_term or "")
        location = self.scraper_input.location
        # Surface selection (probed round 16): remote-only role search
        # (/role/r/) is remote-open (incl. hybrid/untagged) — the
        # in-scrape kind filter still exact-filters to REMOTE.
        if slug and location:
            path = f"/role/l/{slug}/{_slugify(location)}"
        elif slug and self.scraper_input.effective_work_modes() == [WorkMode.REMOTE]:
            path = f"/role/r/{slug}"
        elif slug:
            path = f"/role/{slug}"
        elif location:
            path = f"/location/{_slugify(location)}"
        else:
            path = "/remote"
        return f"{base_url}{path}?page={page}"

    def _process_job(
        self, listing: dict[str, object], startup: dict[str, object]
    ) -> JobPost | None:
        posted_at = listing.get("liveStartAt")
        posted = utc_date(posted_at) if isinstance(posted_at, (int, float)) else None
        if too_old(
            posted_at if isinstance(posted_at, (int, float)) else 0,
            self.scraper_input.hours_old,
        ):
            return None
        company_name = str(startup.get("name") or "") or None
        if self.scraper_input.company_names and not _company_name_matches(
            company_name, self.scraper_input.company_names
        ):
            return None
        if self.scraper_input.company_ids and str(startup.get("id")) not in (
            self.scraper_input.company_ids
        ):
            return None
        remote_config = listing.get("remoteConfig")
        kind = ""
        if isinstance(remote_config, dict):
            kind = str(remote_config.get("kind") or "")
        kind_mode = _REMOTE_KINDS.get(str(kind).upper())
        modes = self.scraper_input.effective_work_modes()
        if kind_mode is not None and modes and kind_mode[0] not in modes:
            return None
        is_remote = bool(listing.get("remote")) or (
            kind_mode is not None and kind_mode[0] is WorkMode.REMOTE
        )
        locations = listing.get("locationNames") or []
        city = None
        if isinstance(locations, list) and locations:
            first = str(locations[0])
            city = None if first.lower() == "remote" else first
        size_raw = str(startup.get("companySize") or "")
        size_label = (
            size_raw.removeprefix("SIZE_").replace("_PLUS", "+").replace("_", "-")
            or None
        )
        exp_min = listing.get("yearsExperienceMin")
        exp_max = listing.get("yearsExperienceMax")
        if isinstance(exp_min, (int, float)) and isinstance(exp_max, (int, float)):
            experience_range = f"{exp_min:g}-{exp_max:g} years"
        elif isinstance(exp_min, (int, float)):
            experience_range = f"{exp_min:g}+ years"
        elif isinstance(exp_max, (int, float)):
            experience_range = f"{exp_max:g} years"
        else:
            experience_range = None
        job_type_raw = str(listing.get("jobType") or "")
        job_type = get_enum_from_job_type(job_type_raw.lower().replace("-", ""))
        slug = str(listing.get("slug") or "")
        job_id = str(listing.get("id") or "")
        description_html = listing.get("description") or listing.get(
            "descriptionSnippet"
        )
        return JobPost(
            id=f"wf-{job_id}" if job_id else None,
            title=str(listing.get("title") or ""),
            company=company_name,
            company_logo=str(startup.get("logoUrl") or "") or None,
            company_num_employees=size_label,
            location=Location(city=city),
            job_url=f"{base_url}/jobs/{job_id}-{slug}",
            date_posted=posted,
            job_type=[job_type] if job_type else None,
            is_remote=is_remote,
            work_from_home_type=kind_mode[1] if kind_mode else None,
            experience_range=experience_range,
            **_parse_compensation(str(listing.get("compensation") or "")).model_dump(),
        ).model_copy(
            update=description_fields(
                description_html if isinstance(description_html, str) else None,
                self.scraper_input.description_format,
            )
        )

    def fetch_job(self, job_id: str) -> JobPost | None:
        """One job by full URL or numeric id, from the job page's
        JSON-LD JobPosting (job pages carry no __NEXT_DATA__ Apollo
        cache — probed round 14: ld+json has title, hiringOrganization
        (name/logo/sameAs), employmentType, description, dates)."""
        if job_id.startswith("http"):
            url = job_id
        elif job_id.removeprefix("wf-").isdigit():
            url = f"{base_url}/jobs/{job_id.removeprefix('wf-')}"
        else:
            self.warn(f"job '{job_id}' not found")
            return None
        self.session = create_session(
            TLSRotating(self.scraper_input.proxies), self.scraper_input
        )
        try:
            response = self.session.get(url, allow_redirects=True)
            check_status(response)
            posting = ldjson_jobposting(response.text)
            if not posting or not posting.get("title"):
                self.warn(f"job '{job_id}' not found")
                return None
        except Exception as e:
            self.warn(f"job '{job_id}': {e}")
            return None
        match = re.search(r"/jobs/(\d+)", response.url)
        raw_id = match.group(1) if match else job_id.removeprefix("wf-")
        fields = ldjson_fields(posting)
        description_html = fields.pop("description_html", None)
        org = posting.get("hiringOrganization") or {}
        logo = org.get("logo") if isinstance(org, dict) else None
        return JobPost(
            id=f"wf-{raw_id}" if raw_id else None,
            job_url=response.url,
            title=str(fields.get("title") or ""),
            company_logo=str(logo) if logo else None,
        ).model_copy(
            update={
                **description_fields(
                    description_html if isinstance(description_html, str) else None,
                    self.scraper_input.description_format,
                ),
                **fields,
            }
        )


def _listing_entries(
    apollo: dict[str, object],
) -> list[dict[str, dict[str, object]]]:
    """(listing, startup) pairs in page order from a role page's Apollo
    cache: seoLandingPageJobSearchResults.startups refs ->
    StartupResult.highlightedJobListings refs."""
    results: dict[str, object] | None = None
    for key, value in apollo.items():
        if key.startswith("ROOT_QUERY") and isinstance(value, dict):
            talent = value.get("talent") or {}
            if isinstance(talent, dict):
                for sub_key, sub_value in talent.items():
                    if sub_key.startswith(
                        "seoLandingPageJobSearchResults("
                    ) and isinstance(sub_value, dict):
                        results = sub_value
    if not results:
        return []
    entries: list[dict[str, dict[str, object]]] = []
    startup_refs = results.get("startups")
    if not isinstance(startup_refs, list):
        return entries
    for startup_ref in startup_refs:
        if not isinstance(startup_ref, dict) or not startup_ref.get("__ref"):
            continue
        startup_obj = apollo.get(str(startup_ref["__ref"]))
        if not isinstance(startup_obj, dict):
            continue
        startup = startup_obj
        highlighted = startup.get("highlightedJobListings")
        if not isinstance(highlighted, list):
            continue
        for listing_ref in highlighted:
            if not isinstance(listing_ref, dict) or not listing_ref.get("__ref"):
                continue
            listing = apollo.get(str(listing_ref["__ref"])) or {}
            if isinstance(listing, dict):
                entries.append({"listing": listing, "startup": startup})
    return entries


def entries_last_page(apollo: dict[str, object]) -> int:
    for key, value in apollo.items():
        if key.startswith("ROOT_QUERY") and isinstance(value, dict):
            talent = value.get("talent") or {}
            if isinstance(talent, dict):
                for sub_key, sub_value in talent.items():
                    if sub_key.startswith(
                        "seoLandingPageJobSearchResults("
                    ) and isinstance(sub_value, dict):
                        page_count = sub_value.get("pageCount")
                        if isinstance(page_count, int) and page_count > 0:
                            return page_count
    return 1
