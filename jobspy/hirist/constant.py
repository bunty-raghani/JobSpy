from jobspy.model import Country

base_url = "https://www.hirist.com"
# Hirist's own public JSON search API (the same one its React front end
# calls; probed live round 15: unauthenticated, 50 rows/page with
# totalJobs/totalPages/hasMore pagination fields).
search_url = "https://gladiator.hirist.tech/job/search"
# Detail-by-id endpoint (round 17, community-confirmed by multiple
# actors; probed live: unauthenticated 200, full JD in introText).
detail_url = "https://gladiator.hirist.tech/job/detail"

jobs_per_page = 50

# City name (lowercased) -> Hirist loc id. Ids harvested from live
# search rows' locations[] (round 15: Bangalore 3, Chennai 6,
# Hyderabad 4, Pune 7, Mumbai 2, Delhi NCR 1, Kolkata 5, Gurgaon 37,
# Noida 38, Ahmedabad 53, Remote 132). Numeric locations pass through.
city_ids = {
    "bangalore": "3",
    "bengaluru": "3",
    "chennai": "6",
    "hyderabad": "4",
    "pune": "7",
    "mumbai": "2",
    "delhi": "1",
    "delhi ncr": "1",
    "kolkata": "5",
    "gurgaon": "37",
    "gurugram": "37",
    "noida": "38",
    "ahmedabad": "53",
    "remote": "132",
}

country = Country.INDIA
