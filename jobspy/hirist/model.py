from typing import Any

from pydantic import BaseModel


class Tag(BaseModel):
    name: str | None = None
    isMandatory: bool | None = None


class LocationRef(BaseModel):
    id: int | None = None
    name: str | None = None


class AmbitionBox(BaseModel):
    reviewsCount: int | None = None
    # Employee range + industry for company-size/industry post-filters
    # (round 17: present on sampled rows, e.g. "501-1000").
    totalEmployeesIndia: str | None = None
    aggregateRating: float | None = None
    primaryIndustry: str | None = None


class CompanyData(BaseModel):
    companyId: int | None = None
    companyName: str | None = None
    logo: str | None = None
    logoPath: str | None = None
    ambitionBoxInfo: AmbitionBox | None = None


class Job(BaseModel):
    id: int
    title: str | None = None
    jobDetailUrl: str | None = None
    locations: list[LocationRef] | None = None
    workFromHome: int | None = None
    min: int | None = None
    max: int | None = None
    minSal: float | None = None
    maxSal: float | None = None
    hideSal: int | None = None
    tags: list[Tag] | None = None
    companyData: CompanyData | None = None
    minRatingAb: float | None = None
    premium: int | None = None
    confidential: int | None = None
    createdTimeMs: int | None = None
    categoryId: int | None = None
    functionalArea: Any = None
    industry: Any = None
    # Full JD HTML — present only on /job/detail payloads (round 17).
    introText: str | None = None


class SearchResponse(BaseModel):
    data: list[Job] | None = None
    totalJobs: int | None = None
    totalPages: int | None = None
    hasMore: bool | None = None
    page: int | None = None
