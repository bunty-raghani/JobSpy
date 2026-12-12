base_url = "https://www.google.com/about/careers/applications/jobs/results"

jobs_per_page = 20

# Seniority slot [20] values in the ds:1 job records (probed round 18:
# page-1 software-engineer distribution {2: 11, 3: 9} matches the
# titles; 1=early, 2=mid, 3=advanced, 5=intern per community maps).
seniority_levels = {1: "entry", 2: "mid", 3: "senior", 5: "no_experience"}
