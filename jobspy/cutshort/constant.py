base_url = "https://cutshort.io"

# 50 jobs per listing page (probed round 15 via ?page=N walks).
jobs_per_page = 50

# Location name (lowercased) -> CutShort city slug suffix. Values from
# CutShort's own side links / public listing variants (probed round 15);
# unknown cities warn and search all-India instead.
city_slugs = {
    "bangalore": "bangalore-bengaluru",
    "bengaluru": "bangalore-bengaluru",
    "mumbai": "mumbai",
    "delhi": "delhi-ncr-gurgaon-noida",
    "delhi ncr": "delhi-ncr-gurgaon-noida",
    "gurgaon": "delhi-ncr-gurgaon-noida",
    "gurugram": "delhi-ncr-gurgaon-noida",
    "noida": "delhi-ncr-gurgaon-noida",
    "hyderabad": "hyderabad",
    "pune": "pune",
    "chennai": "chennai",
    "ahmedabad": "ahmedabad",
    "kolkata": "kolkata",
    "jaipur": "jaipur",
    "indore": "indore",
    "coimbatore": "coimbatore",
    "kochi": "kochi",
    "chandigarh": "chandigarh",
    "bhubaneswar": "bhubaneswar",
}
