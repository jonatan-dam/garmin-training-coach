# Garmin Connect Personal API — pinned spec

`personal-api-openapi.json` is a copy of the OpenAPI 3.0.1 document ("Garmin Connect Personal API", version 1.0.0) embedded in Garmin's published Swagger page:

- Source: https://developer.garmin.com/gc-developer-program/personal/swagger-docs/
- Retrieved: 2026-10-28
- Related pages: https://developer.garmin.com/gc-developer-program/personal/personal-api/ (key and token exchange) and https://developer.garmin.com/gc-developer-program/personal/personal-faq/ (token lifetime, key expiry)

The client may only call paths present in this file (enforced by `tests/test_endpoints.py`). To update it, re-extract the spec from the Swagger page, replace the file, update the retrieval date, and re-run the tests.

Not stated in the spec, to verify against real responses: the auth header format for data endpoints, the token response body, rate limits, the maximum HRV date range, and the sleep `calendarDate` convention.
