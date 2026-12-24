# discolike

Official Python SDK for the [DiscoLike API](https://discolike.com) — discover lookalike companies, enrich domain lists, match company names to domains, and find contacts, from typed Python.

For the terminal, see [`discolike-cli`](https://pypi.org/project/discolike-cli/) (`pip install discolike-cli` or `uvx --from discolike-cli discolike`).

## Installation

```bash
pip install discolike
```

Requires Python 3.11+.

## Authentication

```bash
export DISCOLIKE_API_KEY="dl_..."
```

Create a key at [app.discolike.com/account/management/keys](https://app.discolike.com/account/management/keys). You can also pass `api_key=...` explicitly to `Discolike()`, or run `discolike auth login` from the CLI to log in through the browser — the SDK then picks up the saved OAuth session and refreshes it automatically.

## Quickstart

```python
from discolike import Discolike
from discolike.requests import DiscoverParams

client = Discolike()

companies = client.discover(
    DiscoverParams(
        icp_text="Cybersecurity for SMBs, managed IT services, endpoint protection",
        country=["US"],
        max_records=25,
    )
)
for company in companies:
    print(company.domain, company.name, company.similarity)
```

The client is a context manager if you want deterministic cleanup:

```python
with Discolike() as client:
    ...
```

### Async

Every resource has an async twin on `AsyncDiscolike`:

```python
import asyncio
from discolike import AsyncDiscolike
from discolike.requests import DiscoverParams

async def main() -> None:
    async with AsyncDiscolike() as client:
        companies = await client.discover(DiscoverParams(icp_text="B2B SaaS for logistics", max_records=10))
        print([c.domain for c in companies])

asyncio.run(main())
```

### Long-running jobs

Bulk operations (`match.bulk`, `segment`, `validate_icp`, `contacts.bulk_match`) return a `Job` handle instead of blocking:

```python
from discolike.requests import SegmentParams

job = client.segment(SegmentParams(domains="stripe.com,adyen.com,checkout.com"))
result = job.wait()
```

`Job.status()` polls without blocking, `Job.cancel()` aborts, and `wait()` raises `JobFailedError` / `JobTimeoutError` on failure. On DiscoGen-family jobs the returned `JobStatus` also carries `warnings`, `estimated_cost` and `cost_metadata` (per-model usage plus a `search_provider` entry when a BYOS search provider ran; `search_calls` only counts the model's built-in search).

`JobTimeoutError` is a client-side wait limit only — the task keeps running server-side (large DiscoGen runs can take hours), so call `wait()` again to resume or fetch `status()` later. Cancelled tasks still return results for every item that finished before cancellation. Send one job per list (up to 10,000 domains) rather than splitting into parallel jobs — concurrent DiscoGen jobs share your LLM provider key and slow each other down.

### Contacts runs

`client.contacts_run` finds and validates contacts automatically: `create()` starts the run, `wait()` polls until it is done, failed or cancelled, and `rows()` returns every row, paged for you. Validated delivery bills per result; `email_cap_usd` on the request caps that spend, and without one the run is capped at your available balance.

```python
from discolike.requests import ContactsRunRequest

run = client.contacts_run.create(
    ContactsRunRequest.model_validate(
        {
            "companies": {"source": "prompt", "icp_text": "Independent dental clinics in Ohio"},
            "people": {"fit": "Practice owners and office managers"},
            "email_cap_usd": 20,
        }
    )
)
run = client.contacts_run.wait(run.id)
rows = client.contacts_run.rows(run.id)
```

`companies` takes `{"source": "prompt", "icp_text": ...}`, `{"source": "domains", "domains": [...]}` or `{"source": "lookalike", "persona_ids": [...]}`; `max_companies` (default 500) is the number of companies to deliver contacts at and `per_company` (default 10) caps each one. `include_linkedin_only=True` also delivers people whose email could not be verified, with their LinkedIn profile, at 1 record each. `include_public_emails=True` adds each company's public role inbox (info@, sales@ ...) as `public_email`: free, unverified, and not a validated contact. `mode="contacts"` delivers fit contacts without validating emails; `mode="validate"` (the API default) validates them. Fit contacts whose email was not validated are delivered too unless you set `include_unvalidated=False`, with `email_status` `"Unverified"`, and the email only when it is indexed for that person; companies with only such contacts have status `"delivered"`, and `unverified_contacts` counts them per company and in the run summary. All four stay off the wire unless set. `JobTimeoutError` from `wait()` stops local polling only; the run keeps going. `contacts.search`, `contacts.count` and `contacts.generate` are deprecated in favor of contacts runs; their endpoints sunset on 2026-12-31.

### Validating and finding emails

`client.contacts_emails` takes up to 500 rows per call. A row with an `email` is validated; a row with `first_name`, `last_name` and `domain` is a search for that person's address. With all four fields the email is validated only, unless you set `find_if_invalid=True`, which searches at `domain` when the address turns out invalid.

```python
from discolike.requests import ContactEmailsRequest

batch = client.contacts_emails.create(
    ContactEmailsRequest.model_validate(
        {
            "contacts": [
                {"ref": "crm-1", "email": "jane@example.com"},
                {"ref": "crm-2", "first_name": "Jane", "last_name": "Doe", "domain": "example.com"},
            ]
        }
    )
)
done = client.contacts_emails.wait(batch.id)
for row in done.results:
    print(row.ref, row.status, row.email, row.source)
```

Results come back in the order you sent them, with your `ref`. `status` is `valid`, `invalid`, `not_found` or `unknown` (`pending` until a row is finished), and `source` says whether the address is the one you `submitted` or one we `found`. A valid or found email bills 5 records, an invalid or not found one bills 1, and `unknown` is free. Each row bills once, for its final answer; sending the same row again bills again.

### Contact generation without an LLM key

`contacts.generate` runs on your own search provider plus either your own LLM or DiscoLike Groove, DiscoLike's native extractor. Pass `NATIVE_ENGINE` to skip the LLM entirely:

```python
from discolike import NATIVE_ENGINE
from discolike.requests import ContactGenerateRequest

job = client.contacts.generate(
    ContactGenerateRequest(
        icp_text="VPs or Directors of Marketing at B2B SaaS",
        domains=["gusto.com", "rippling.com"],
        integration_id=NATIVE_ENGINE,
    )
)
result = job.wait()
print(result.title_validation)  # "none" on the native engine, "llm" on a BYOK run
```

The native engine returns every person the search surfaces with a title and does not validate titles against `icp_text`, so filter them yourself when that matters. Omit `integration_id` to use your default LLM integration, or native when you have none. A search provider is required either way.

### ICP validation without an LLM key

`validate_icp` runs your ICP text against each domain on your own LLM provider key, or on DiscoLike's own ICP-fit model. Pass `NATIVE_ICP_ENGINE` for the latter — no LLM key, no LLM cost, and no web search on that run:

```python
from discolike import NATIVE_ICP_ENGINE
from discolike.requests import ValidateIcpRequest

job = client.validate_icp(
    ValidateIcpRequest(
        icp_text="Cybersecurity for SMBs in North America, 50-500 employees",
        domains=["gusto.com", "rippling.com"],
        integration_id=NATIVE_ICP_ENGINE,
    )
)
print(job.column_name)  # ["ICP Fit", "ICP Score", "Reasoning"]
result = job.wait()
```

The engine decides the result columns, so read `job.column_name` instead of hardcoding them: an LLM run returns `Fit` / `Confidence` / `Reasoning`, the native model `ICP Fit` / `ICP Score` / `Reasoning (always null)`. `ICP Fit` is `Yes` or `No` at a 0.50 threshold on `ICP Score`, the calibrated probability as a 0.00-1.00 string. The native model returns only that score, so `Reasoning` is always `null` — the column is there to keep the set the same shape as an LLM run, not to carry an explanation. `integration_id="native-icp"` also works on `discogen.process` for a prompt that already carries the validation structure.

Two errors are specific to the native engine: a 400 `ValidationError` when the ICP text does not yield a Mandatory / Reject if / Nice-to-have prompt, and a 503 `ServerError` when no ICP-fit engine is available. Task lifecycle, polling and statuses are the same either way.

## Links

- **API documentation**: [docs.discolike.com](https://docs.discolike.com)
- **Source**: [github.com/Discolike/discolike-python](https://github.com/Discolike/discolike-python)

## License

[MIT](https://github.com/Discolike/discolike-python/blob/main/LICENSE)
