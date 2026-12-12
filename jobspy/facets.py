"""Discover a board's search filter options (ids, labels, counts).

Most boards' filter taxonomies use opaque numeric ids (Naukri department
109, SEEK classification 6281, ...), which nobody can guess. Four boards
expose their vocabulary without a login and are implemented here:

- Naukri: its search API response carries facet `clusters` with ids,
  labels and live counts for the current keyword/location search.
- HelloWork: the search page's facet form inputs carry the values
  (t= telework, e= experience, et= company type, f= functions, s= sectors).
- Bayt: the search page's facet links carry `filters[...][]=value` pairs.
- SEEK: its search `facets` object is empty (probed), so exact counts come
  from the separate `/api/jobsearch/v5/counts` endpoint and labels are
  aggregated from a broad first search page.
- Glassdoor: its `IndustriesAndSectorsQuery` returns all sector/industry
  ids live (job-function sgoc ids are documented in sites/glassdoor.md).
- Indeed: the SSR search page's facet model (explvl/education/taxo1
  skills/...) — option ids are Indeed's web param values for that facet.

Other boards raise ValueError instead of returning invented options; see
docs/advanced-filters/TODO.md for what is missing and why.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from jobspy.model import Country, ScraperInput, Site
from jobspy.util import TLSRotating, check_status, create_session

SUPPORTED_SITES = (
    "bayt",
    "bdjobs",
    "glassdoor",
    "hellowork",
    "indeed",
    "instahyre",
    "naukri",
    "seek",
    "zip_recruiter",
)


def _parse_naukri_clusters(
    data: dict[str, object],
) -> dict[str, list[dict[str, object]]]:
    """Naukri search response -> {facet key: [{id, label, count}]}."""
    clusters = data.get("clusters") or {}
    if not isinstance(clusters, dict):
        return {}
    order = data.get("clusterOrder") or list(clusters)
    facets: dict[str, list[dict[str, object]]] = {}
    for key in order if isinstance(order, list) else []:
        # promotedJobs holds job ids, not filter options.
        if key == "promotedJobs":
            continue
        options = [
            {
                "id": str(option.get("id")),
                "label": option.get("label"),
                "count": option.get("count"),
            }
            for option in clusters.get(key) or []
            if isinstance(option, dict) and option.get("id") is not None
        ]
        if options:
            facets[str(key)] = options
    return facets


def _naukri_facets(scraper_input: ScraperInput) -> dict[str, list[dict[str, object]]]:
    from jobspy.naukri import Naukri
    from jobspy.naukri.constant import gid_header, headers, search_params
    from jobspy.naukri.util import generate_nkparam

    session = create_session(TLSRotating(scraper_input.proxies), scraper_input)
    # Warm the session first (Akamai cookies; see Naukri._warm_session).
    try:
        session.get("https://www.naukri.com", timeout=30)
    except Exception:
        pass
    params: dict[str, str | int | list[str]] = {
        **search_params,
        "keyword": scraper_input.search_term or "",
        "k": scraper_input.search_term or "",
        "src": "jobsearchDesk",
        "nignbevent_src": "jobsearchDeskGNB",
        "latLong": "",
        "pageNo": 1,
    }
    if scraper_input.search_term:
        slug = re.sub(r"[^a-z0-9]+", "-", scraper_input.search_term.lower()).strip("-")
        if slug:
            params["seoKey"] = f"{slug}-jobs-1"
    if scraper_input.location:
        params["location"] = scraper_input.location
    response = session.get(
        Naukri.search_url,
        params=params,
        headers=headers | gid_header | {"nkparam": generate_nkparam("srp")},
    )
    check_status(response)
    return _parse_naukri_clusters(response.json())


def _parse_hellowork_facets(html: str) -> dict[str, list[dict[str, object]]]:
    """HelloWork search page -> facet input values with their labels."""
    soup = BeautifulSoup(html, "html.parser")
    facets: dict[str, list[dict[str, object]]] = {}
    seen: set[tuple[str, str]] = set()
    for name in ("t", "et", "e", "f", "s", "c"):
        for field in soup.find_all("input", attrs={"name": name}):
            value = field.get("value")
            if not isinstance(value, str) or not value or (name, value) in seen:
                continue
            seen.add((name, value))
            # HelloWork puts the text in a sibling <label for="input-id">;
            # other facet widgets wrap the input in their <label>.
            label = None
            field_id = field.get("id")
            if isinstance(field_id, str) and field_id:
                label = soup.find("label", attrs={"for": field_id})
            if label is None:
                label = field.find_parent("label")
            text = label.get_text(" ", strip=True) if label else ""
            text = re.sub(r"\s+", " ", text).strip()
            facets.setdefault(name, []).append({"id": value, "label": text or None})
    return facets


def _hellowork_facets(
    scraper_input: ScraperInput,
) -> dict[str, list[dict[str, object]]]:
    from jobspy.hellowork import HelloWork

    session = create_session(TLSRotating(scraper_input.proxies), scraper_input)
    params = {
        name: value
        for name, value in {
            "k": scraper_input.search_term,
            "l": scraper_input.location,
        }.items()
        if value
    }
    response = session.get(HelloWork.search_url, params=params)
    check_status(response)
    return _parse_hellowork_facets(response.text)


def _parse_bayt_facets(html: str) -> dict[str, list[dict[str, object]]]:
    """Bayt search page -> {filter name: [{id, label, count}]} from facet links."""
    soup = BeautifulSoup(html, "html.parser")
    facets: dict[str, list[dict[str, object]]] = {}
    seen: set[tuple[str, str]] = set()
    for link in soup.find_all("a", href=True):
        href = link.get("href")
        if not isinstance(href, str):
            continue
        query = parse_qs(urlparse(href).query)
        for key, values in query.items():
            match = re.fullmatch(r"filters\[([a-z0-9_]+)\]\[\]", key)
            if not match:
                continue
            facet = match.group(1)
            for value in values:
                if (facet, value) in seen:
                    continue
                seen.add((facet, value))
                label = link.get_text(" ", strip=True) or None
                # Counts sit in a sibling span like (123) next to the link.
                count: int | None = None
                parent = link.find_parent()
                if parent is not None:
                    digits = re.search(
                        r"\(([\d,]+)\)", parent.get_text(" ", strip=True)
                    )
                    if digits:
                        count = int(digits.group(1).replace(",", ""))
                facets.setdefault(facet, []).append(
                    {"id": value, "label": label, "count": count}
                )
    return facets


def _bayt_facets(scraper_input: ScraperInput) -> dict[str, list[dict[str, object]]]:
    from jobspy.bayt import Bayt

    bayt = Bayt()
    bayt.scraper_input = scraper_input
    bayt.country, bayt.city = Bayt._location(scraper_input.location)
    bayt.session = create_session(TLSRotating(scraper_input.proxies), scraper_input)
    response = bayt.session.get(bayt._search_url(1, False), allow_redirects=True)
    check_status(response)
    return _parse_bayt_facets(response.text)


def _parse_seek_facets(data: dict[str, object]) -> dict[str, list[dict[str, object]]]:
    """SEEK search response -> classification/subclassification ids seen.

    SEEK's own `facets` object is empty in v5 responses (probed), so ids
    are aggregated from the classifications on returned jobs. Counts are
    None: these are sampled from one page, not site totals.
    """
    facets: dict[str, list[dict[str, object]]] = {
        "classification": [],
        "subclassification": [],
    }
    seen: set[tuple[str, str]] = set()
    rows = data.get("data") or []
    if not isinstance(rows, list):
        return facets
    for row in rows:
        if not isinstance(row, dict):
            continue
        for entry in row.get("classifications") or []:
            if not isinstance(entry, dict):
                continue
            for facet, key in (
                ("classification", "classification"),
                ("subclassification", "subclassification"),
            ):
                node = entry.get(key)
                if not isinstance(node, dict) or not node.get("id"):
                    continue
                option_id = str(node["id"])
                if (facet, option_id) in seen:
                    continue
                seen.add((facet, option_id))
                facets[facet].append(
                    {"id": option_id, "label": node.get("description"), "count": None}
                )
    return {key: options for key, options in facets.items() if options}


# Locales per SEEK market for the counts/search endpoints (en-AU probed;
# the rest follow SEEK's site-locale pattern).
_SEEK_LOCALES = {
    "australia": "en-AU",
    "new zealand": "en-NZ",
    "hong kong": "en-HK",
    "thailand": "en-TH",
    "indonesia": "en-ID",
    "malaysia": "en-MY",
    "philippines": "en-PH",
    "singapore": "en-SG",
}

_SEEK_WORKTYPES = {
    "242": "Full time",
    "243": "Part time",
    "244": "Contract/Temp",
    "245": "Casual/Vacation",
}


def _merge_seek_counts(
    counts_data: dict[str, object],
    sample_facets: dict[str, list[dict[str, object]]],
) -> dict[str, list[dict[str, object]]]:
    """Exact SEEK counts (counts endpoint) labelled from a sampled page.

    The counts endpoint's `classification` items mix top-level and
    subclassification ids; the sampled page's labels decide which facet
    each id belongs to (ids unseen in the sample stay under classification
    with label None). Worktype labels are SEEK's UI strings (probed).
    """
    labels = {
        facet: {str(option["id"]): option.get("label") for option in options}
        for facet, options in sample_facets.items()
    }
    groups: dict[str, dict[str, object]] = {}
    raw_groups = counts_data.get("counts")
    if isinstance(raw_groups, list):
        for group in raw_groups:
            if isinstance(group, dict) and isinstance(group.get("items"), dict):
                groups[str(group.get("name"))] = group["items"]
    facets: dict[str, list[dict[str, object]]] = {
        "classification": [],
        "subclassification": [],
        "worktype": [],
    }
    for option_id, count in (groups.get("classification") or {}).items():
        facet = (
            "subclassification"
            if option_id in labels.get("subclassification", {})
            else "classification"
        )
        label = labels.get(facet, {}).get(option_id) or labels.get(
            "classification", {}
        ).get(option_id)
        facets[facet].append({"id": option_id, "label": label, "count": count})
    for option_id, count in (groups.get("worktype") or {}).items():
        facets["worktype"].append(
            {
                "id": option_id,
                "label": _SEEK_WORKTYPES.get(option_id),
                "count": count,
            }
        )
    # Sampled options the counts endpoint did not report keep count=None.
    counted = {
        (facet, option["id"]) for facet, options in facets.items() for option in options
    }
    for facet in ("classification", "subclassification"):
        for option in sample_facets.get(facet, []):
            if (facet, str(option["id"])) not in counted:
                facets[facet].append(option)
    return {key: options for key, options in facets.items() if options}


def _seek_facets(scraper_input: ScraperInput) -> dict[str, list[dict[str, object]]]:
    from jobspy.seek.constant import markets

    market = markets.get(scraper_input.country_indeed)
    if market is None:
        supported = ", ".join(sorted(country.value for country in markets))
        raise ValueError(
            f"SEEK market {scraper_input.country_indeed.value} isn't supported, "
            f"use one of: {supported}"
        )
    locale = _SEEK_LOCALES.get(scraper_input.country_indeed.value, "en-AU")
    session = create_session(TLSRotating(scraper_input.proxies), scraper_input)
    base_params = {
        "siteKey": market.site_key,
        "sourcesystem": "houston",
        "locale": locale,
        "keywords": scraper_input.search_term or "",
        "where": scraper_input.location or "",
    }
    # Exact counts come from the dedicated counts endpoint (probed live);
    # the search response's own `facets` object is always empty.
    counts_response = session.get(
        f"https://{market.domain}/api/jobsearch/v5/counts", params=base_params
    )
    check_status(counts_response)
    # Labels exist only on job rows, so sample pages (round 12: page 1
    # labelled 10/78 classification ids for one probe search, pages 2-3
    # lifted it to 28/78) until coverage completes or a full page adds
    # no new labels (plateau), capped at 10 pages.
    counts_data = counts_response.json()
    counted_ids: set[str] = set()
    counted_items: dict[str, object] = {}
    for group in counts_data.get("counts") or []:
        if isinstance(group, dict) and group.get("name") == "classification":
            items = group.get("items") or {}
            if isinstance(items, dict):
                counted_ids = set(items.keys())
                counted_items = items
    sampled: dict[str, list[dict[str, object]]] = {
        "classification": [],
        "subclassification": [],
    }
    seen_sampled: set[tuple[str, str]] = set()
    for page in range(1, 11):
        response = session.get(
            f"https://{market.domain}/api/jobsearch/v5/search",
            params={**base_params, "pageSize": 100, "page": page},
        )
        check_status(response)
        data = response.json()
        before = len(seen_sampled)
        for facet, options in _parse_seek_facets(data).items():
            for option in options:
                key = (facet, str(option["id"]))
                if key not in seen_sampled:
                    seen_sampled.add(key)
                    sampled.setdefault(facet, []).append(option)
        rows = data.get("data") or []
        labelled = {option_id for _, option_id in seen_sampled}
        if (
            not isinstance(rows, list)
            or len(rows) < 100
            or counted_ids <= labelled
            or len(seen_sampled) == before
        ):
            break
    # Targeted label resolution (round 16): ids the plateau sample never
    # saw (rare classifications) are looked up one by one — a search
    # filtered to that id returns rows carrying its exact label (probed
    # on the rarest ids; one request each, parent label included).
    # Capped so a nationwide counts response (426 ids) stays bounded;
    # failures keep label None and counts stay exact via the merge.
    labelled_ids = {option_id for _, option_id in seen_sampled}

    def _count_of(cid: str) -> float:
        value = counted_items.get(cid)
        return float(value) if isinstance(value, (int, float)) else 0.0

    missing = sorted(counted_ids - labelled_ids, key=_count_of)[:150]
    for cid in missing:
        try:
            targeted = session.get(
                f"https://{market.domain}/api/jobsearch/v5/search",
                params={**base_params, "classification": cid, "page": 1, "pageSize": 5},
            )
            check_status(targeted)
            for facet, options in _parse_seek_facets(targeted.json()).items():
                for option in options:
                    key = (facet, str(option["id"]))
                    if key not in seen_sampled:
                        seen_sampled.add(key)
                        sampled.setdefault(facet, []).append(option)
        except Exception:
            continue
    return _merge_seek_counts(counts_data, sampled)


# Glassdoor's own industries/sectors document (from its JS bundles via the
# omkarcloud/glassdoor-scraper project), verified live 2026-12-12.
GLASSDOOR_INDUSTRIES_QUERY = """
query IndustriesAndSectorsQuery {
  industries { industryId industryName parentSectorId }
  sectors { childIndustryIds sectorId sectorName }
}
"""


def _parse_glassdoor_industries(
    data: dict[str, object],
) -> dict[str, list[dict[str, object]]]:
    """IndustriesAndSectorsQuery data -> {sector, industry} options."""
    facets: dict[str, list[dict[str, object]]] = {"sector": [], "industry": []}
    sectors = data.get("sectors")
    for sector in sectors if isinstance(sectors, list) else []:
        if isinstance(sector, dict) and sector.get("sectorId") is not None:
            facets["sector"].append(
                {
                    "id": str(sector["sectorId"]),
                    "label": sector.get("sectorName"),
                    "count": None,
                }
            )
    industries = data.get("industries")
    for industry in industries if isinstance(industries, list) else []:
        if isinstance(industry, dict) and industry.get("industryId") is not None:
            facets["industry"].append(
                {
                    "id": str(industry["industryId"]),
                    "label": industry.get("industryName"),
                    "count": None,
                    "parent_sector_id": industry.get("parentSectorId"),
                }
            )
    return {key: options for key, options in facets.items() if options}


def _glassdoor_facets(
    scraper_input: ScraperInput,
) -> dict[str, list[dict[str, object]]]:
    from jobspy.glassdoor.constant import domains, headers

    domain = domains.get(scraper_input.country_indeed)
    if domain is None:
        supported = ", ".join(sorted(country.value for country in domains))
        raise ValueError(
            f"Glassdoor site {scraper_input.country_indeed.value} isn't "
            f"supported, use one of: {supported}"
        )
    session = create_session(TLSRotating(scraper_input.proxies), scraper_input, headers)
    # Glassdoor 403s a cold session; the search flow's location-autocomplete
    # call is what establishes the cookies the GraphQL POST needs.
    session.get(
        f"https://{domain}/autocomplete/location"
        "?locationTypeFilters=CITY,STATE,COUNTRY&caller=jobs&term="
    )
    response = session.post(
        f"https://{domain}/graph",
        json=[
            {
                "operationName": "IndustriesAndSectorsQuery",
                "variables": {},
                "query": GLASSDOOR_INDUSTRIES_QUERY,
            }
        ],
    )
    check_status(response)
    payload = response.json()
    data = payload[0].get("data") if isinstance(payload, list) and payload else None
    if not isinstance(data, dict):
        raise ValueError("Glassdoor industries query returned no data")
    facets = _parse_glassdoor_industries(data)
    # Job-function (sgoc) ids have no live discovery query; this table was
    # captured from Glassdoor by the omkarcloud/glassdoor-scraper project
    # (2026-09-26) and 1003/1007/1011 were verified honoured live here
    # (absurd sgocId returns zero jobs, probed 2026-12-12).
    facets["job_function"] = [
        {"id": str(function_id), "label": name, "count": None}
        for function_id, name in _GLASSDOOR_JOB_FUNCTIONS.items()
    ]
    return facets


# sgoc job-function ids -> labels (see _glassdoor_facets provenance note).
_GLASSDOOR_JOB_FUNCTIONS = {
    1001: "Administrative",
    1002: "Arts & Design",
    1003: "Business",
    1004: "Consulting",
    1005: "Customer Services & Support",
    1006: "Education",
    1007: "Engineering",
    1008: "Finance & Accounting",
    1009: "Healthcare",
    1010: "Human Resources",
    1011: "Information Technology",
    1012: "Legal",
    1013: "Marketing",
    1014: "Media & Communications",
    1015: "Military & Protective Services",
    1016: "Operations",
    1017: "Other",
    1018: "Product & Project Management",
    1019: "Research & Science",
    1020: "Retail & Food Services",
    1021: "Sales",
    1022: "Skilled Labor & Manufacturing",
    1023: "Transportation",
}


def _ziprecruiter_facets(
    scraper_input: ScraperInput,
) -> dict[str, list[dict[str, object]]]:
    """ZipRecruiter filter vocabularies (static, probed round 13).

    ZipRecruiter's search page exposes no facet-discovery endpoint or
    taxonomy ids (its refine_by_* set is salary/employment/location/
    experience/apply-type only), so the verified parameter values are
    returned as a static vocabulary with no counts. Ids are the values
    the corresponding JobSpy mappings send.
    """
    del scraper_input  # static vocabulary; no request needed
    from jobspy.ziprecruiter.constant import (
        experience_level_codes,
        location_type_codes,
    )

    experience_labels = {
        "no_experience": "No experience",
        "junior": "Junior",
        "mid": "Mid",
        "senior": "Senior",
    }
    location_labels = {
        "only_remote": "Remote only",
        "hybrid": "Hybrid",
        "no_remote": "On-site",
    }
    return {
        "employment_type": [
            {"id": kind, "label": label, "count": None}
            for kind, label in (
                ("full_time", "Full-time"),
                ("part_time", "Part-time"),
                ("contract", "Contract"),
                ("temporary", "Temporary"),
                ("internship", "Internship"),
                ("other", "Other"),
            )
        ],
        "location_type": [
            {"id": code, "label": location_labels[code], "count": None}
            for code in location_type_codes.values()
        ],
        "experience_level": [
            {"id": code, "label": experience_labels[code], "count": None}
            for code in experience_level_codes.values()
        ],
    }


def _bdjobs_facets(scraper_input: ScraperInput) -> dict[str, list[dict[str, object]]]:
    """BDJobs organization types (static list, probed 2026-12-12 round 7).

    BDJobs' API exposes no facet-discovery endpoint for these; the ids
    here are the unified `organization_types` values themselves (the
    numeric wire ids live in bdjobs/constant.py). Counts are the
    catalogue-wide totals probed that day (no keyword) where measured.
    """
    del scraper_input  # static vocabulary; no request needed
    labels = {
        "government": ("Government", None),
        "semi_government": ("Semi Government", 0),
        "ngo": ("NGO", 270),
        "private": ("Private Firm/Company", None),
        "international": ("International Agencies", 11),
        "other": ("Others", 1),
    }
    return {
        "organization_type": [
            {"id": kind, "label": label, "count": count}
            for kind, (label, count) in labels.items()
        ]
    }


def _parse_indeed_facets(html: str) -> dict[str, list[dict[str, object]]]:
    """Indeed SERP HTML -> {filterName: [{id, label, count}]}.

    The facet model is embedded as JSON-ish option objects in the page;
    each option carries its web param value in `paramValMap` (e.g.
    explvl=SENIOR_LEVEL, education=bachelor_degree, taxo1=EVPJU for the
    Java skill SUID), a display label and a live count. Ids are therefore
    Indeed's own web-param values for that facet, not unified-field values.
    """
    facets: dict[str, list[dict[str, object]]] = {}
    matches = list(re.finditer(r'"filterName":"([^"]+)"', html))
    for index, match in enumerate(matches):
        end = (
            matches[index + 1].start()
            if index + 1 < len(matches)
            else match.start() + 40000
        )
        segment = html[match.start() : min(end, match.start() + 40000)]
        options: list[dict[str, object]] = []
        seen: set[str] = set()
        for chunk in segment.split('"@class"')[1:]:
            label_match = re.search(r'"label":"([^"]+)"', chunk)
            param_match = re.search(r'"paramValMap":\{"[^"]+":"([^"]*)"\}', chunk)
            if not label_match or not param_match or not param_match.group(1):
                continue
            option_id = param_match.group(1)
            if option_id in seen:
                continue
            seen.add(option_id)
            count_match = re.search(r'"count":(\d+)', chunk)
            options.append(
                {
                    "id": option_id,
                    "label": label_match.group(1),
                    "count": int(count_match.group(1)) if count_match else None,
                }
            )
        if options:
            facets[match.group(1)] = options
    return facets


def _indeed_facets(scraper_input: ScraperInput) -> dict[str, list[dict[str, object]]]:
    from jobspy.indeed.constant import country_codes, subdomains

    country = scraper_input.country_indeed
    code = country_codes[country]
    host = f"{subdomains.get(country, code.lower())}.indeed.com"
    session = create_session(TLSRotating(scraper_input.proxies), scraper_input)
    response = session.get(
        f"https://{host}/jobs",
        params={
            name: value
            for name, value in {
                "q": scraper_input.search_term,
                "l": scraper_input.location,
            }.items()
            if value
        },
    )
    check_status(response)
    facets = _parse_indeed_facets(response.text)
    if "education" not in facets and country != Country.USA:
        # Non-US SSR facet models omit the education facet, but the
        # education attribute codes are global (verified GB/AU/IN,
        # round 12). Supplement the facet with US-shaped entries
        # (ids/labels mirror the US model; counts not fetched here).
        facets["education"] = [
            {"id": f"{level}_degree", "label": label, "count": None}
            for level, label in (
                ("high_school", "High school degree"),
                ("associate", "Associate degree"),
                ("bachelor", "Bachelor's degree"),
                ("master", "Master's degree"),
                ("doctoral", "Doctoral degree"),
            )
        ]
    try:
        # Merge the GraphQL facet counts (attributes/occupations/cities may
        # differ from the SSR facets and their keys are directly usable as
        # filter SUIDs). Best-effort only: Indeed answers INTERNAL for
        # un-narrowed US-wide facet queries, and the SSR facets above are
        # still accurate without this merge.
        facets.update(_indeed_graphql_facets(scraper_input))
    except Exception:
        pass
    return facets


# Indeed's own facets document (from its mobile app GraphQL, via the
# omkarcloud/indeed-scraper project), verified live 2026-12-12.
INDEED_FACETS_QUERY = """
query IndeedJobFacets($what: String, $location: JobSearchLocationInput, $limit: Int, $cursor: String, $sort: JobSearchSortOrder, $filters: [JobSearchFilterInput!], $intervals: [JobSearchDateFacetIntervalInput!]!, $top: Int) {
  jobSearch(what: $what, location: $location, limit: $limit, cursor: $cursor, sort: $sort, filters: $filters) {
    facets {
      dateOnIndeed(intervals: $intervals) { label count }
      attributes(top: $top) { key label count }
      occupations(top: $top) { key label count }
      location { city { key city admin1Code count } }
    }
  }
}
"""

INDEED_DATE_INTERVALS = [
    {"label": "last_24_hours", "start": "1d"},
    {"label": "last_3_days", "start": "3d"},
    {"label": "last_7_days", "start": "7d"},
    {"label": "last_14_days", "start": "14d"},
    {"label": "last_30_days", "start": "30d"},
    {"label": "all", "start": "36500d"},
]


def _parse_indeed_graphql_facets(
    data: dict[str, object],
) -> dict[str, list[dict[str, object]]]:
    """jobSearch.facets -> {attributes, occupations, location.city, dateOnIndeed}."""
    facets: dict[str, list[dict[str, object]]] = {}
    for facet in ("attributes", "occupations"):
        raw_options = data.get(facet)
        options = [
            {
                "id": str(option["key"]),
                "label": option.get("label"),
                "count": option.get("count"),
            }
            for option in (raw_options if isinstance(raw_options, list) else [])
            if isinstance(option, dict) and option.get("key") is not None
        ]
        if options:
            facets[facet] = options
    location = data.get("location")
    cities = location.get("city") if isinstance(location, dict) else None
    if isinstance(cities, list) and cities:
        facets["location.city"] = [
            {
                "id": str(city["key"]),
                "label": ", ".join(
                    part for part in (city.get("city"), city.get("admin1Code")) if part
                ),
                "count": city.get("count"),
            }
            for city in cities
            if isinstance(city, dict) and city.get("key") is not None
        ]
    raw_dates = data.get("dateOnIndeed")
    dates = [
        {
            "id": str(entry["label"]),
            "label": entry.get("label"),
            "count": entry.get("count"),
        }
        for entry in (raw_dates if isinstance(raw_dates, list) else [])
        if isinstance(entry, dict) and entry.get("label") is not None
    ]
    if dates:
        facets["dateOnIndeed"] = dates
    return facets


def _indeed_graphql_facets(
    scraper_input: ScraperInput,
) -> dict[str, list[dict[str, object]]]:
    from jobspy.indeed.constant import country_codes, headers, languages
    from jobspy.util import RequestsRotating

    country = scraper_input.country_indeed
    code = country_codes[country]
    session = create_session(
        RequestsRotating(scraper_input.proxies),
        scraper_input,
        headers
        | {
            "indeed-co": code,
            "indeed-locale": f"{languages.get(code, 'en')}-{code}",
        },
    )
    variables: dict[str, Any] = {
        "limit": 1,
        "sort": "RELEVANCE",
        "intervals": INDEED_DATE_INTERVALS,
        "top": 25,
    }
    if scraper_input.search_term:
        variables["what"] = scraper_input.search_term
    if scraper_input.location:
        variables["location"] = {
            "where": scraper_input.location,
            "radius": scraper_input.distance or 50,
            "radiusUnit": "MILES",
        }
    if not variables.get("what") and not variables.get("location"):
        # Un-narrowed facet queries fail upstream; a 30-day window narrows
        # enough while keeping every facet (community-scraper practice).
        variables["filters"] = [{"date": {"field": "dateOnIndeed", "start": "720h"}}]
    response = session.post(
        "https://apis.indeed.com/graphql",
        json={
            "operationName": "IndeedJobFacets",
            "variables": variables,
            "query": INDEED_FACETS_QUERY,
        },
    )
    check_status(response)
    payload = response.json()
    search = (payload.get("data") or {}).get("jobSearch") or {}
    facets = search.get("facets")
    if not isinstance(facets, dict):
        raise ValueError("Indeed facets query returned no facets")
    return _parse_indeed_graphql_facets(facets)


def _instahyre_facets(
    scraper_input: ScraperInput,
) -> dict[str, list[dict[str, object]]]:
    """Instahyre job functions + industries from its public lookup
    endpoints (probed round 18: 107 functions, 74 industries).
    Counts are not exposed there (None); ids feed the search API's
    job_functions / industry_types params."""
    session = create_session(TLSRotating(scraper_input.proxies), scraper_input)
    headers = {"Referer": "https://www.instahyre.com/search-jobs/"}
    facets: dict[str, list[dict[str, object]]] = {}
    for facet, path in (
        ("department", "/api/v1/job_function/"),
        ("industry", "/api/v1/industry_type/"),
    ):
        response = session.get(
            f"https://www.instahyre.com{path}", headers=headers, timeout=30
        )
        check_status(response)
        objects = response.json().get("objects") or []
        options = [
            {
                "id": str(obj["id"]),
                "label": obj.get("name"),
                "count": None,
            }
            for obj in objects
            if isinstance(obj, dict) and obj.get("id") is not None
        ]
        if options:
            facets[facet] = options
        if facet == "department":
            # Categories ride on each function (job_category); the
            # category list endpoint itself is login-gated (401 probed
            # round 18), so aggregate unique categories from functions.
            categories: dict[str, dict[str, object]] = {}
            for obj in objects:
                if not isinstance(obj, dict):
                    continue
                category = obj.get("job_category") or {}
                if isinstance(category, dict) and category.get("id") is not None:
                    categories.setdefault(
                        str(category["id"]),
                        {
                            "id": str(category["id"]),
                            "label": category.get("name"),
                            "count": None,
                        },
                    )
            if categories:
                facets["classification"] = sorted(
                    categories.values(), key=lambda option: str(option["label"])
                )
    return facets


def fetch_filter_options(
    site: str,
    search_term: str | None = None,
    location: str | None = None,
    country_indeed: str = "usa",
    proxies: list[str] | None = None,
) -> dict[str, list[dict[str, object]]]:
    """Return a board's filter options for an optional keyword/location context.

    Raises ValueError for boards whose facet vocabulary is not (yet)
    discoverable without a login or a browser network capture.
    """
    site = site.lower()
    implementers = {
        "bayt": _bayt_facets,
        "bdjobs": _bdjobs_facets,
        "hellowork": _hellowork_facets,
        "naukri": _naukri_facets,
        "seek": _seek_facets,
        "zip_recruiter": _ziprecruiter_facets,
        "glassdoor": _glassdoor_facets,
        "indeed": _indeed_facets,
        "instahyre": _instahyre_facets,
    }
    if site not in implementers:
        supported = ", ".join(SUPPORTED_SITES)
        raise ValueError(
            f"filter options aren't available for {site} yet (supported: {supported})"
        )
    # model_validate (not the constructor) so string enum/country values are
    # coerced exactly as scrape_jobs coerces them.
    scraper_input = ScraperInput.model_validate(
        {
            "site_name": [Site(site)],
            "search_term": search_term,
            "location": location,
            "country_indeed": country_indeed,
            "proxies": proxies or [],
        }
    )
    return implementers[site](scraper_input)
