"""Reject forbidden marks on selected regression items before pytest runs them."""

import pytest
from service_factory.ratchet import FORBIDDEN_REGRESSION_MARKS


@pytest.hookimpl(trylast=True)
def pytest_collection_finish(session: pytest.Session) -> None:
    findings = []
    for item in session.items:
        forbidden = FORBIDDEN_REGRESSION_MARKS.intersection(
            mark.name for mark in item.iter_markers()
        )
        if forbidden:
            findings.append(
                f"{item.nodeid}: forbidden regression mark(s): {', '.join(sorted(forbidden))}"
            )
    if findings:
        raise pytest.UsageError("\n".join(findings))
