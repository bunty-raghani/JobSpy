from __future__ import annotations

import html as _html
import json
import random
import re
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup, Tag
from pydantic import AliasPath, BaseModel, Field

from jobspy.hellowork.constant import (
    date_windows,
    description_headings,
    experience_bands,
    job_type_labels,
    job_type_params,
    jobs_per_page,
    km_per_mile,
    paris_time,
    pay_intervals,
    related_list,
    telework_params,
)
from jobspy.model import (
    Compensation,
    Country,
    JobPost,
    Location,
    Scraper,
    ScraperInput,
)
from jobspy.util import (
    TLSRotating,
    check_status,
    create_session,
    description_fields,
    utc_date,
)


def _experience_bands(low: int | None, high: int | None) -> list[str]:
    """HelloWork e-facet bands overlapping [low, high] (fresher = deb)."""
    low = low or 0
    if low == 0 and high == 0:
        return ["deb"]  # exact fresher request
    return [
        value
        for minimum, maximum, value in experience_bands
        if (maximum is None or maximum >= low)
        and (high is None or minimum <= high)
        and not (minimum == 0 and maximum == 0)
    ]


class JobPosting(BaseModel):
    description: str | None = None
    datePosted: str | None = None
    sameAs: str | None = Field(
        default=None, validation_alias=AliasPath("hiringOrganization", "sameAs")
    )
    industry: str | list[str] | None = None
    occupationalCategory: str | None = None
    skills: str | list[str] | None = None


class HelloWork(Scraper):
    base_url = "https://www.hellowork.com"
    search_url = f"{base_url}/fr-fr/emploi/recherche.html"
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
            # Retry transient failures before giving up (round 14).
            fetched = False
            for attempt in range(3):
                try:
                    response = self.session.get(
                        self.search_url, params=params | {"p": page}
                    )
                    check_status(response)
                    soup = BeautifulSoup(response.text, "html.parser")
                    cards = soup.select("li[data-id-storage-target=item]")
                    pager = soup.select_one("input[type=number][max]")
                    last_page = int(str(pager["max"])) if pager else page
                    fetched = True
                    break
                except Exception as e:
                    if attempt == 2:
                        self.fail(str(e))
                    else:
                        time.sleep(random.uniform(*self.delay))
            if not fetched:
                break

            new_cards = [
                card
                for card in cards
                if card.get("data-id-storage-item-id") not in seen
            ]
            seen.update(card.get("data-id-storage-item-id") for card in cards)
            for card in new_cards[skip if page == first_page else 0 :]:
                try:
                    job_post = self._process_job(card)
                except Exception as e:
                    self.log.warning(f"skipping job: {e}")
                    continue
                if job_post:
                    job_list.append(job_post)
                    if len(job_list) >= scraper_input.results_wanted:
                        break

            if not new_cards or page >= last_page:
                break
            page += 1

        return job_list

    def _search_params(self) -> dict[str, str | int | list[str]]:
        scraper_input = self.scraper_input
        params: dict[str, str | int | list[str] | None] = {
            "k": scraper_input.search_term,
            "l": scraper_input.location,
        }
        if scraper_input.location and scraper_input.distance is not None:
            params["ray"] = round(scraper_input.distance * km_per_mile)
        if hours_old := scraper_input.hours_old:
            params["d"] = next(
                (d for hours, d in date_windows if hours_old <= hours), None
            )
        job_type = scraper_input.job_type
        if job_type in job_type_params:
            params |= job_type_params[job_type]
        elif job_type:
            self.warn(f"job_type {job_type.value} isn't supported, ignoring it")
        # t takes a list of telework states (probed union counts).
        if modes := scraper_input.effective_work_modes():
            params["t"] = [state for mode in modes for state in telework_params[mode]]
        # e takes experience bands; repeated params OR them (round 17
        # card-set test: 87/88 repeated-e cards inside the singles'
        # union — bands overlap via multi-tagged jobs, which is why
        # pager totals looked inconsistent; the comma form is garbage,
        # 0/88). Details still refine exact range edges in
        # _process_job when the range spans several bands.
        if (
            scraper_input.experience_min is not None
            or scraper_input.experience_max is not None
        ):
            bands = _experience_bands(
                scraper_input.experience_min, scraper_input.experience_max
            )
            if bands:
                params["e"] = bands
        # msa is the minimum-salary slider (annual EUR; probed 60000 cut
        # 19522 -> 11747). so=true restricts to jobs showing a salary and
        # only has an effect together with msa (probed), so it is sent only
        # when undisclosed-salary jobs are not wanted. No maximum exists.
        if scraper_input.salary_min is not None:
            params["msa"] = int(scraper_input.salary_min)
            if not scraper_input.salary_include_undisclosed:
                params["so"] = "true"
        if scraper_input.salary_max is not None:
            self.warn("salary_max isn't supported, ignoring it")
        # HelloWork's sector/function facets are s= and f= (probed), which
        # map to our industry_ids/department_ids as board-specific slugs.
        if scraper_input.industry_ids:
            params["s"] = list(scraper_input.industry_ids)
        if scraper_input.department_ids:
            params["f"] = list(scraper_input.department_ids)
        for name in (
            "seniority",
            "classification_ids",
            "company_names",
            "company_ids",
            "deadline_within_days",
            "company_sizes",
            "education",
            "organization_types",
            "sort_by",
            "gender",
            "under_10_applicants",
        ):
            if getattr(scraper_input, name):
                self.warn(f"{name} isn't supported, ignoring it")
        if scraper_input.easy_apply:
            self.warn("easy_apply isn't supported, ignoring it")
        return {
            name: value for name, value in params.items() if value not in (None, "")
        }

    @staticmethod
    def _hours_old(age: str) -> int | None:
        """ "il y a 3 heures" -> 3, "il y a 2 jours" -> 48; None when the card gives no age"""
        if age == "moins d'une heure":
            return 0
        match = re.fullmatch(r"il y a (\d+) (heure|jour)s?", age)
        if not match:
            return None
        return int(match[1]) * (24 if match[2] == "jour" else 1)

    def _process_job(self, card: Tag) -> JobPost | None:
        analytics = card.select_one("div[data-cy=serpCard]")
        if analytics is None:
            raise ValueError("no card data")
        if related_list in analytics["data-analytics-values-param"]:
            return None
        hours = self._hours_old(card.find_all("div")[-1].get_text(strip=True))
        hours_old = self.scraper_input.hours_old
        if hours_old and (hours or 0) >= hours_old:
            return None

        job_id = str(card["data-id-storage-item-id"])
        link = card.select_one("a[data-cy=offerTitle]")
        if link is None:
            raise ValueError("no title link")
        label = str(link["aria-label"])
        title, *company = (p.get_text(strip=True) for p in link.select("h3 p, h3 span"))
        contract = card.select_one("div[data-cy=contractCard]")
        if contract is None or contract.parent is None:
            raise ValueError("no contract")
        names = [contract.get_text(strip=True)] + re.findall(r"temps \w+", label)
        job_types = [job_type_labels[name] for name in names if name in job_type_labels]
        salary = next(
            (
                compensation
                for tag in contract.parent.find_all("div")
                if (compensation := self._parse_salary(tag.get_text(strip=True)))
            ),
            Compensation(),
        )
        logo = card.select_one('img[src*="/img/entreprises/"]')
        location = card.select_one("div[data-cy=localisationCard]")
        if location is None:
            raise ValueError("no location")

        job_post = JobPost(
            id=f"hw-{job_id}",
            title=title,
            company="".join(company) or None,
            location=self._parse_location(location.get_text(strip=True)),
            job_url=f"{self.base_url}{link['href']}",
            date_posted=(
                utc_date(time.time() - hours * 3600) if hours is not None else None
            ),
            job_type=job_types or None,
            is_remote="Télétravail complet" in label,
            work_from_home_type=(
                "Remote"
                if "Télétravail complet" in label
                else "Hybrid"
                if "partiel" in label.lower() or "occasionnel" in label.lower()
                else None
            ),
            **salary.model_dump(),
            company_logo=str(logo["src"]) if logo else None,
        )
        # Details are also fetched when the experience range spans
        # several bands: the native repeated-e filter is a superset
        # (band edges), _fetch_details' experience_range refines it
        # exactly for the generic post-filter (rounds 12+17).
        if self.scraper_input.fetch_description or (
            (
                self.scraper_input.experience_min is not None
                or self.scraper_input.experience_max is not None
            )
            and len(
                _experience_bands(
                    self.scraper_input.experience_min,
                    self.scraper_input.experience_max,
                )
            )
            != 1
        ):
            details = self._fetch_details(job_id, job_post.job_url)
            job_post = job_post.model_copy(update=details)
        return job_post

    @staticmethod
    def _parse_location(text: str) -> Location:
        """ "Lyon 3e - 69" is a city and its department; anything else is kept as the site writes it"""
        city, _, department = text.rpartition(" - ")
        if re.fullmatch(r"\d{2,3}|2[AB]", department):
            return Location(city=city, state=department, country=Country.FRANCE)
        return Location(city=text)

    @staticmethod
    def _parse_salary(text: str) -> Compensation | None:
        """ "45 000 - 60 000 € / an", "12,31 € / heure", "66 000 - 85 000 USD / an" """
        number = r"\d[\d\s]*?(?:,\d+)?"
        match = re.fullmatch(
            rf"({number})(?: - ({number}))? ?(€|[A-Z]{{3}}) / (an|mois|jour|heure)",
            text,
        )
        if not match:
            return None
        low, high, currency, interval = match.groups()
        low, high = (
            float(re.sub(r"\s", "", amount).replace(",", "."))
            for amount in (low, high or low)
        )
        return Compensation(
            interval=pay_intervals[interval],
            min_amount=low,
            max_amount=high,
            currency="EUR" if currency == "€" else currency,
        )

    def fetch_job(self, job_id: str) -> JobPost | None:
        """One job by id (with or without hw- prefix) or emplois URL.
        Title from the page h1, company from the document title
        ("… - Recrutement par <Company> | Hellowork", probed round
        14); description/company fields via _fetch_details."""
        match = re.search(r"/emplois/(\d+)\.html", job_id)
        raw_id = match.group(1) if match else job_id.removeprefix("hw-")
        if not raw_id.isdigit():
            self.warn(f"job '{job_id}' not found")
            return None
        url = f"{self.base_url}/fr-fr/emplois/{raw_id}.html"
        self.session = create_session(
            TLSRotating(self.scraper_input.proxies), self.scraper_input
        )
        try:
            response = self.session.get(url)
            check_status(response)
            soup = BeautifulSoup(response.text, "html.parser")
            heading = soup.find("h1")
            title = heading.get_text(" ", strip=True) if heading else ""
            if not title:
                self.warn(f"job '{job_id}' not found")
                return None
            company_match = re.search(
                r"Recrutement par (.+?) \| Hellowork",
                soup.title.get_text() if soup.title else "",
            )
            company = (
                _html.unescape(company_match.group(1)).strip()
                if company_match
                else None
            )
        except Exception as e:
            self.warn(f"job '{job_id}': {e}")
            return None
        details = self._fetch_details(raw_id, url)
        return JobPost(
            id=f"hw-{raw_id}",
            title=title,
            company=company,
            job_url=url,
        ).model_copy(
            update={k: v for k, v in details.items() if k in JobPost.model_fields}
        )

    def _fetch_details(self, job_id: str, job_url: str) -> dict[str, object]:
        """The job page's schema.org JobPosting; its date is Paris time written as UTC,
        and its jobLocationType says TELECOMMUTE for hybrid jobs too."""
        try:
            response = self.session.get(job_url)
            check_status(response)
            soup = BeautifulSoup(response.text, "html.parser")
            posting = JobPosting()
            for script in soup.select('script[type="application/ld+json"]'):
                try:
                    data = json.loads(script.string or "")
                except ValueError:
                    continue
                if isinstance(data, dict) and data.get("@type") == "JobPosting":
                    posting = JobPosting.model_validate(data)
                    break
            html = posting.description
            if not html:
                section = next(
                    (
                        heading.find_parent("section")
                        for heading in soup.find_all("h2")
                        if heading.get_text(strip=True) in description_headings
                    ),
                    None,
                )
                if section:
                    for button in section.find_all("button"):
                        button.decompose()
                html = str(section) if section else None
            details = description_fields(html, self.scraper_input.description_format)
            if posting.datePosted:
                posted = datetime.fromisoformat(posting.datePosted.rstrip("Z"))
                posted = posted.replace(tzinfo=ZoneInfo(paris_time))
                posted = posted.astimezone(timezone.utc)
                details["date_posted"] = posted.date()
            experience = next(
                (
                    text.removeprefix("Exp. ")
                    for item in soup.find_all("li")
                    if (text := item.get_text(" ", strip=True)).startswith("Exp. ")
                ),
                None,
            )
            industry = posting.industry
            skills = posting.skills
            return details | {
                "company_url": posting.sameAs,
                "company_industry": (
                    ", ".join(industry) if isinstance(industry, list) else industry
                ),
                "job_function": posting.occupationalCategory,
                "skills": [skills] if isinstance(skills, str) else skills,
                "experience_range": experience,
            }
        except Exception as e:
            self.warn(f"job {job_id}: {e}")
            return {}
