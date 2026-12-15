"""Authored announcement and receipt from the pinned API Hello schemas."""

import json

from provider_core.validation.upstream.nmr.v1.hello import AnalysisOffering

EXAMPLE_PROVIDER_DESCRIPTION = "Local test service. See https://example.org/guide"


def receipt(**changes):
    return (
        json
        .dumps(
            {
                "schema_id": "nmr.provider.hello_response.v1",
                "provider_ref": "provider:example",
                "accepted_at": "2026-10-20T10:00:00.123456Z",
                **changes,
            },
        )
        .encode()
    )


def announcement(**changes):
    return {
        "provider_ref": "provider:example",
        "display_name": "Example provider",
        "description": EXAMPLE_PROVIDER_DESCRIPTION,
        "analysis_offerings": (AnalysisOffering("nmr_predict", "Test analysis"),),
        **changes,
    }
