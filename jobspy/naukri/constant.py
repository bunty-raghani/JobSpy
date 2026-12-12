from datetime import timedelta, timezone

from jobspy.model import JobType, WorkMode

jobs_per_page = 20

# Browser-request header set (community captures, round 17): clientid
# and systemcountrycode ride along on real web search calls; missing
# pieces correlate with 406s on already-warm sessions.
headers = {
    "appid": "109",
    "systemid": "Naukri",
    "clientid": "d3skt0p",
    "systemcountrycode": "IN",
}

# The web app sends this gid header listing the facet groups it uses, and
# the API only applies facet parameters (cityTypeGid, functionAreaIdGid,
# industryTypeIdGid, glbl_qcrc, qctopGroupId, qbusinessSize, jobPostType,
# ugTypeGid) when it is present (probed 2026-12-12: without it every facet
# parameter was silently ignored; with it counts match the response
# clusters). Sending it alone does not change unfiltered results.
gid_header = {"gid": "LOCATION,INDUSTRY,EDUCATION,FAREA_ROLE"}
job_page_headers = {"appid": "121", "systemid": "Naukri"}

search_params: dict[str, str | int | list[str]] = {
    "noOfResults": jobs_per_page,
    "urlType": "search_by_keyword",
    "searchType": "adv",
}
place_levels = {"country": 0, "state": 1, "city": 2, "locality": 2, "groupLocation": 2}
place_params: dict[str, str | int] = {
    "appId": 109,
    "category": "location",
    "astype": ",".join(place_levels),
    "resultField": "type,name",
    "limit": 8,
}
internship_params = {"qproductJobSource": "2", "qinternshipFlag": "true"}

# wfhType ids from Naukri's own facet clusters (probed 2026-12-12):
# 0 = Work from office, 2 = Remote, 3 = Hybrid (1 = legacy Covid WFH, unused).
# Multiple modes work as repeated parameters (wfhType=2&wfhType=3 returned
# the union count); a comma-joined "2,3" did not.
work_mode_types = {WorkMode.ON_SITE: "0", WorkMode.REMOTE: "2", WorkMode.HYBRID: "3"}

# Education levels -> Naukri course-id unions (probed 2026-12-12 round 9
# against the ugCourseGid/pgCourseGid clusters, "python developer"
# baseline 38,331): repeated ugTypeGid/pgTypeGid params union, so
# bachelor = Any Graduate (9502) plus every bachelor-level course
# (union 37,535), master = Any Postgraduate (9511) plus master courses
# (union 31,681), associate = Diploma (15, the closest category).
# high_school and doctoral have no Naukri course ids — the clusters
# contain none, and detail education.ppg is empty even for PhD-titled
# jobs — so those levels warn per level in _search_params.
education_course_ids = {
    "bachelor": (
        "ugTypeGid",
        ["9502", "12", "4", "11", "6", "5", "2", "7", "9999", "8", "3"],
    ),
    "master": (
        "pgTypeGid",
        ["9511", "14", "12", "11", "5", "13", "1", "16", "15", "8", "2"],
    ),
    "associate": ("ugTypeGid", ["15"]),
}

# Company-name resolution via the taxonomy suggester (probed round 9):
# category/astype "company" answers names only unless resultField
# includes id; the ids returned (Accenture 10476, Synechron 419316,
# Freshworks 3818054) are exactly what qctopGroupId accepts.
company_params = {
    "appId": 109,
    "category": "company",
    "astype": "company",
    "resultField": "id,type,name",
    "limit": 8,
}

job_type_labels = {
    "Full Time": JobType.FULL_TIME,
    "Part Time": JobType.PART_TIME,
    "Temporary/Contractual": JobType.CONTRACT,
}

india_time = timezone(timedelta(hours=5, minutes=30))

nkparam_public_key = (
    "MFwwDQYJKoZIhvcNAQEBBQADSwAwSAJBALrlQ+djR0RjJwBF1xuisHmdFv334MImK6LgzJhmLhN7"
    "B5yuEyaKoasgXQk3+OQglsOaBxEJ0j5PcTL3nbOvt80CAwEAAQ=="
)
