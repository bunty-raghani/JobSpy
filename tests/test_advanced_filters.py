"""Network-free tests for the advanced filters.

Every parameter mapping here was verified against the board itself on
2026-12-12 (live probes quoted in docs/advanced-filters/sites/); these
tests pin the mapping so a future refactor cannot silently change what
is sent to a board.
"""

from jobspy import _apply_post_filters
from jobspy.bayt import Bayt
from jobspy.bdjobs import BDJobs
from jobspy.facets import (
    _bdjobs_facets,
    _merge_seek_counts,
    _parse_bayt_facets,
    _parse_glassdoor_industries,
    _parse_hellowork_facets,
    _parse_indeed_facets,
    _parse_indeed_graphql_facets,
    _parse_naukri_clusters,
    _parse_seek_facets,
    _ziprecruiter_facets,
)
from jobspy.glassdoor import (
    Glassdoor,
    _education_label,
    _education_matches,
    _exclude_remote_tagged,
    _experience_range,
)
from jobspy.hellowork import HelloWork
from jobspy.indeed import Indeed
from jobspy.indeed.util import employer_key_from_autocomplete
from jobspy.linkedin import LinkedIn
from jobspy.model import (
    CompensationInterval,
    JobPost,
    ScraperInput,
    Seniority,
    WorkMode,
)
from jobspy.naukri import Naukri
from jobspy.seek import Seek
from jobspy.ziprecruiter import (
    ZipRecruiter,
    _experience_range_from_months,
    _valid_through,
)


def make_input(**kwargs):
    return ScraperInput.model_validate(kwargs)


def params_of(scraper, **kwargs):
    scraper.scraper_input = make_input(**kwargs)
    return scraper._search_params()


# --- model ---------------------------------------------------------------


def test_filter_ranges_are_validated():
    for kwargs in (
        {"salary_min": 10, "salary_max": 5},
        {"experience_min": 5, "experience_max": 2},
    ):
        try:
            make_input(**kwargs)
        except Exception as error:
            assert "must be >=" in str(error)
        else:
            raise AssertionError(f"{kwargs} should not validate")


def test_single_values_wrap_into_lists():
    scraper_input = make_input(
        work_mode="remote", seniority="mid", required_skills="python"
    )
    assert scraper_input.work_mode == [WorkMode.REMOTE]
    assert scraper_input.seniority == [Seniority.MID]
    assert scraper_input.required_skills == ["python"]


def test_company_sizes_validation_and_wrap():
    assert make_input(company_sizes=3).company_sizes == [3]
    try:
        make_input(company_sizes=[6])
    except Exception as error:
        assert "between 1 and 5" in str(error)
    else:
        raise AssertionError("company_sizes=[6] should not validate")


def test_work_mode_supersedes_is_remote():
    assert make_input(is_remote=True).effective_work_modes() == [WorkMode.REMOTE]
    assert make_input(is_remote=True, work_mode=["hybrid"]).effective_work_modes() == [
        WorkMode.HYBRID
    ]


# --- SEEK -----------------------------------------------------------------


def seek_scraper():
    # market is normally set from country_indeed at the top of scrape().
    from jobspy.model import Country
    from jobspy.seek.constant import markets

    seek = Seek()
    seek.market = markets[Country.AUSTRALIA]
    return seek


def test_seek_salary_and_classification():
    seek = seek_scraper()
    params = params_of(
        seek,
        salary_min=100_000,
        salary_max=150_000,
        classification_ids=["6281", "1200"],
    )
    assert params["salaryrange"] == "100000-150000"
    assert params["salarytype"] == "annual"
    assert params["classification"] == "6281,1200"
    params = params_of(seek, salary_min=300_000)
    assert params["salaryrange"] == "300000-"


def test_seek_work_arrangement_single_only():
    seek = seek_scraper()
    params = params_of(seek, work_mode=["hybrid"])
    assert params["workarrangement"] == "2"
    params = params_of(seek, work_mode=["remote", "hybrid"])
    assert "workarrangement" not in params
    assert any("work_mode" in warning for warning in seek.warnings)


# --- ZipRecruiter ----------------------------------------------------------


def test_ziprecruiter_salary_seniority_and_hybrid():
    zip_recruiter = ZipRecruiter()
    params = params_of(
        zip_recruiter, salary_min=100_000, salary_max=200_000, seniority=["senior"]
    )
    assert params["refine_by_salary"] == 100000
    assert params["refine_by_salary_ceil"] == 200000
    assert params["refine_by_experience_level"] == "senior"
    # Several levels go as one comma list (probed union count).
    params = params_of(zip_recruiter, seniority=["entry", "senior"])
    assert params["refine_by_experience_level"] == "junior,senior"
    params = params_of(zip_recruiter, work_mode=["hybrid"])
    assert params["refine_by_location_type"] == "hybrid"
    # On-site is no_remote (probed round 7 with JobSpy's own parser:
    # 19 IN_PERSON + 1 REMOTE_OPTIONAL cards, no pure-REMOTE ones).
    zip_recruiter = ZipRecruiter()
    params = params_of(zip_recruiter, work_mode=["on_site"])
    assert params["refine_by_location_type"] == "no_remote"
    assert not any("work_mode" in warning for warning in zip_recruiter.warnings)
    # Several modes still warn (one location type per search).
    params = params_of(zip_recruiter, work_mode=["remote", "on_site"])
    assert "refine_by_location_type" not in params
    assert any("work_mode" in warning for warning in zip_recruiter.warnings)


def _zip_raw_card(**overrides):
    raw = {
        "listingKey": "abc123",
        "title": "Software Engineer",
        "status": {"postedAtUtc": "2026-12-10T00:00:00Z"},
        "employmentTypes": [{"name": "EMPLOYMENT_TYPE_NAME_FULL_TIME"}],
        "company": {"name": "DataAnnotation"},
        "companyUrl": "/co/DataAnnotation/Jobs",
        "logoUrl": None,
        "rawCanonicalZipJobPageUrl": "/c/DataAnnotation/Job/Software-Engineer/-in-Austin,TX?jid=abc",
        "locationTypes": [{"name": "LOCATION_TYPE_NAME_IN_PERSON"}],
        "location": {"city": "Austin", "stateCode": "TX", "countryCode": "US"},
        "pay": {},
        "applyButtonConfig": {},
        "education": {"educations": [{"level": 4, "requirement": 1}]},
    }
    return raw | overrides


def test_ziprecruiter_card_education_company_and_deadline_filters():
    # Card education levels probed round 11 (4 = bachelor's); company
    # name/slug and JSON-LD validThrough deadline post-filters shipped.
    class _FakeZip(ZipRecruiter):
        result: dict = {}

        def _fetch_details(self, job_id, job_url):
            return dict(self.result)

    from datetime import date, timedelta

    zr = _FakeZip()

    def process(overrides=None, **input_kwargs):
        zr.scraper_input = make_input(**input_kwargs)
        return zr._process_job(_zip_raw_card(**(overrides or {})))

    assert process(education=["bachelor"]) is not None
    assert process(education=["master"]) is None
    assert process({"education": None}, education=["master"]) is not None
    assert process(company_names=["DataAnnotation"]) is not None
    assert process(company_names=["OtherCo"]) is None
    assert process(company_ids=["dataannotation"]) is not None
    assert process(company_ids=["acme"]) is None
    zr.result = {"_valid_through": date.today() + timedelta(days=3)}
    assert process(deadline_within_days=7) is not None
    zr.result = {"_valid_through": date.today() + timedelta(days=90)}
    assert process(deadline_within_days=7) is None
    zr.result = {}
    assert process(deadline_within_days=7) is not None  # unknown kept
    assert _experience_range_from_months(24) == "2 years"
    assert _experience_range_from_months(18) == "1.5 years"
    # Detail payload shape probed round 11 (experience.monthsOfExperience).
    from jobspy.ziprecruiter.model import JobDetails

    details = JobDetails.model_validate(
        {"htmlFullDescription": None, "experience": {"monthsOfExperience": 24}}
    )
    assert details.monthsOfExperience == 24
    html = '<script type="application/ld+json">{"validThrough": "2027-01-10"}</script>'
    assert _valid_through(html) == date(2027, 1, 10)


def test_ziprecruiter_workmode_variants_fanout():
    zip_recruiter = ZipRecruiter()
    zip_recruiter.scraper_input = make_input(work_mode=["remote", "on_site"])
    assert zip_recruiter._filter_variants() == [
        {"refine_by_location_type": "only_remote"},
        {"refine_by_location_type": "no_remote"},
    ]
    params = zip_recruiter._search_params({"refine_by_location_type": "no_remote"})
    assert params["refine_by_location_type"] == "no_remote"
    assert not any("work_mode" in w for w in zip_recruiter.warnings)


# --- Naukri ----------------------------------------------------------------


def test_naukri_experience_work_mode_and_salary_lakhs():
    naukri = Naukri()
    params = params_of(
        naukri, experience_min=3, work_mode=["hybrid"], salary_min=550_000
    )
    assert params["experience"] == 3
    assert params["wfhType"] == "3"
    # 5.5 lakhs truncates to whole lakhs, as probed (5.5 == 5 server-side).
    assert params["minSalary"] == 5
    params = params_of(naukri, salary_max=1_000_000)
    # maxSalary alone is ignored by Naukri's API unless minSalary is sent.
    assert params["minSalary"] == 0
    assert params["maxSalary"] == 10
    # Multiple modes go as repeated wfhType params (probed union count).
    params = params_of(naukri, work_mode=["remote", "hybrid"])
    assert params["wfhType"] == ["2", "3"]


def test_naukri_facet_ids_and_unsupported_warn():
    naukri = Naukri()
    params = params_of(
        naukri,
        department_ids=["3"],
        industry_ids=["110"],
        classification_ids=["1027"],
        company_ids=["10476"],
    )
    # Request names differ from response-cluster keys (probed with gid header).
    assert params["functionAreaIdGid"] == ["3"]
    assert params["industryTypeIdGid"] == ["110"]
    assert params["glbl_qcrc"] == ["1027"]
    assert params["qctopGroupId"] == ["10476"]
    params_of(naukri, seniority=["mid"], deadline_within_days=3)
    assert "seniority" in str(naukri.warnings)
    assert "deadline_within_days" in str(naukri.warnings)


def test_naukri_education_course_unions_and_sort():
    # Course-id unions probed round 9 (counts vs ug/pg clusters); sort=f
    # is the freshness ordering ("d"/"date" returned relevance pages).
    naukri = Naukri()
    params = params_of(naukri, education=["bachelor"])
    assert params["ugTypeGid"][0] == "9502"
    assert "12" in params["ugTypeGid"]
    params = params_of(naukri, education=["bachelor", "master", "associate"])
    assert "9511" in params["pgTypeGid"]
    assert "15" in params["ugTypeGid"]  # associate (Diploma) joins ug union
    naukri = Naukri()
    params = params_of(naukri, education=["high_school", "doctoral"])
    assert "ugTypeGid" not in params and "pgTypeGid" not in params
    assert sum("education" in warning for warning in naukri.warnings) == 2
    params = params_of(naukri, sort_by="date_desc")
    assert params["sort"] == "f"
    naukri = Naukri()
    params_of(naukri, sort_by="date_asc")
    assert any("sort_by date_asc" in warning for warning in naukri.warnings)


def test_naukri_company_names_resolved_via_suggester():
    # taxonomyCommonSuggester company shape (probed round 9).
    class _Response:
        def json(self):
            return {
                "resultList": {
                    "title": [
                        {"name": ["Synechron"], "id": [419316], "type": "company"},
                        {
                            "name": ["Synechron Technologies"],
                            "id": [123],
                            "type": "company",
                        },
                    ]
                }
            }

    class _Session:
        def get(self, url, params=None):
            assert params["category"] == "company"
            return _Response()

    naukri = Naukri()
    naukri.session = _Session()
    params = params_of(naukri, company_names=["synechron"])
    assert params["qctopGroupId"] == ["419316"]
    # Names and ids merge into one deduped qctopGroupId list.
    params = params_of(naukri, company_names=["Synechron"], company_ids=["10476"])
    assert params["qctopGroupId"] == ["10476", "419316"]
    # No exact match: warn, never guess a different company.
    naukri = Naukri()
    naukri.session = _Session()
    params = params_of(naukri, company_names=["UnknownCorp"])
    assert "qctopGroupId" not in params
    assert any("not resolved" in warning for warning in naukri.warnings)


# --- BDJobs ----------------------------------------------------------------


def test_bdjobs_job_level_and_workplace():
    bdjobs = BDJobs()
    params = params_of(bdjobs, seniority=["entry"], work_mode=["on_site"])
    assert params["jobLevel"] == "Entry"
    assert params["workplace"] == 2
    params = params_of(bdjobs, seniority=["no_experience"])
    assert params["isFresher"] == "true"
    params = params_of(bdjobs, seniority=["executive"])
    assert params["jobLevel"] == "Top"


def test_bdjobs_wire_filter_pairs():
    # Wire names from BDJobs' Angular client, probed 2026-12-12: category and
    # industry take one id; Salary/experience are "min/max" pairs with
    # defaults because an open-ended pair errors server-side.
    bdjobs = BDJobs()
    params = params_of(
        bdjobs,
        classification_ids=["8"],
        industry_ids=["11"],
        salary_min=1_200_000,
        salary_max=2_400_000,
        experience_min=3,
        deadline_within_days=7,
    )
    assert params["category"] == "8"
    assert params["industry"] == "11"
    assert params["Salary"] == "100000/200000"  # annual BDT -> monthly
    assert params["experience"] == "3/30"
    assert params["deadline"] == 7
    params = params_of(bdjobs, salary_min=1_200_000)
    assert params["Salary"] == "100000/300000"


def _bdjobs_raw_job(**overrides):
    raw = {
        "Jobid": "123",
        "publishDate": "2026-12-10T07:13:00Z",
        "WorkPlace": "Office",
        "location": "Dhaka",
        "jobTitle": "Engineer",
        "companyName": "BRAC",
        "JobType": "FullTime",
        "Salary": "--",
        "logoUrl": None,
        "Vacancies": 1,
        "experience": "1 to 3 years",
        "eduRec": "Bachelor of Science (BSc) in Computer Science",
    }
    return raw | overrides


def test_bdjobs_exact_workplace_filtering():
    # Native workplace ids include hybrid under both 1 and 2 (probed
    # round 10); _process_job exact-filters on the WorkPlace label.
    bdjobs = BDJobs()
    params = params_of(bdjobs, work_mode=["hybrid"])
    assert params["workplace"] == 1  # narrows to Home+hybrid, then exact
    params = params_of(bdjobs, work_mode=["remote", "hybrid"])
    assert params["workplace"] == 1
    params = params_of(bdjobs, work_mode=["on_site", "hybrid"])
    assert params["workplace"] == 2
    params = params_of(bdjobs, work_mode=["remote", "on_site"])
    assert "workplace" not in params  # no single id covers both pure modes

    def process(workplace, **input_kwargs):
        bdjobs.scraper_input = make_input(**input_kwargs)
        return bdjobs._process_job(_bdjobs_raw_job(WorkPlace=workplace))

    hybrid = process("Office,Home", work_mode=["hybrid"])
    assert hybrid is not None and hybrid.work_from_home_type == "Hybrid"
    assert not hybrid.is_remote
    assert process("Office", work_mode=["hybrid"]) is None
    assert process("Home,Office", work_mode=["remote"]) is None
    assert process("Home", work_mode=["remote"]) is not None
    assert process("", work_mode=["remote"]) is not None  # unknown kept


def test_bdjobs_education_and_company_post_filters():
    bdjobs = BDJobs()

    def process(raw_overrides, **input_kwargs):
        bdjobs.scraper_input = make_input(**input_kwargs)
        return bdjobs._process_job(_bdjobs_raw_job(**raw_overrides))

    assert process({}, education=["bachelor"]) is not None
    assert process({"eduRec": "Master of Law (LLM)"}, education=["bachelor"]) is None
    assert process({"eduRec": ""}, education=["bachelor"]) is not None  # unknown
    assert process({"eduRec": "PhD in relevant field"}, education=["doctoral"])
    assert process({}, company_names=["BRAC"]) is not None
    assert process({"companyName": "BRAC Bank PLC"}, company_names=["BRAC"]) is not None
    assert process({"companyName": "Pretty Group"}, company_names=["BRAC"]) is None
    params_of(bdjobs, company_names=["BRAC"])
    assert any(
        "company_names is post-filtered" in warning for warning in bdjobs.warnings
    )


def test_bdjobs_filter_variants_fanout():
    bdjobs = BDJobs()
    bdjobs.scraper_input = make_input(organization_types=["ngo", "government"])
    assert bdjobs._filter_variants() == [{"org": 3}, {"org": 1}]
    params = bdjobs._search_params({"org": 1})
    assert params["org"] == 1
    assert not any("organization_types with multiple" in w for w in bdjobs.warnings)
    bdjobs.scraper_input = make_input(
        organization_types=["ngo", "government"], classification_ids=["8", "12"]
    )
    combos = bdjobs._filter_variants()
    assert combos is not None and len(combos) == 4
    assert {"org": 3, "category": "8"} in combos


def test_bdjobs_gender_param_and_fanout():
    # gender=M/F probed round 14 (M 1,379 / F 977 of 1,419; repeats
    # keep first, comma/absurd ignored).
    bdjobs = BDJobs()
    params = params_of(bdjobs, gender=["female"])
    assert params["gender"] == "F"
    bdjobs.scraper_input = make_input(gender=["male", "female"])
    assert bdjobs._filter_variants() == [{"gender": "M"}, {"gender": "F"}]
    try:
        make_input(gender=["other"])
    except Exception:
        pass
    else:
        raise AssertionError("invalid gender should be rejected")


def test_bayt_gender_url_param():
    bayt = Bayt()
    bayt.country = "uae"
    bayt.city = None
    bayt.scraper_input = make_input(gender=["male", "female"])
    url = bayt._search_url(1, False)
    assert "jb_gender_int" in url and "%5D=1" in url and "%5D=2" in url


def test_bayt_organization_type_private_only():
    # Bayt company-type 1 = private-sector employer (probed round 15);
    # other organization types warn and send nothing.
    bayt = Bayt()
    bayt.country = "uae"
    bayt.city = None
    bayt.scraper_input = make_input(organization_types=["private"])
    url = bayt._search_url(1, False)
    assert "employer_company_type" in url and "%5D=1" in url
    bayt2 = Bayt()
    bayt2.country = "uae"
    bayt2.city = None
    bayt2.scraper_input = make_input(organization_types=["government"])
    url2 = bayt2._search_url(1, False)
    assert "employer_company_type" not in url2
    assert any("organization_types" in warning for warning in bayt2.warnings)


def test_bdjobs_organization_type_ids():
    # org ids probed 2026-12-12 round 7 (see bdjobs/constant.py): one id
    # only — comma lists are ignored and repeats keep the first.
    bdjobs = BDJobs()
    params = params_of(bdjobs, organization_types=["ngo"])
    assert params["org"] == 3
    params = params_of(bdjobs, organization_types=["government"])
    assert params["org"] == 1
    bdjobs = BDJobs()
    params = params_of(bdjobs, organization_types=["private", "ngo"])
    assert params["org"] == 4
    assert any("organization_types" in warning for warning in bdjobs.warnings)
    # Model validation rejects unknown types / sort orders.
    for kwargs in ({"organization_types": ["charity"]}, {"sort_by": "magic"}):
        try:
            make_input(**kwargs)
        except Exception:
            pass
        else:
            raise AssertionError(f"{kwargs} should be rejected")


# --- HelloWork -------------------------------------------------------------


def test_hellowork_experience_band_helper():
    from jobspy.hellowork import _experience_bands

    assert _experience_bands(0, 0) == ["deb"]
    assert _experience_bands(2, 3) == ["2-3y"]
    assert len(_experience_bands(2, 10)) > 1  # multi-band -> detail post-filter
    assert len(_experience_bands(None, None)) > 1


def test_hellowork_telework_salary_and_experience_band():
    hellowork = HelloWork()
    params = params_of(hellowork, work_mode=["remote", "hybrid"])
    # Hybrid counts Occasionnel (occasional remote) as hybrid (round 12).
    assert params["t"] == ["Complet", "Partiel", "Occasionnel"]
    params = params_of(hellowork, salary_min=60_000)
    assert params["msa"] == 60000
    assert params["so"] == "true"
    params = params_of(hellowork, salary_min=60_000, salary_include_undisclosed=True)
    assert "so" not in params
    params = params_of(hellowork, experience_min=2, experience_max=3)
    assert params["e"] == ["2-3y"]
    params = params_of(hellowork, experience_min=0, experience_max=0)
    assert params["e"] == ["deb"]
    # Multi-band ranges go native as repeated e params (round 17:
    # repeated form ORs — card-set proven; comma form does not).
    hellowork_mb = HelloWork()
    params = params_of(hellowork_mb, experience_min=2, experience_max=10)
    assert params["e"] == ["2-3y", "4-5y", "6-10y"]
    assert not any("experience" in warning for warning in hellowork_mb.warnings)
    params = params_of(
        hellowork, industry_ids=["BTP"], department_ids=["Compta_gestion_finance_audit"]
    )
    assert params["s"] == ["BTP"]
    assert params["f"] == ["Compta_gestion_finance_audit"]


# --- Indeed ----------------------------------------------------------------


def indeed_filters(**kwargs):
    indeed = Indeed()
    indeed.scraper_input = make_input(**kwargs)
    return indeed._build_filters(), indeed.warnings


def test_indeed_work_modes():
    legacy, _ = indeed_filters(is_remote=True)
    remote, _ = indeed_filters(work_mode=["remote"])
    assert legacy == remote
    assert "MUST_NOT" in remote
    hybrid, _ = indeed_filters(work_mode=["hybrid"])
    assert "PAXZC" in hybrid and "MUST_NOT" not in hybrid
    on_site, _ = indeed_filters(work_mode=["on_site"])
    assert on_site.count("MUST_NOT") == 2
    both, _ = indeed_filters(work_mode=["remote", "hybrid"])
    assert "composite" in both and "OR" in both
    _, warnings = indeed_filters(work_mode=["remote", "on_site"])
    assert any("work_mode" in warning for warning in warnings)


def test_indeed_company_sectors():
    # Sector SUIDs from Indeed's official reference (CS9YK = Internet &
    # Web Services, PCZE9 = Software Development); probed live.
    filters, _ = indeed_filters(industry_ids=["CS9YK"])
    assert 'field: "companySectors", keys: ["CS9YK"]' in filters
    filters, warnings = indeed_filters(industry_ids=["CS9YK", "PCZE9"])
    assert "composite" in filters and "OR" in filters
    assert not any("industry_ids" in warning for warning in warnings)
    # company_sizes is post-filtered from the returned size label now
    # (native employee.size values match nothing when probed).
    _, warnings = indeed_filters(company_sizes=[3])
    assert not any("company_sizes" in warning for warning in warnings)


def test_indeed_seniority_salary_occupations_employer():
    # Seniority attribute codes probed live (filtered jobs all carried them).
    filters, warnings = indeed_filters(seniority=["senior"])
    assert 'keys: ["UB7SC"]' in filters
    assert not any("seniority" in warning for warning in warnings)
    filters, _ = indeed_filters(seniority=["entry", "senior"])
    assert "composite" in filters and "Y4JG9" in filters and "UB7SC" in filters
    # Seniority codes exist only in the US market index (probed round
    # 12: GB/AU/IN zero matches under any locale; education codes are
    # global): outside the USA they warn + skip instead of zeroing.
    filters, warnings = indeed_filters(seniority=["senior"], country_indeed="uk")
    assert "UB7SC" not in filters
    assert any("outside the US market" in warning for warning in warnings)
    filters, warnings = indeed_filters(education=["bachelor"], country_indeed="uk")
    assert "HFDVW" in filters
    assert not any("education" in warning for warning in warnings)
    # Native annual-salary range filter (compensation.baseAnnualSalary).
    filters, _ = indeed_filters(salary_min=150_000, salary_max=200_000)
    assert 'field: "compensation.baseAnnualSalary"' in filters
    assert 'min: "150000"' in filters and 'max: "200000"' in filters
    # Occupations taxonomy SUIDs (EHPW9 = Technology; discriminating probe).
    filters, warnings = indeed_filters(classification_ids=["EHPW9"])
    assert 'field: "occupations", keys: ["EHPW9"]' in filters
    assert not any("classification_ids" in warning for warning in warnings)
    # Employer keys (direct ids; probed with Amazon.com's key).
    filters, warnings = indeed_filters(company_ids=["caff23281376b83d"])
    assert 'field: "indeedEmployerKey", keys: ["caff23281376b83d"]' in filters
    assert not any("company_ids" in warning for warning in warnings)


def test_employer_key_from_autocomplete():
    rows = [
        {"url": "/cmp/Amazon-Warehouse-2", "employerKey": "95a04a911432db05"},
        {"url": "/cmp/Amazon.com", "employerKey": "caff23281376b83d"},
    ]
    # ".com" suffix stripping makes Amazon match Amazon.com, not Warehouse.
    assert employer_key_from_autocomplete(rows, "Amazon") == "caff23281376b83d"
    assert employer_key_from_autocomplete(rows, "Amazon.com") == "caff23281376b83d"
    assert employer_key_from_autocomplete(rows, "Nope Inc") is None


def test_post_filter_company_sizes():
    big = job(site="indeed", company_num_employees="10,000+ employees")
    mid = job(site="indeed", company_num_employees="501 to 1,000 employees")
    unknown = job(site="indeed")
    kept, notes = _apply_post_filters(
        [big, mid, unknown], make_input(company_sizes=[3])
    )
    assert kept == [mid, unknown]
    assert any("no parsable company size" in note for note in notes)
    kept, _ = _apply_post_filters([big], make_input(company_sizes=[5]))
    assert kept == [big]


def test_indeed_education_filters():
    # Codes extracted from Indeed's SSR facet model (probed live); the
    # composite-OR form matched bachelor jobs where one AND filter did not.
    filters, _ = indeed_filters(education=["bachelor"])
    assert "composite" in filters and "OR" in filters
    for code in ("HFDVW", "FCGTU", "UTPWG", "QJZM9"):
        assert f'keys: ["{code}"]' in filters
    filters, _ = indeed_filters(education=["doctoral"])
    assert 'keys: ["6QC5F"]' in filters and "composite" not in filters
    try:
        make_input(education=["phd"])
    except Exception as error:
        assert "education values must be" in str(error)
    else:
        raise AssertionError("education=['phd'] should not validate")


# --- Glassdoor -------------------------------------------------------------


def test_glassdoor_filter_variants_fanout():
    # One multi-value dimension fans out into per-value searches (round
    # 13); several multi-value dimensions fall back to first-value.
    glassdoor = Glassdoor()
    glassdoor.scraper_input = make_input(seniority=["entry", "executive"])
    variants = glassdoor._filter_variants()
    assert variants == [
        {"seniorityType": "entrylevel"},
        {"seniorityType": "executive"},
    ]
    filters = {e["filterKey"]: e["values"] for e in glassdoor._filters(variants[1])}
    assert filters["seniorityType"] == "executive"
    assert not any("multiple values" in w for w in glassdoor.warnings)
    glassdoor.scraper_input = make_input(
        seniority=["entry", "senior"], industry_ids=["1", "2"]
    )
    # Two multi-value dimensions fan out cartesianly (capped at 12).
    combos = glassdoor._filter_variants()
    assert combos is not None and len(combos) == 4
    assert {"seniorityType": "entrylevel", "industryNId": "1"} in combos


def test_glassdoor_sort_by_date_desc():
    # sortBy=date_desc probed 2026-12-12 round 7 (newest-first ages);
    # date_asc returned baseline-identical order, so it warns.
    glassdoor = Glassdoor()
    glassdoor.scraper_input = make_input(sort_by="date_desc")
    filters = {entry["filterKey"]: entry["values"] for entry in glassdoor._filters()}
    assert filters["sortBy"] == "date_desc"
    glassdoor = Glassdoor()
    glassdoor.scraper_input = make_input(sort_by="date_asc")
    filters = {entry["filterKey"]: entry["values"] for entry in glassdoor._filters()}
    assert "sortBy" not in filters
    assert any("sort_by" in warning for warning in glassdoor.warnings)
    glassdoor = Glassdoor()
    glassdoor.scraper_input = make_input(sort_by="relevance")
    filters = {entry["filterKey"]: entry["values"] for entry in glassdoor._filters()}
    assert "sortBy" not in filters
    assert not glassdoor.warnings


def test_glassdoor_company_names_resolved_via_autocomplete():
    # /autocomplete/employers shape (probed round 7: term=Google → id 9079).
    class _Response:
        def json(self):
            return [
                {"id": 7391295, "name": "Google Operations Center", "shortName": "GOC"},
                {"id": 9079, "name": "Google Inc.", "shortName": "Google"},
            ]

    class _Session:
        def get(self, url):
            assert "/autocomplete/employers?term=" in url
            return _Response()

    glassdoor = Glassdoor()
    glassdoor.session = _Session()
    glassdoor.scraper_input = make_input(company_names=["google"])
    filters = {entry["filterKey"]: entry["values"] for entry in glassdoor._filters()}
    # Exact shortName match wins over the autocomplete's first suggestion.
    assert filters["employerId"] == "9079"
    # No exact match among suggestions: warn, never guess another employer.
    glassdoor = Glassdoor()
    glassdoor.session = _Session()
    glassdoor.scraper_input = make_input(company_names=["microsoft"])
    filters = {entry["filterKey"]: entry["values"] for entry in glassdoor._filters()}
    assert "employerId" not in filters
    assert any("not resolved" in warning for warning in glassdoor.warnings)
    glassdoor = Glassdoor()
    glassdoor.scraper_input = make_input(company_names=["google"])
    filters = {entry["filterKey"]: entry["values"] for entry in glassdoor._filters()}
    assert "employerId" not in filters
    assert any("not resolved" in warning for warning in glassdoor.warnings)


def test_glassdoor_on_site_drops_remote_tagged():
    remote = job(is_remote=True)
    untagged = job(is_remote=False)
    assert _exclude_remote_tagged([remote, untagged]) == [untagged]
    glassdoor = Glassdoor()
    glassdoor.scraper_input = make_input(work_mode=["on_site"])
    filters = {entry["filterKey"]: entry["values"] for entry in glassdoor._filters()}
    assert "remoteWorkType" not in filters
    assert any("on_site is post-filtered" in warning for warning in glassdoor.warnings)


def test_glassdoor_remote_only_and_warnings():
    glassdoor = Glassdoor()
    glassdoor.scraper_input = make_input(work_mode=["hybrid"])
    filters = {entry["filterKey"]: entry["values"] for entry in glassdoor._filters()}
    assert "remoteWorkType" not in filters
    assert any("work_mode" in warning for warning in glassdoor.warnings)
    glassdoor = Glassdoor()
    glassdoor.scraper_input = make_input(is_remote=True)
    filters = {entry["filterKey"]: entry["values"] for entry in glassdoor._filters()}
    assert filters["remoteWorkType"] == "1"


def test_glassdoor_salary_rating_and_employer():
    # Keys probed live 2026-12-12 (docs/advanced-filters/sites/glassdoor.md):
    # minSalary/maxSalary/minRating/employerId; salaryMin/companyRating are
    # ignored by the board and must never be sent.
    glassdoor = Glassdoor()
    glassdoor.scraper_input = make_input(
        salary_min=150_000,
        salary_max=250_000,
        min_company_rating=4.0,
        company_ids=["9079"],
    )
    filters = {entry["filterKey"]: entry["values"] for entry in glassdoor._filters()}
    assert filters["minSalary"] == "150000"
    assert filters["maxSalary"] == "250000"
    assert filters["minRating"] == "4"
    assert filters["employerId"] == "9079"
    assert "salaryMin" not in filters and "companyRating" not in filters
    # seniorityType verified by returned titles per level (see site doc).
    glassdoor.scraper_input = make_input(seniority=["executive"])
    filters = {entry["filterKey"]: entry["values"] for entry in glassdoor._filters()}
    assert filters["seniorityType"] == "executive"
    glassdoor.scraper_input = make_input(seniority=["entry"], deadline_within_days=3)
    filters = {entry["filterKey"]: entry["values"] for entry in glassdoor._filters()}
    assert filters["seniorityType"] == "entrylevel"
    assert any("deadline_within_days" in warning for warning in glassdoor.warnings)
    # Sector/function/size keys from community scrapers, probed live:
    # industryNId=10013 returned only IT-sector industries, sgocId=999999
    # returned zero jobs, employerSizes=2 returned only 201-500-employee
    # employers. Lookalikes (industryType, companySize) are ignored.
    glassdoor.scraper_input = make_input(
        industry_ids=["10013"], department_ids=["1007"], company_sizes=[2]
    )
    filters = {entry["filterKey"]: entry["values"] for entry in glassdoor._filters()}
    assert filters["industryNId"] == "10013"
    assert filters["sgocId"] == "1007"
    assert filters["employerSizes"] == "2"


def test_glassdoor_years_label_range():
    view = {"header": {"indeedJobAttribute": {"yearsOfExperienceLabel": ["5"]}}}
    assert _experience_range(view) == "5+"
    assert _experience_range({"header": {"indeedJobAttribute": {}}}) is None
    assert _experience_range({}) is None


def test_glassdoor_education_label_matching():
    view = {"header": {"indeedJobAttribute": {"educationLabel": ["Bachelor's degree"]}}}
    assert _education_label(view) == "Bachelor's degree"
    assert _education_matches("Bachelor's degree", ["bachelor"])
    assert not _education_matches("Bachelor's degree", ["master"])
    assert _education_matches("Master's degree", ["bachelor", "master"])
    assert _education_label({}) is None


# --- Bayt ------------------------------------------------------------------


def bayt_url(**kwargs):
    bayt = Bayt()
    bayt.scraper_input = make_input(**kwargs)
    bayt.country, bayt.city = Bayt._location(kwargs.get("location"))
    bayt.session = None
    return bayt._search_url(1, False)


def test_bayt_facet_parameters():
    from urllib.parse import parse_qs, urlparse

    query = parse_qs(
        urlparse(
            bayt_url(
                seniority=["senior"],
                industry_ids=["11"],
                company_names=["Caliberly"],
                work_mode=["hybrid"],
            )
        ).query
    )
    assert query["filters[jb_career_level_id_original][]"] == ["3", "4"]
    assert query["filters[jb_industry_id_original][]"] == ["11"]
    assert query["filters[employer_company_name][]"] == ["caliberly"]
    assert query["filters[remote_working_type][]"] == ["2"]


# --- LinkedIn ---------------------------------------------------------------


def test_linkedin_search_params_unchanged_by_advanced_filters():
    linkedin = LinkedIn()
    params = params_of(
        linkedin, work_mode=["remote"], seniority=["mid"], salary_min=100_000
    )
    # The guest endpoint honours only these (probed); no f_E/f_WT/f_SB2 added.
    assert set(params) <= {"keywords", "location", "distance", "f_AL", "f_C", "f_TPR"}


# --- post-filter ------------------------------------------------------------


def job(**kwargs):
    return JobPost(
        title=kwargs.pop("title", "Engineer"),
        job_url="https://example.com/job",
        **kwargs,
    )


def test_post_filter_salary_annualises_and_skips_native_boards():
    # Bayt has no native salary filter, so the post-filter applies there;
    # Indeed/SEEK apply theirs server-side and must be skipped here.
    hourly = job(
        site="bayt",
        min_amount=50,
        max_amount=60,
        interval=CompensationInterval.HOURLY,
    )
    seek_job = job(
        site="seek", min_amount=10, max_amount=20, interval=CompensationInterval.YEARLY
    )
    scraper_input = make_input(salary_min=100_000)
    kept, notes = _apply_post_filters([hourly, seek_job], scraper_input)
    # 50/hr annualises to 104000 (kept); SEEK applied the bound itself.
    assert kept == [hourly, seek_job]
    kept, _ = _apply_post_filters([hourly], make_input(salary_min=200_000))
    assert kept == []


def test_post_filter_salary_undisclosed_policy():
    undisclosed = job(site="bayt")
    kept, _ = _apply_post_filters([undisclosed], make_input(salary_min=50_000))
    assert kept == []
    kept, notes = _apply_post_filters(
        [undisclosed], make_input(salary_min=50_000, salary_include_undisclosed=True)
    )
    assert kept == [undisclosed]
    assert notes == []


def test_post_filter_experience_and_unknown_kept():
    junior = job(site="bdjobs", experience_range="0-1 years")
    unknown = job(site="bdjobs")
    kept, notes = _apply_post_filters([junior, unknown], make_input(experience_min=3))
    assert kept == [unknown]
    assert any("no experience data" in note for note in notes)


def test_post_filter_seniority_linkedin():
    senior = job(site="linkedin", job_level="mid-senior level")
    unknown = job(site="linkedin")
    kept, _ = _apply_post_filters([senior, unknown], make_input(seniority=["entry"]))
    assert kept == [unknown]
    kept, _ = _apply_post_filters([senior], make_input(seniority=["senior"]))
    assert kept == [senior]


def test_post_filter_skills_and_title():
    match = job(title="Python Developer", skills=["Python"], description="Build APIs")
    wrong_title = job(title="Python Developer (Contract)", skills=["Python"])
    kept, _ = _apply_post_filters(
        [match, wrong_title],
        make_input(required_skills=["python"], exclude_title_keywords=["contract"]),
    )
    assert kept == [match]
    kept, _ = _apply_post_filters([match], make_input(required_skills=["golang"]))
    assert kept == []


def test_post_filter_work_mode_linkedin_and_naukri_multi():
    onsite = job(site="linkedin", is_remote=False)
    remote = job(site="linkedin", is_remote=True)
    kept, _ = _apply_post_filters([onsite, remote], make_input(work_mode=["remote"]))
    assert kept == [remote]
    # Naukri multi-mode is native now (repeated wfhType params), so the
    # post-filter must leave its rows alone; the API-side filtering is
    # pinned by the _search_params tests above.
    hybrid = job(site="naukri", work_from_home_type="Hybrid", is_remote=False)
    office = job(site="naukri", work_from_home_type="Work from office", is_remote=False)
    kept, _ = _apply_post_filters(
        [hybrid, office], make_input(work_mode=["remote", "hybrid"])
    )
    assert kept == [hybrid, office]


def test_post_filter_company_rating():
    low = job(site="indeed", company_rating=3.2)
    high = job(site="indeed", company_rating=4.5)
    unrated = job(site="indeed")
    kept, notes = _apply_post_filters(
        [low, high, unrated], make_input(min_company_rating=4.0)
    )
    assert kept == [high, unrated]
    assert any("no company rating" in note for note in notes)


# --- facet parsers ----------------------------------------------------------


def test_parse_naukri_clusters():
    data = {
        "clusterOrder": ["wfhType", "promotedJobs"],
        "clusters": {
            "wfhType": [{"id": "2", "count": 1453, "label": "Remote"}],
            "promotedJobs": [{"id": "123"}],
        },
    }
    assert _parse_naukri_clusters(data) == {
        "wfhType": [{"id": "2", "label": "Remote", "count": 1453}]
    }


def test_parse_hellowork_facets():
    html = """
    <div><input type="checkbox" id="t-Complet" name="t" value="Complet">
    <label for="t-Complet">Complet</label></div>
    <label><input type="checkbox" name="t" value="Partiel"> Partiel</label>
    <input type="checkbox" name="e" value="2-3y">
    """
    facets = _parse_hellowork_facets(html)
    assert facets["t"] == [
        {"id": "Complet", "label": "Complet"},
        {"id": "Partiel", "label": "Partiel"},
    ]
    assert facets["e"][0]["id"] == "2-3y"


def test_parse_bayt_facets():
    html = """
    <li><a href="/en/uae/jobs/x/?filters%5Bjb_industry_id_original%5D%5B%5D=11">Software Development</a><span>(42)</span></li>
    <li><a href="/en/uae/jobs/x/?filters%5Bjb_career_level_id_original%5D%5B%5D=2">Mid career</a></li>
    """
    facets = _parse_bayt_facets(html)
    assert facets["jb_industry_id_original"] == [
        {"id": "11", "label": "Software Development", "count": 42}
    ]
    assert facets["jb_career_level_id_original"][0]["id"] == "2"


def test_parse_seek_facets():
    data = {
        "data": [
            {
                "classifications": [
                    {
                        "classification": {"id": "6281", "description": "ICT"},
                        "subclassification": {
                            "id": "6287",
                            "description": "Developers/Programmers",
                        },
                    }
                ]
            },
            {
                "classifications": [
                    {
                        "classification": {"id": "6281", "description": "ICT"},
                        "subclassification": {"id": "6290", "description": "Other"},
                    }
                ]
            },
        ]
    }
    facets = _parse_seek_facets(data)
    assert facets["classification"] == [{"id": "6281", "label": "ICT", "count": None}]
    assert [option["id"] for option in facets["subclassification"]] == ["6287", "6290"]


def test_parse_glassdoor_industries():
    data = {
        "sectors": [
            {"sectorId": 10013, "sectorName": "Information Technology"},
        ],
        "industries": [
            {
                "industryId": 200063,
                "industryName": "Internet & Web Services",
                "parentSectorId": 10013,
            }
        ],
    }
    facets = _parse_glassdoor_industries(data)
    assert facets["sector"] == [
        {"id": "10013", "label": "Information Technology", "count": None}
    ]
    assert facets["industry"] == [
        {
            "id": "200063",
            "label": "Internet & Web Services",
            "count": None,
            "parent_sector_id": 10013,
        }
    ]


def test_bdjobs_organization_type_facets():
    facets = _bdjobs_facets(make_input())
    kinds = [entry["id"] for entry in facets["organization_type"]]
    assert kinds == [
        "government",
        "semi_government",
        "ngo",
        "private",
        "international",
        "other",
    ]


def test_mcp_search_cache_roundtrip(tmp_path, monkeypatch):
    import jobspy.mcp as mcp_module

    monkeypatch.setenv("JOBSPY_SEARCH_CACHE_FILE", str(tmp_path / "s.json"))
    mcp_module.searches.clear()
    mcp_module.searches["abc"] = {"gd-1": {"id": "gd-1", "title": "Engineer"}}
    mcp_module._save_searches()
    mcp_module.searches.clear()
    mcp_module._load_searches()
    assert mcp_module.searches["abc"]["gd-1"]["title"] == "Engineer"
    mcp_module.searches.clear()


def test_wellfound_compensation_and_entries():
    from jobspy.wellfound import _listing_entries, _parse_compensation

    pay = _parse_compensation("$130k – $210k • 0.05% – 0.2%")
    assert (pay.min_amount, pay.max_amount, pay.currency) == (130_000, 210_000, "USD")
    apollo = {
        "ROOT_QUERY": {
            "talent": {
                'seoLandingPageJobSearchResults({"page":1,"role":"software-engineer"})': {
                    "pageCount": 3,
                    "startups": [{"__ref": "StartupResult:1"}],
                }
            }
        },
        "StartupResult:1": {
            "name": "Lambda",
            "highlightedJobListings": [{"__ref": "JobListingSearchResult:9"}],
        },
        "JobListingSearchResult:9": {"id": "9", "title": "Software Engineer"},
    }
    entries = _listing_entries(apollo)
    assert len(entries) == 1
    assert entries[0]["startup"]["name"] == "Lambda"
    assert entries[0]["listing"]["title"] == "Software Engineer"


def test_wellfound_search_surfaces():
    # Guest surfaces probed round 16: /role/l/, /role/r/ (remote-only),
    # /role/, /location/, /remote — selected by term/location/work_mode.
    from jobspy.wellfound import Wellfound

    def url_of(**kwargs):
        wf = Wellfound()
        wf.scraper_input = make_input(**kwargs)
        return wf._search_url(2)

    assert url_of(search_term="software engineer") == (
        "https://wellfound.com/role/software-engineer?page=2"
    )
    assert url_of(search_term="software engineer", location="Berlin") == (
        "https://wellfound.com/role/l/software-engineer/berlin?page=2"
    )
    assert url_of(search_term="software engineer", work_mode=["remote"]) == (
        "https://wellfound.com/role/r/software-engineer?page=2"
    )
    assert url_of(location="Berlin") == ("https://wellfound.com/location/berlin?page=2")
    assert url_of(work_mode=["remote"]) == "https://wellfound.com/remote?page=2"


def test_hirist_fetch_job_detail(monkeypatch):
    # /job/detail?jobcode= returns the full JD in introText (round 17).
    from jobspy.hirist import Hirist

    class _Response:
        status_code = 200

        def json(self):
            return {
                "data": {
                    "id": 1685653,
                    "title": "Python Developer",
                    "introText": "<p>Full JD text</p>",
                    "createdTimeMs": 1797000000000,
                }
            }

    class _Session:
        def get(self, url, params=None, headers=None, timeout=None):
            assert url.endswith("/job/detail")
            assert params == {"jobcode": 1685653}
            return _Response()

    monkeypatch.setattr("jobspy.hirist.create_session", lambda *a, **k: _Session())
    hirist = Hirist()
    hirist.scraper_input = make_input()
    post = hirist.fetch_job("hi-1685653")
    assert post is not None
    assert post.id == "hi-1685653"
    assert "Full JD text" in (post.description or "")
    # URL form resolves the trailing numeric id too.
    post2 = hirist.fetch_job("https://www.hirist.com/j/some-role-1685653")
    assert post2 is not None and post2.id == "hi-1685653"


def test_hirist_category_and_ambitionbox_fields():
    # categoryId comma-union honoured (round 17); AmbitionBox carries
    # employee range + industry for generic post-filters.
    from jobspy.hirist import Hirist
    from jobspy.hirist.model import Job as HiristJob

    hirist = Hirist()
    params = params_of(hirist, classification_ids=["1", "16"])
    assert params["categoryId"] == "1,16"
    hirist.scraper_input = make_input()
    job = HiristJob.model_validate(
        {
            "id": 7,
            "title": "Python Developer",
            "companyData": {
                "companyId": 34,
                "companyName": "Acme",
                "ambitionBoxInfo": {
                    "reviewsCount": 10,
                    "totalEmployeesIndia": "501-1000",
                    "primaryIndustry": "IT Services",
                    "aggregateRating": 3.3,
                },
            },
            "createdTimeMs": 1797000000000,
        }
    )
    post = hirist._process_job(job)
    assert post is not None
    assert post.company_num_employees == "501-1000"
    assert post.company_industry == "IT Services"
    assert post.company_rating == 3.3


def test_hirist_process_job_row():
    from jobspy.hirist import Hirist
    from jobspy.hirist.model import Job as HiristJob

    hirist = Hirist()
    hirist.scraper_input = make_input()
    job = HiristJob.model_validate(
        {
            "id": 42,
            "title": "Python Developer",
            "jobDetailUrl": "https://www.hirist.com/j/python-developer-42",
            "locations": [{"id": 3, "name": "Bangalore"}],
            "workFromHome": 1,
            "min": 3,
            "max": 6,
            "minSal": 15,
            "maxSal": 25,
            "hideSal": 0,
            "tags": [{"name": "Python", "isMandatory": True}],
            "companyData": {
                "companyId": 7,
                "companyName": "Acme",
                "ambitionBoxInfo": {"reviewsCount": 12},
            },
            "minRatingAb": 4.1,
            "createdTimeMs": 1796000000000,
        }
    )
    post = hirist._process_job(job)
    assert post is not None
    assert post.id == "hi-42" and post.company == "Acme"
    assert post.min_amount == 1_500_000 and post.max_amount == 2_500_000
    assert post.experience_range == "3-6 years"
    assert post.skills == ["Python"] and post.company_rating == 4.1


def test_cutshort_process_job_row():
    from jobspy.cutshort import CutShort

    cutshort = CutShort()
    cutshort.scraper_input = make_input(work_mode=["remote"])
    post = cutshort._process_job(
        {
            "_id": "abc123",
            "headline": "Python Developer",
            "publicUrl": "https://cutshort.io/job/Python-Developer-Acme-abc123",
            "companyDetails": {"name": "Acme", "logo": "https://x/logo.png"},
            "locations": ["Bangalore"],
            "salaryRange": {"currency": "INR", "min": 1_200_000, "max": 2_400_000},
            "expRange": {"min": 2, "max": 5},
            "allSkills": ["Python", "Django"],
            "remoteType": "remote_only",
            "sanitizedComment": "<p>Build things</p>",
        }
    )
    assert post is not None
    assert post.id == "cs-abc123" and post.company == "Acme"
    assert post.min_amount == 1_200_000 and post.experience_range == "2-5 years"
    assert post.work_from_home_type == "Remote"
    # Remote-only request drops on-site rows (known remoteType).
    cutshort.scraper_input = make_input(work_mode=["on_site"])
    assert (
        cutshort._process_job(
            {
                "_id": "x1",
                "headline": "Ops",
                "remoteType": "remote_only",
                "companyDetails": {"name": "Acme"},
            }
        )
        is None
    )


def test_cutshort_posted_date_and_slug_resolution(monkeypatch):
    from jobspy.cutshort import CutShort

    cutshort = CutShort()
    cutshort.scraper_input = make_input()
    post = cutshort._process_job(
        {
            "_id": "d1",
            "headline": "Python Developer",
            "companyDetails": {"name": "Acme", "size": "20-100"},
            "jobFactSummary": {"postedDate": "2026-12-11T10:54:21.896Z"},
        }
    )
    assert post is not None
    assert str(post.date_posted) == "2026-12-11"
    assert post.company_num_employees == "20-100"
    # hours_old drops rows posted before the window.
    cutshort.scraper_input = make_input(hours_old=1)
    assert (
        cutshort._process_job(
            {
                "_id": "d2",
                "headline": "Old Role",
                "companyDetails": {"name": "Acme"},
                "jobFactSummary": {"postedDate": "2020-01-01T00:00:00.000Z"},
            }
        )
        is None
    )

    # Sitemap fuzzy resolution: term tokens subset of a listing slug.
    class _Response:
        status_code = 200

        def json(self):
            return {
                "data": {
                    "pageData": {
                        "sitemap": [
                            {
                                "id": "job_listings",
                                "label": "Jobs",
                                "value": [
                                    {
                                        "id": "bangalore",
                                        "label": "Jobs in Bangalore",
                                        "value": [
                                            {
                                                "id": "python-developer-jobs-in-bangalore",
                                                "label": "Python Developer Jobs in Bangalore",
                                                "url": "/jobs/python-developer-jobs-in-bangalore",
                                            },
                                            {
                                                "id": "python-jobs",
                                                "label": "Python Jobs",
                                                "url": "/jobs/python-jobs",
                                            },
                                        ],
                                    }
                                ],
                            }
                        ]
                    }
                }
            }

    class _Session:
        def get(self, url, **kwargs):
            return _Response()

    cutshort.scraper_input = make_input(search_term="python developer")
    cutshort.session = _Session()
    # Fullest token overlap wins over the shorter python-only slug.
    assert cutshort._resolve_role_path() == "/jobs/python-developer-jobs-in-bangalore"


def test_cutshort_deadline_and_role_types(monkeypatch):
    # validThrough on detail JSON-LD drives deadline_within_days
    # post-filtering; roleTypes carries the employment type (round 17).
    import json as _json

    from jobspy.cutshort import CutShort

    cutshort = CutShort()
    cutshort.scraper_input = make_input(deadline_within_days=3650)
    post = cutshort._process_job(
        {
            "_id": "r1",
            "headline": "Engineer",
            "companyDetails": {"name": "Acme"},
            "roleTypes": ["full_time"],
        }
    )
    assert post is not None and post.job_type is not None
    assert post.job_type[0].value == "fulltime"

    class _Response:
        status_code = 200

        def __init__(self, valid_through):
            self.text = (
                '<script type="application/ld+json">'
                + _json.dumps(
                    {
                        "@context": "https://schema.org",
                        "@type": "JobPosting",
                        "title": "Engineer",
                        "validThrough": valid_through,
                    }
                )
                + "</script>"
            )

    class _Session:
        def get(self, url, **kwargs):
            if "far" in url:
                return _Response("2099-01-01T00:00:00.000Z")
            return _Response("2020-01-01T00:00:00.000Z")

    cutshort.session = _Session()
    assert cutshort._deadline_exceeded("https://cutshort.io/job/far-1") is True
    assert cutshort._deadline_exceeded("https://cutshort.io/job/near-1") is False


def test_google_company_filter_and_shell_detection():
    # Google Jobs is JS-rendered since Jan 2025: enable-JS shells get a
    # specific error; company_names post-filters parsed rows (round 18).
    from jobspy.google import Google

    google = Google()
    google.scraper_input = make_input(company_names=["Acme"])
    google.seen_urls = set()
    info = [None] * 29
    info[0] = "Engineer"
    info[1] = "OtherCo"
    info[2] = "Austin, TX"
    info[3] = [["https://example.com/job"]]
    info[12] = "2 days ago"
    info[19] = "Build things"
    info[28] = "abc"
    assert google._parse_job(info) is None
    google.seen_urls = set()
    info[1] = "Acme Inc"
    post = google._parse_job(info)
    assert post is not None and post.company == "Acme Inc"


def test_googlecareers_ds1_parse_and_fields():
    # ds:1 positional records (round 18 live map): seniority slot 20,
    # posted epoch slot 12, structured locations slot 9.
    import json as _json

    from jobspy.googlecareers import GoogleCareers, _ds1_data

    job = [
        "77965803986526918",
        "Senior SWE",
        "https://x/apply",
        [None, "resp"],
        [None, "min quals"],
        "tenant",
        None,
        "Google",
        "en-US",
        [
            [
                "Mountain View, CA, USA",
                ["100 Bay Vw Dr"],
                "Mountain View",
                "94043",
                "CA",
                "US",
            ]
        ],
        [None, "overview"],
        [2, 3, 4],
        [1796411237, 953000000],
        [1796411237, 0],
        [1796411238, 0],
        [None, "note"],
        None,
        None,
        [None, ""],
        [None, "preferred"],
        3,
    ]
    payload = _json.dumps([[job], None, 799])
    html = (
        "x AF_initDataCallback({key: 'ds:1', hash: '2', data:"
        + payload
        + ", sideChannel: {}); y"
    )
    # The fixture embeds the JSON inside a JS call; extraction slices to
    # the parseable sideChannel boundary.
    data = _ds1_data(html)
    assert data is not None
    jobs = data[0]
    assert jobs[0][1] == "Senior SWE" and data[2] == 799
    gc = GoogleCareers()
    gc.scraper_input = make_input()
    post = gc._process_job(jobs[0])
    assert post is not None
    assert post.id == "gc-77965803986526918"
    assert post.company == "Google"
    assert post.location.city == "Mountain View"
    assert post.location.state == "CA"
    assert post.job_level == "senior"
    assert str(post.date_posted) == "2026-12-04"
    assert "overview" in (post.description or "")


def test_instahyre_params_and_process(monkeypatch):
    # candidate_opportunities/job_search params probed round 18:
    # skills/jobLocations plural forms honour; years=Y admits band Y.
    from jobspy.instahyre import Instahyre

    insta = Instahyre()
    params = params_of(
        insta,
        search_term="python",
        location="Bangalore",
        experience_min=3,
        experience_max=3,
        job_type="internship",
        department_ids=["10", "3"],
        industry_ids=["2"],
        company_names=["TopDoc"],
    )
    assert params["skills"] == "python"
    assert params["jobLocations"] == "Bangalore"
    assert params["years"] == 3
    assert params["job_type"] == 2
    assert params["job_functions"] == ["10", "3"]
    assert params["industry_types"] == ["2"]
    assert params["companies"] == ["TopDoc"]
    params = params_of(Instahyre(), classification_ids=["32"])
    assert params["job_categories"] == ["32"]
    insta.scraper_input = make_input(gender=["female"])
    post = insta._process_job(
        {
            "id": 447614,
            "title": "Python Developer",
            "public_url": "https://www.instahyre.com/job-447614-x/",
            "locations": "Bangalore, Work From Home",
            "keywords": ["Python"],
            "gender": 2,
            "employer": {
                "id": 50756,
                "company_name": "TopDoc",
                "employee_count": 50,
                "profile_image_src": "https://x/logo.png",
            },
        }
    )
    assert post is not None and post.id == "in-447614"
    assert post.company_num_employees == "50-200"
    assert post.is_remote is True
    # Male-only preference job drops under a female-only request.
    assert (
        insta._process_job(
            {
                "id": 1,
                "title": "X",
                "gender": 1,
                "employer": {"company_name": "Acme"},
            }
        )
        is None
    )


def test_instahyre_location_normalization_and_empty_warning():
    # jobLocations is an exact match on Instahyre city labels (probed
    # 2026-12-21: Bangalore -> 4,248; Bengaluru / Bangalore, India / India
    # -> 0). Country-level India must not zero the search; aliases map.
    from jobspy.instahyre import Instahyre, _empty_location_warning

    insta = Instahyre()
    params = params_of(insta, search_term="Java", location="India")
    assert "jobLocations" not in params
    assert any("all-India" in warning for warning in insta.warnings)
    assert params_of(Instahyre(), location="Bangalore")["jobLocations"] == "Bangalore"
    insta = Instahyre()
    params = params_of(insta, location="Bengaluru, Karnataka, India")
    assert params["jobLocations"] == "Bangalore"
    assert any("mapped to Instahyre city 'Bangalore'" in w for w in insta.warnings)
    assert (
        params_of(Instahyre(), location="Bangalore, India")["jobLocations"]
        == "Bangalore"
    )
    assert params_of(Instahyre(), location="Delhi NCR")["jobLocations"] == "Delhi"
    assert params_of(Instahyre(), location="Remote")["jobLocations"] == "Work From Home"
    warning = _empty_location_warning(
        "Atlantis",
        {
            "objects": [],
            "meta": {
                "total_count": 0,
                "location_counts": [
                    {"name": "Atlantis", "count": 0},
                    {"name": "Bangalore", "count": 4248},
                    {"name": "Hyderabad", "count": 1409},
                ],
            },
        },
    )
    assert warning is not None
    assert "Atlantis" in warning and "Bangalore, Hyderabad" in warning
    assert _empty_location_warning("X", {"objects": [], "meta": {}}) is None


def test_linkedin_salary_sanity_warning():
    # A live LinkedIn page displayed "₹55.00/yr - ₹70.00/yr" for a 14+
    # year Principal role (2026-12-21): parse correctly, but flag it so
    # agents don't need to open the page to notice the unit error.
    from jobspy.linkedin import _salary_sanity_warning

    linkedin = LinkedIn()
    bad = "₹55.00/yr - ₹70.00/yr"
    pay = linkedin._parse_salary(bad)
    assert pay.min_amount == 55.0 and pay.max_amount == 70.0
    warning = _salary_sanity_warning(bad, pay)
    assert warning is not None and "unit-entry error" in warning
    normal = "₹15,00,000.00/yr - ₹25,00,000.00/yr"
    assert _salary_sanity_warning(normal, linkedin._parse_salary(normal)) is None
    usd = "$117,000.00/yr - $234,000.00/yr"
    assert _salary_sanity_warning(usd, linkedin._parse_salary(usd)) is None
    assert _salary_sanity_warning("", pay) is None


def test_linkedin_workplace_phrases_and_f_ea():
    from jobspy.linkedin import LinkedIn, _workplace_from_text

    assert _workplace_from_text("Engineer (Remote)", "") is None  # bare title word
    assert (
        _workplace_from_text("Engineer", "This is a fully remote position.")
        is WorkMode.REMOTE
    )
    assert (
        _workplace_from_text("Engineer", "Hybrid role, 3 days a week in the office")
        is WorkMode.HYBRID
    )
    assert (
        _workplace_from_text("Engineer", "We offer flexibility to work from home")
        is None
    )
    linkedin = LinkedIn()
    params = params_of(linkedin, under_10_applicants=True)
    assert params["f_EA"] == "true"


def test_linkedin_throttle_retries_then_succeeds(monkeypatch):
    # 429 then 999 (LinkedIn's throttle twin) then 200 empty page:
    # escalating waits (5s, 15s base ±10% jitter) and a process-wide
    # cooldown recorded — the old flat 3-7s retries exhausted inside
    # the ~60s throttle window and failed the board.
    import time as _time

    from jobspy.linkedin import LinkedIn, _retry_after_seconds
    from jobspy.linkedin.constant import empty_page

    class _Resp:
        def __init__(self, status_code, text="", headers=None):
            self.status_code = status_code
            self.text = text
            self.headers = headers or {}
            self.url = (
                "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
            )

    assert _retry_after_seconds(_Resp(429, headers={"retry-after": "30"})) == 30.0

    responses = [_Resp(429), _Resp(999), _Resp(200, text=empty_page)]
    calls = []

    class _Session:
        def get(self, url, params=None):
            calls.append(url)
            return responses.pop(0)

    sleeps = []
    monkeypatch.setattr("jobspy.linkedin.time.sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr("jobspy.linkedin.create_session", lambda *a, **k: _Session())
    monkeypatch.setattr(LinkedIn, "_rate_limited_until", 0.0)
    monkeypatch.setattr(LinkedIn, "delay", (0, 0))
    linkedin = LinkedIn()
    assert linkedin.scrape(make_input(search_term="python", results_wanted=5)) == []
    assert len(calls) == 3
    assert len(sleeps) == 2
    assert 4.0 <= sleeps[0] <= 6.0 and 13.0 <= sleeps[1] <= 17.0
    assert LinkedIn._rate_limited_until > _time.time()


def test_linkedin_cooldown_fails_fast(monkeypatch):
    # Inside the cooldown window a scrape sends no request at all and
    # fails with the remaining wait (mirrors the Naukri pattern).
    import time as _time

    from jobspy.linkedin import LinkedIn

    calls = []

    def _fake_create_session(*args, **kwargs):
        calls.append(args)
        raise AssertionError("session must not be created during cooldown")

    monkeypatch.setattr("jobspy.linkedin.create_session", _fake_create_session)
    monkeypatch.setattr(LinkedIn, "_rate_limited_until", _time.time() + 120)
    linkedin = LinkedIn()
    assert linkedin.scrape(make_input(search_term="python", results_wanted=5)) == []
    assert calls == []


def test_linkedin_detail_fetch_is_paced(monkeypatch):
    # Detail fetches used to burst back-to-back per card; they now
    # sleep the jittered pace first (the main mid-scrape 429 source).
    from jobspy.linkedin import LinkedIn

    class _Resp:
        status_code = 200
        text = "<html></html>"
        headers = {}
        url = "https://www.linkedin.com/jobs/view/123"

    class _Session:
        def get(self, url, params=None):
            return _Resp()

    sleeps = []
    monkeypatch.setattr("jobspy.linkedin.time.sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(LinkedIn, "delay", (2, 2))
    monkeypatch.setattr(LinkedIn, "_rate_limited_until", 0.0)
    linkedin = LinkedIn()
    linkedin.scraper_input = make_input()
    linkedin.session = _Session()  # type: ignore[assignment]
    linkedin._delay_scale = 1.0
    linkedin._success_streak = 0
    details = linkedin._fetch_details("123")
    assert isinstance(details, dict)
    assert sleeps == [2.0]


def test_naukri_sid_chaining(monkeypatch):
    # The web frontend echoes the previous response's sid on later
    # pages; scrape() must capture and re-send it (round 18).
    calls = []

    class _Response:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    class _Session:
        def get(self, url, params=None, headers=None, timeout=None):
            calls.append(dict(params or {}))
            page = (params or {}).get("pageNo", 1)
            return _Response(
                {
                    "noOfJobs": 40,
                    "sid": f"SID{page}",
                    "jobDetails": [{"jobId": f"J{page}", "createdDate": 1797089000000}],
                }
            )

    def _fake_get_session(self):
        self.session = _Session()
        return self.session

    Naukri._session_cache.clear()
    monkeypatch.setattr(Naukri, "_warm_session", lambda self: None)
    monkeypatch.setattr(Naukri, "_get_session", _fake_get_session)
    monkeypatch.setattr(Naukri, "_process_job", lambda self, job: object())
    naukri = Naukri()
    jobs = naukri.scrape(make_input(search_term="python", results_wanted=2))
    assert len(jobs) == 2
    assert "sid" not in calls[0]
    assert calls[1]["sid"] == "SID1"
    Naukri._session_cache.clear()


def test_naukri_session_cache_reuse(monkeypatch):
    from jobspy.naukri import Naukri

    Naukri._session_cache.clear()
    warmed = []
    monkeypatch.setattr(Naukri, "_warm_session", lambda self: warmed.append(1))
    naukri = Naukri()
    naukri.scraper_input = make_input()
    first = naukri._get_session()
    naukri.scraper_input = make_input()
    assert naukri._get_session() is first
    assert warmed == [1]  # warmed once, then reused across scrapes
    Naukri._session_cache.clear()


def test_naukri_session_rotation_and_sort(monkeypatch):
    Naukri._session_cache.clear()
    warmed = []
    monkeypatch.setattr(Naukri, "_warm_session", lambda self: warmed.append(1))
    naukri = Naukri()
    naukri.scraper_input = make_input()
    first = naukri._get_session()
    naukri._rotate_session()
    assert naukri.session is not first
    assert Naukri._session_cache[tuple()] is naukri.session
    assert warmed == [1, 1]  # fresh session warmed on rotation
    Naukri._session_cache.clear()
    # Real SRP calls always carry sort; relevance is the default.
    params = params_of(Naukri())
    assert params["sort"] == "r"
    assert params_of(Naukri(), sort_by="date_desc")["sort"] == "f"


def test_ziprecruiter_city_deep_partitions(monkeypatch):
    # Broad-location searches append per-metro deep variants after the
    # employment partitions (round 15); specific locations don't.
    import json as _json

    chunk = _json.dumps('{"jobCount":0,"jobCards":[]}')
    html = f"self.__next_f.push([1,{chunk}])"
    calls = []

    class _Response:
        status_code = 200
        text = html

    class _Session:
        def get(self, url, params=None, **kwargs):
            calls.append(dict(params or {}))
            return _Response()

    monkeypatch.setattr(
        "jobspy.ziprecruiter.create_session", lambda *a, **k: _Session()
    )
    zr = ZipRecruiter()
    zr.scrape(
        make_input(
            search_term="software engineer",
            location="United States",
            results_wanted=10,
        )
    )
    locations = [c.get("location") for c in calls]
    assert "New York, NY" in locations
    assert "Austin, TX" in locations
    calls.clear()
    zr2 = ZipRecruiter()
    zr2.scrape(
        make_input(
            search_term="software engineer", location="Austin, TX", results_wanted=10
        )
    )
    assert all(c.get("location") == "Austin, TX" for c in calls)


def test_naukri_fetch_job_warm_and_fallback(monkeypatch):
    # Network-free: warm search 200, then v4 payload whose shape does
    # not match the search-row model, so fetch_job falls back to the
    # batched-details fields (round 19; live re-verification is
    # throttle-blocked from the dev IP — see sites/naukri.md).
    from jobspy.naukri import Naukri

    class _Response:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    detail_payload = {
        "jobDetails": {
            "title": "Python Developer",
            "companyName": "Acme",
            "createdDate": "2026-12-01 10:00:00",
            "description": "<p>Build things</p>",
            "industry": "IT Services",
            "functionalArea": "Backend",
            "companyDetail": {"details": "<p>About Acme</p>", "address": "Bangalore"},
        }
    }

    class _Session:
        def get(self, url, params=None, headers=None, timeout=None):
            if "/v4/job/" in url:
                return _Response(detail_payload)
            return _Response({"jobDetails": [], "noOfJobs": 0})

    def _fake_get_session(self):
        self.session = _Session()
        return self.session

    Naukri._session_cache.clear()
    monkeypatch.setattr(Naukri, "_warm_session", lambda self: None)
    monkeypatch.setattr(Naukri, "_get_session", _fake_get_session)
    naukri = Naukri()
    naukri.scraper_input = make_input()
    post = naukri.fetch_job("nk-123456789")
    assert post is not None
    assert post.id == "nk-123456789"
    assert post.title == "Python Developer"
    assert "Build things" in (post.description or "")
    Naukri._session_cache.clear()


def test_naukri_retry_after_cooldown(monkeypatch):
    # 503 + Retry-After: 600 (observed round 19) sets a process-wide
    # cooldown; later scrapes fail fast without sending requests.
    import time as _time

    from jobspy.naukri import Naukri, _retry_after_seconds

    class _Resp:
        status_code = 503
        headers = {"retry-after": "600"}

        def json(self):
            return {}

    calls = []

    class _Session:
        def get(self, url, params=None, headers=None, timeout=None):
            calls.append(url)
            return _Resp()

    def _fake_get_session(self):
        self.session = _Session()
        return self.session

    sleeps = []
    monkeypatch.setattr("jobspy.naukri.time.sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(Naukri, "_warm_session", lambda self: None)
    monkeypatch.setattr(Naukri, "_get_session", _fake_get_session)
    Naukri._session_cache.clear()
    Naukri._rate_limited_until = 0.0
    assert _retry_after_seconds(_Resp()) == 600.0
    naukri = Naukri()
    jobs = naukri.scrape(make_input(search_term="python", results_wanted=5))
    assert jobs == []
    assert Naukri._rate_limited_until > _time.time() + 500
    assert sleeps and sleeps[0] == 600.0
    before = len(calls)
    naukri2 = Naukri()
    assert naukri2.scrape(make_input(search_term="python", results_wanted=5)) == []
    assert len(calls) == before  # cooldown: no new requests sent
    Naukri._rate_limited_until = 0.0
    Naukri._session_cache.clear()


def test_mcp_get_job_tool(monkeypatch):
    import jobspy.mcp as mcp_module
    from jobspy.glassdoor import Glassdoor

    def fake_fetch(self, job_id):
        assert job_id == "gd-123"
        return JobPost(
            title="Engineer",
            job_url="https://www.glassdoor.com/job-listing/j?jl=123",
            company="Acme",
        )

    monkeypatch.setattr(Glassdoor, "fetch_job", fake_fetch)
    outcome = mcp_module.get_job("glassdoor", "gd-123")
    assert outcome.structured_content["job"]["title"] == "Engineer"
    assert outcome.structured_content["job"]["site"] == "glassdoor"


def test_ziprecruiter_static_facets():
    facets = _ziprecruiter_facets(make_input())
    assert [o["id"] for o in facets["location_type"]] == [
        "only_remote",
        "hybrid",
        "no_remote",
    ]
    assert [o["id"] for o in facets["experience_level"]] == [
        "no_experience",
        "junior",
        "mid",
        "senior",
    ]
    assert all(o["count"] is None for o in facets["employment_type"])


def test_parse_indeed_facets():
    html = (
        '{"filterName":"explvl","options":['
        '{"@class":"X","count":1510,"label":"Senior Level",'
        '"paramValMap":{"explvl":"SENIOR_LEVEL"}},'
        '{"@class":"X","count":44,"label":"Entry Level",'
        '"paramValMap":{"explvl":"ENTRY_LEVEL"}}]},'
        '{"filterName":"taxo1","options":['
        '{"@class":"X","count":423,"label":"Java",'
        '"paramValMap":{"taxo1":"EVPJU"}}]}'
    )
    facets = _parse_indeed_facets(html)
    assert facets["explvl"] == [
        {"id": "SENIOR_LEVEL", "label": "Senior Level", "count": 1510},
        {"id": "ENTRY_LEVEL", "label": "Entry Level", "count": 44},
    ]
    assert facets["taxo1"] == [{"id": "EVPJU", "label": "Java", "count": 423}]


def test_parse_indeed_graphql_facets():
    data = {
        "attributes": [{"key": "UB7SC", "label": "Senior level", "count": 42}],
        "occupations": [{"key": "EHPW9", "label": "Technology", "count": 100}],
        "location": {
            "city": [{"key": 123, "city": "Austin", "admin1Code": "TX", "count": 7}]
        },
        "dateOnIndeed": [{"label": "last_7_days", "count": 55}],
    }
    facets = _parse_indeed_graphql_facets(data)
    assert facets["attributes"] == [
        {"id": "UB7SC", "label": "Senior level", "count": 42}
    ]
    assert facets["occupations"][0]["id"] == "EHPW9"
    assert facets["location.city"] == [{"id": "123", "label": "Austin, TX", "count": 7}]
    assert facets["dateOnIndeed"] == [
        {"id": "last_7_days", "label": "last_7_days", "count": 55}
    ]


def test_seek_facets_targeted_label_resolution(monkeypatch):
    # Ids the plateau sample misses are resolved with one targeted
    # search each (round 16); counts stay exact.
    from jobspy.facets import _seek_facets

    class _Response:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    class _Session:
        def get(self, url, params=None):
            params = params or {}
            if url.endswith("/counts"):
                return _Response(
                    {
                        "counts": [
                            {
                                "name": "classification",
                                "items": {"6281": 100, "9999": 1},
                            },
                            {"name": "worktype", "items": {"242": 50}},
                        ]
                    }
                )
            if params.get("classification") == "9999":
                return _Response(
                    {
                        "data": [
                            {
                                "classifications": [
                                    {
                                        "classification": {
                                            "id": "6281",
                                            "description": "ICT",
                                        },
                                        "subclassification": {
                                            "id": "9999",
                                            "description": "Rare Sub",
                                        },
                                    }
                                ]
                            }
                        ]
                    }
                )
            return _Response(
                {
                    "data": [
                        {
                            "classifications": [
                                {
                                    "classification": {
                                        "id": "6281",
                                        "description": "ICT",
                                    },
                                    "subclassification": {
                                        "id": "6287",
                                        "description": "Developers/Programmers",
                                    },
                                }
                            ]
                        }
                    ]
                }
            )

    monkeypatch.setattr("jobspy.facets.create_session", lambda *a, **k: _Session())
    facets = _seek_facets(make_input(site_name=["seek"], country_indeed="australia"))
    assert {
        "id": "9999",
        "label": "Rare Sub",
        "count": 1,
    } in facets["subclassification"]


def test_merge_seek_counts():
    counts = {
        "counts": [
            {
                "name": "classification",
                "items": {"6281": 4138, "6287": 900, "9999": 3},
            },
            {"name": "worktype", "items": {"242": 4000, "244": 100}},
        ]
    }
    sample = {
        "classification": [{"id": "6281", "label": "ICT", "count": None}],
        "subclassification": [
            {"id": "6287", "label": "Developers/Programmers", "count": None}
        ],
    }
    facets = _merge_seek_counts(counts, sample)
    assert {"id": "6281", "label": "ICT", "count": 4138} in facets["classification"]
    assert {
        "id": "6287",
        "label": "Developers/Programmers",
        "count": 900,
    } in facets["subclassification"]
    assert {"id": "242", "label": "Full time", "count": 4000} in facets["worktype"]
    assert {"id": "9999", "label": None, "count": 3} in facets["classification"]
