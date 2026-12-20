# mcp-jobspy

<p align="center">
  <a href="https://pypi.org/project/mcp-jobspy/"><img src="https://img.shields.io/pypi/v/mcp-jobspy" alt="PyPI version"></a>
  <a href="https://github.com/speedyapply/JobSpy/actions/workflows/ci.yml"><img src="https://github.com/speedyapply/JobSpy/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <a href="https://github.com/speedyapply/JobSpy/blob/main/mcp/LICENSE"><img src="https://img.shields.io/pypi/l/mcp-jobspy" alt="License: MIT"></a>
  <a href="https://discord.gg/v7WdHnrNcN"><img src="https://img.shields.io/discord/1227411661221269565?label=discord&logo=discord&logoColor=white" alt="Discord"></a>
</p>

[JobSpy](https://github.com/speedyapply/JobSpy)'s MCP server lets AI agents search LinkedIn, Indeed, Glassdoor, ZipRecruiter, Bayt, Naukri, BDJobs, HelloWork and SEEK (with JobStreet and Jobsdb), plus opt-in boards Wellfound, Hirist, CutShort, Instahyre and Google Careers. **Google Jobs** is still listed as an opt-in board for compatibility but is live-blocked: Google serves a JS-only shell to non-browser clients, so the call fails with an explanatory error — use the other boards or Google Careers. It installs [`python-jobspy[mcp]`](https://pypi.org/project/python-jobspy/) at the same version and runs its `mcp-jobspy` command.

## Setup

Most clients take this config:

```json
{
  "mcpServers": {
    "jobspy": {
      "command": "uvx",
      "args": ["mcp-jobspy@latest"]
    }
  }
}
```

For Claude Code:

```
claude mcp add jobspy -- uvx mcp-jobspy@latest
```

## Tools

- `search_jobs` searches the boards and returns a preview of each job with a search id. Instahyre location input accepts city labels (e.g. `Bangalore`, `Mumbai`, `Delhi`, `Work From Home`); country-level `India` is treated as an all-India search and common aliases (`Bengaluru`, `Bangalore, India`, `Remote`, …) are normalized with a warning. It takes JobSpy's search options (keywords, location, boards, number per board, posting age, remote, job type and more) and can save every record to a `.csv`, `.json` or `.jsonl` file. It also takes advanced filters (`work_mode`, `seniority`, `experience_min`/`max`, `salary_min`/`max`, `required_skills`, `classification_ids`/`industry_ids`/`department_ids`, `company_names`/`company_ids`, `min_company_rating`, `deadline_within_days`, …): boards apply what their search accepts and name the rest in `warnings`, with the remainder post-filtered from returned data. See `docs/advanced-filters/` in the JobSpy repo for the per-board support matrix.
- `get_job_details` returns the full records of chosen jobs from a search, without searching again.
- `list_filter_options` returns a board's filter ids/labels/counts (Naukri, HelloWork, Bayt, SEEK, Glassdoor, Indeed, Instahyre) for use with the `*_ids` search filters.

## Proxies

Job boards block repeated searches. Give the agent a proxy or a list of them, or set `HTTPS_PROXY` in the server's environment to keep credentials out of the chat:

```json
{
  "mcpServers": {
    "jobspy": {
      "command": "uvx",
      "args": ["mcp-jobspy@latest"],
      "env": {"HTTPS_PROXY": "http://user:pass@host:port"}
    }
  }
}
```

<!-- mcp-name: io.github.speedyapply/jobspy -->
