from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from datetime import date
from enum import Enum

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FilePath,
    field_validator,
    model_serializer,
    model_validator,
)


class JobType(Enum):
    FULL_TIME = "fulltime"
    PART_TIME = "parttime"
    CONTRACT = "contract"
    TEMPORARY = "temporary"
    INTERNSHIP = "internship"
    PER_DIEM = "perdiem"
    OTHER = "other"
    VOLUNTEER = "volunteer"


class Country(Enum):
    ARGENTINA = "argentina"
    AUSTRALIA = "australia"
    AUSTRIA = "austria"
    BAHRAIN = "bahrain"
    BELGIUM = "belgium"
    BRAZIL = "brazil"
    CANADA = "canada"
    CHILE = "chile"
    CHINA = "china"
    COLOMBIA = "colombia"
    COSTARICA = "costa rica"
    CZECHREPUBLIC = "czech republic"
    DENMARK = "denmark"
    ECUADOR = "ecuador"
    EGYPT = "egypt"
    FINLAND = "finland"
    FRANCE = "france"
    GERMANY = "germany"
    GREECE = "greece"
    HONGKONG = "hong kong"
    HUNGARY = "hungary"
    INDIA = "india"
    INDONESIA = "indonesia"
    IRELAND = "ireland"
    ISRAEL = "israel"
    ITALY = "italy"
    JAPAN = "japan"
    KUWAIT = "kuwait"
    LUXEMBOURG = "luxembourg"
    MALAYSIA = "malaysia"
    MEXICO = "mexico"
    MOROCCO = "morocco"
    NETHERLANDS = "netherlands"
    NEWZEALAND = "new zealand"
    NIGERIA = "nigeria"
    NORWAY = "norway"
    OMAN = "oman"
    PAKISTAN = "pakistan"
    PANAMA = "panama"
    PERU = "peru"
    PHILIPPINES = "philippines"
    POLAND = "poland"
    PORTUGAL = "portugal"
    QATAR = "qatar"
    ROMANIA = "romania"
    SAUDIARABIA = "saudi arabia"
    SINGAPORE = "singapore"
    SOUTHAFRICA = "south africa"
    SOUTHKOREA = "south korea"
    SPAIN = "spain"
    SWEDEN = "sweden"
    SWITZERLAND = "switzerland"
    TAIWAN = "taiwan"
    THAILAND = "thailand"
    TURKEY = "türkiye"
    UKRAINE = "ukraine"
    UNITEDARABEMIRATES = "united arab emirates"
    UK = "uk"
    USA = "usa"
    URUGUAY = "uruguay"
    VENEZUELA = "venezuela"
    VIETNAM = "vietnam"

    @classmethod
    def _missing_(cls, value: object) -> Country | None:
        name = str(value).strip().lower()
        name = country_aliases.get(name, name)
        return next((country for country in cls if country.value == name), None)


country_aliases = {
    "czechia": "czech republic",
    "turkey": "türkiye",
    "uae": "united arab emirates",
    "united kingdom": "uk",
    "us": "usa",
    "united states": "usa",
}


class Location(BaseModel):
    country: Country | str | None = None
    city: str | None = None
    state: str | None = None

    def display_location(self) -> str:
        parts = [self.city, self.state]
        country = self.country
        if isinstance(country, str):
            text = country
            try:
                country = Country(text)
            except ValueError:
                parts.append(text)
        if isinstance(country, Country):
            name = country.value
            parts.append(name.upper() if name in ("usa", "uk") else name.title())
        return ", ".join(part for part in parts if part and part.strip())


class CompensationInterval(Enum):
    YEARLY = "yearly"
    MONTHLY = "monthly"
    WEEKLY = "weekly"
    DAILY = "daily"
    HOURLY = "hourly"


annual_factor = {"hourly": 2080, "daily": 260, "weekly": 52, "monthly": 12, "yearly": 1}


class Compensation(BaseModel):
    interval: CompensationInterval | None = None
    min_amount: float | None = None
    max_amount: float | None = None
    currency: str | None = None


class DescriptionFormat(Enum):
    MARKDOWN = "markdown"
    HTML = "html"
    PLAIN = "plain"


class JobPost(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = None
    site: str | None = None
    job_url: str
    job_url_direct: str | None = None
    title: str
    company: str | None = None
    location: Location | None = None
    date_posted: date | None = None
    job_type: list[JobType] | None = None
    salary_source: str | None = None
    interval: CompensationInterval | None = None
    min_amount: float | None = None
    max_amount: float | None = None
    currency: str | None = None
    is_remote: bool | None = None
    job_level: str | None = None
    job_function: str | None = None
    listing_type: str | None = None
    emails: list[str] | None = None
    description: str | None = None
    company_industry: str | None = None
    company_url: str | None = None
    company_logo: str | None = None
    company_url_direct: str | None = None
    company_addresses: str | None = None
    company_num_employees: str | None = None
    company_revenue: str | None = None
    company_description: str | None = None
    skills: list[str] | None = None
    experience_range: str | None = None
    company_rating: float | None = None
    company_reviews_count: int | None = None
    vacancy_count: int | None = None
    work_from_home_type: str | None = None
    benefits: list[str] | None = None

    @model_serializer
    def _row(self) -> dict[str, object]:
        def text(value: object) -> object:
            if isinstance(value, Location):
                return value.display_location()
            if isinstance(value, list):
                return (
                    ", ".join(v.value if isinstance(v, Enum) else v for v in value)
                    or None
                )
            if isinstance(value, Enum):
                return str(value.value)
            return value

        row = {name: text(getattr(self, name)) for name in type(self).model_fields}
        has_pay = self.min_amount or self.max_amount
        row["salary_source"] = (
            (self.salary_source or "direct_data") if has_pay else None
        )
        return row

    def annualised(self) -> JobPost:
        if self.interval in (None, CompensationInterval.YEARLY):
            return self
        factor = annual_factor[self.interval.value]
        return self.model_copy(
            update={
                "interval": CompensationInterval.YEARLY,
                "min_amount": None
                if self.min_amount is None
                else round(self.min_amount * factor, 2),
                "max_amount": None
                if self.max_amount is None
                else round(self.max_amount * factor, 2),
            }
        )


class WorkMode(Enum):
    """Where the work is done. Boards use their own words for these; each
    scraper maps them (see docs/advanced-filters/sites/)."""

    ON_SITE = "on_site"
    REMOTE = "remote"
    HYBRID = "hybrid"


class Seniority(Enum):
    """Role seniority as boards label it. Not the same as years of
    experience: use experience_min/max for years where a board supports it."""

    NO_EXPERIENCE = "no_experience"
    ENTRY = "entry"
    MID = "mid"
    SENIOR = "senior"
    EXECUTIVE = "executive"


class Site(Enum):
    LINKEDIN = "linkedin"
    INDEED = "indeed"
    ZIP_RECRUITER = "zip_recruiter"
    GLASSDOOR = "glassdoor"
    GOOGLE = "google"
    BAYT = "bayt"
    NAUKRI = "naukri"
    BDJOBS = "bdjobs"
    HELLOWORK = "hellowork"
    SEEK = "seek"
    WELLFOUND = "wellfound"
    HIRIST = "hirist"
    CUTSHORT = "cutshort"
    GOOGLE_CAREERS = "google_careers"
    INSTAHYRE = "instahyre"


class ScraperInput(BaseModel):
    # Wellfound/Hirist/CutShort/GoogleCareers/Instahyre are opt-in like
    # Google: explicit site_name only, never part of the default search.
    site_name: list[Site] = Field(
        [
            site
            for site in Site
            if site
            not in (
                Site.GOOGLE,
                Site.WELLFOUND,
                Site.HIRIST,
                Site.CUTSHORT,
                Site.GOOGLE_CAREERS,
                Site.INSTAHYRE,
            )
        ],
        min_length=1,
    )
    search_term: str | None = None
    google_search_term: str | None = None

    location: str | None = None
    country_indeed: Country = Country.USA
    distance: int | None = Field(None, ge=0)
    is_remote: bool = False
    # Advanced filters (see docs/advanced-filters/). Every board honours a
    # different subset; a scraper warns about the ones it ignores instead of
    # dropping them silently, and scrape_jobs post-filters the rest where a
    # board exposes the data without accepting it as a search parameter.
    # work_mode supersedes the legacy is_remote flag when both are set.
    work_mode: list[WorkMode] | None = None
    seniority: list[Seniority] | None = None
    experience_min: int | None = Field(None, ge=0)
    experience_max: int | None = Field(None, ge=0)
    # Annual amounts in the listing's own currency (no FX conversion).
    salary_min: float | None = Field(None, ge=0)
    salary_max: float | None = Field(None, ge=0)
    # Boards disagree on jobs with undisclosed pay (some include them in
    # salary filters, some exclude them); this only governs our post-filter.
    salary_include_undisclosed: bool = False
    # Post-filter only: every skill must appear in the job's skills/description.
    required_skills: list[str] | None = None
    # Post-filter only: drop jobs whose title contains any of these words.
    exclude_title_keywords: list[str] | None = None
    # Board taxonomy ids (SEEK classifications, Bayt industries, ...).
    # Use list_filter_options to discover valid ids per board.
    classification_ids: list[str] | None = None
    industry_ids: list[str] | None = None
    department_ids: list[str] | None = None
    company_names: list[str] | None = None
    company_ids: list[str] | None = None
    min_company_rating: float | None = Field(None, ge=0, le=5)
    # Only BDJobs exposes an application-deadline filter today (probed);
    # other boards warn when it is set.
    deadline_within_days: int | None = Field(None, ge=1)
    # Employer-size bands 1-5 (board-specific meanings; Glassdoor native).
    company_sizes: list[int] | None = None
    # Education levels: high_school, associate, bachelor, master, doctoral.
    # Indeed native (attribute codes), Glassdoor via detail-view label;
    # other boards warn.
    education: list[str] | None = None
    # Employer organization types: government, semi_government, ngo,
    # private, international, other. BDJobs only today (probed); others warn.
    organization_types: list[str] | None = None
    # Result ordering where a board supports it: relevance (the default),
    # date_desc, date_asc. Glassdoor only today (date_desc probed);
    # other boards warn.
    sort_by: str | None = None
    # Jobs open to a gender: male/female. Native on BDJobs (gender=M/F)
    # and Bayt (jb_gender_int) today (probed round 14); others warn.
    gender: list[str] | None = None
    # Drop cross-board duplicates (same job syndicated on several
    # boards): conservative key of normalized title+company+location+
    # date. Opt-in because distinct openings can share all four.
    dedupe: bool = False
    # Jobs with under 10 applicants. LinkedIn native (f_EA, verified
    # honoured guest-side round 15); other boards warn.
    under_10_applicants: bool = False
    job_type: JobType | None = None
    easy_apply: bool | None = None
    offset: int = Field(0, ge=0)
    fetch_description: bool = False
    linkedin_fetch_description: bool = False
    """Deprecated since 1.2.0: use fetch_description; will be removed in 2.0."""
    linkedin_company_ids: list[int] | None = None
    description_format: DescriptionFormat = DescriptionFormat.MARKDOWN

    results_wanted: int = Field(15, ge=1)
    hours_old: int | None = Field(None, ge=0)
    enforce_annual_salary: bool = False
    proxies: list[str] = []
    ca_cert: FilePath | None = None
    user_agent: str | None = None
    verbose: int = Field(1, ge=0, le=2)

    @field_validator("site_name", "proxies", mode="before")
    @classmethod
    def _one_or_several(cls, value: object) -> object:
        return [value] if isinstance(value, (str, Enum)) else value

    # Same single-value convenience for the advanced filter lists, so callers
    # (CLI flags, simple scripts) can pass one value instead of a list.
    @field_validator(
        "work_mode",
        "seniority",
        "required_skills",
        "exclude_title_keywords",
        "classification_ids",
        "industry_ids",
        "department_ids",
        "company_names",
        "company_ids",
        "company_sizes",
        "education",
        "organization_types",
        "gender",
        mode="before",
    )
    @classmethod
    def _one_filter_or_several(cls, value: object) -> object:
        return [value] if isinstance(value, (str, Enum, int)) else value

    @model_validator(mode="after")
    def _merge_linkedin_fetch_description(self) -> ScraperInput:
        if self.linkedin_fetch_description:
            self.fetch_description = True
        return self

    @model_validator(mode="after")
    def _check_filter_ranges(self) -> ScraperInput:
        if (
            self.salary_min is not None
            and self.salary_max is not None
            and self.salary_max < self.salary_min
        ):
            raise ValueError("salary_max must be >= salary_min")
        if (
            self.experience_min is not None
            and self.experience_max is not None
            and self.experience_max < self.experience_min
        ):
            raise ValueError("experience_max must be >= experience_min")
        if self.company_sizes and any(
            size < 1 or size > 5 for size in self.company_sizes
        ):
            raise ValueError("company_sizes values must be between 1 and 5")
        if self.education and any(
            level not in ("high_school", "associate", "bachelor", "master", "doctoral")
            for level in self.education
        ):
            raise ValueError(
                "education values must be high_school, associate, bachelor, master or doctoral"
            )
        if self.organization_types and any(
            kind
            not in (
                "government",
                "semi_government",
                "ngo",
                "private",
                "international",
                "other",
            )
            for kind in self.organization_types
        ):
            raise ValueError(
                "organization_types values must be government, semi_government, "
                "ngo, private, international or other"
            )
        if self.sort_by is not None and self.sort_by not in (
            "relevance",
            "date_desc",
            "date_asc",
        ):
            raise ValueError("sort_by must be relevance, date_desc or date_asc")
        if self.gender and any(g not in ("male", "female") for g in self.gender):
            raise ValueError("gender values must be male or female")
        return self

    def effective_work_modes(self) -> list[WorkMode]:
        """work_mode when set, else the legacy is_remote flag as remote-only."""
        if self.work_mode:
            return list(dict.fromkeys(self.work_mode))
        return [WorkMode.REMOTE] if self.is_remote else []


class Scraper(ABC):
    scraper_input: ScraperInput

    def __init__(self) -> None:
        self.log = logging.getLogger(type(self).__module__)
        self.error: str | None = None
        self.warnings: list[str] = []

    def fail(self, message: str) -> None:
        self.log.error(message)
        self.error = message

    def warn(self, message: str) -> None:
        self.log.warning(message)
        if message not in self.warnings:
            self.warnings.append(message)

    @abstractmethod
    def scrape(self, scraper_input: ScraperInput) -> list[JobPost]: ...

    def fetch_job(self, job_id: str) -> JobPost | None:
        """One job by board id/URL (see MCP get_job). Boards override
        this with their detail endpoint; default is unsupported."""
        self.warn("fetching a single job isn't supported on this board")
        return None
