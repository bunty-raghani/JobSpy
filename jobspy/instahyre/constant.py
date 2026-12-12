base_url = "https://www.instahyre.com"

# Public JSON search (candidate_opportunities/job_search — the SPA's own
# jobSearchService path, probed round 18: unauthenticated 200s with a
# same-origin Referer; the /api/v1/job_search alias 404s). Fixed page
# size 35; result window caps at offset+35 <= 10,000.
search_url = f"{base_url}/api/v1/candidate_opportunities/job_search"
detail_url = f"{base_url}/api/v1/employer_public_jobs"

jobs_per_page = 35

# employer.employee_count is the low end of a band (site's own labels,
# via voiddo's measured table, round 18).
size_bands = {
    1: "0-10",
    10: "10-50",
    50: "50-200",
    200: "200-500",
    500: "500-1000",
    1000: "1000+",
}
