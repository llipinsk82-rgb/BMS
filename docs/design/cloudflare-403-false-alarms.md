# Design note: Cloudflare 403 false alarms (no code)

Observation: a public URL behind Cloudflare bot protection answers 403 (challenge) to the plain HTTP client of
BMS, which raised CRITICAL `http_status_mismatch` for a site that was up for people. Two such incidents
were false positives. The symptom is edge behaviour, not an outage.

## Options
| Option | How | Pros | Cons |
|--------|-----|------|------|
| A. Allowlist at the edge | A WAF/skip rule for the BMS egress IP or a secret request header | Probe is the real public path; no BMS change | Needs edge config by the owner; the secret header must live outside Git; a rule that is too broad weakens the edge |
| B. Custom User-Agent | BMS sends a fixed identifying UA | Trivial | Bot protection often ignores UA alone; spoofing a browser UA is brittle and misleading |
| C. Probe the origin | Check the origin or an internal URL instead of the public one | Not affected by the edge | Does not prove the public path (DNS, tunnel, edge) works |
| D. Accept 403 as "reachable" per check | Allow an explicit extra status per check | Small code change (today `expected_status` is ONE 2xx code and rejects anything else, so this is NOT config-only) | A real 403 regression or an auth break looks fine; weak signal |
| E. Two checks | C for liveness (CRITICAL) plus D for public path (WARNING only) | Clear separation of what each proves | Slightly more config |

## Recommendation
E (needs the D code change for the second check), with A later if the owner wants a true public-path check. Whatever is chosen, record in the check name
what it proves ("reachable at edge" vs "application healthy"). Never mark a 403 as OK by default.
