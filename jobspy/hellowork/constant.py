from jobspy.model import CompensationInterval, JobType, WorkMode

jobs_per_page = 30
km_per_mile = 1.609344
paris_time = "Europe/Paris"
related_list = "LO-Moteur-Approchant"
description_headings = ("Les missions du poste", "Détail du poste")

date_windows = ((24, "h"), (72, "d"), (168, "w"), (720, "m"))

job_type_params: dict[JobType, dict[str, str | list[str]]] = {
    JobType.FULL_TIME: {"ctt": "ft"},
    JobType.PART_TIME: {"ctt": "pt"},
    JobType.INTERNSHIP: {"c": ["Stage", "Alternance"]},
    JobType.TEMPORARY: {"c": ["CDD", "Travail_temp"]},
    JobType.CONTRACT: {"c": ["Independant", "Franchise", "Freelance"]},
}

job_type_labels = {
    "CDD": JobType.TEMPORARY,
    "Intérim": JobType.TEMPORARY,
    "Stage": JobType.INTERNSHIP,
    "Stage de lycée": JobType.INTERNSHIP,
    "Alternance": JobType.INTERNSHIP,
    "Indépendant": JobType.CONTRACT,
    "Franchise": JobType.CONTRACT,
    "Freelance": JobType.CONTRACT,
    "temps plein": JobType.FULL_TIME,
    "temps partiel": JobType.PART_TIME,
}

# Telework facet values (probed counts on 2026-12-12: Complet 534,
# Partiel 4090, both together 4624 = their union, so lists are honoured).
# Occasionnel (occasional remote) counts as hybrid: it is a regular
# on-site/remote mix, and probed union counts confirm it composes with
# Partiel (137 + 49 ≈ 185 pages, round 12).
telework_params = {
    WorkMode.REMOTE: ["Complet"],
    WorkMode.HYBRID: ["Partiel", "Occasionnel"],
    WorkMode.ON_SITE: ["Pas_teletravail"],
}

# Experience bands of the e facet as (minimum, maximum, value); a None
# maximum is open-ended. Bands are the site's own list (probed values:
# deb, 0-1y, 2-3y, 4-5y, 6-10y, gt10y, unknown).
experience_bands = (
    (0, 0, "deb"),
    (0, 1, "0-1y"),
    (2, 3, "2-3y"),
    (4, 5, "4-5y"),
    (6, 10, "6-10y"),
    (11, None, "gt10y"),
)

pay_intervals = {
    "an": CompensationInterval.YEARLY,
    "mois": CompensationInterval.MONTHLY,
    "jour": CompensationInterval.DAILY,
    "heure": CompensationInterval.HOURLY,
}
