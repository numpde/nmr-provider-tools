"""Scripted public API ports for concurrent service and native-host tests."""

import asyncio
from dataclasses import asdict, replace
import errno
from functools import partial
from hashlib import sha256
import json
from urllib.parse import parse_qs, unquote, urlsplit

from provider_core.execution import ConditionRecovery, ObservationRecovery
from provider_core.job_service import HostFailurePolicy, JobService, JobServicePolicy
from tests.fakes.api import Transport, api, io_failure, reply
from tests.fakes.attempts import observation, progress_response, start_response
from tests.fakes.hello import EXAMPLE_PROVIDER_DESCRIPTION, receipt
from tests.fakes.job_input import facts, response


class ResidentWorker:
    async def observe_exit(self, *, wait_seconds: float) -> None:
        await asyncio.sleep(wait_seconds)
        raise TimeoutError()


class JobApi:
    def __init__(self):
        self.jobs = {
            "job:runtime": ("runtime", b'{"value":0}'),
            "job:calculate": ("calculate", b'{"value":2}'),
            "job:held": ("calculate", b'{"value":-1}'),
            "job:healthy": ("healthy", b'{"value":3}'),
        }

        self.attempts = {}
        self.input_reads = []
        self.next_input_reply = {}
        self.next_start_reply = {}
        self.phase_updates = []
        self.next_phase_reply = {}
        self.started = []
        self.announcements = []
        self.unavailable = False
        self.cancelled_jobs = set()
        self.feed_requests = asyncio.Queue()

    def new_api(self):
        fixture = self

        class Replies(Transport):
            async def exchange(self, request, *, maximum_bytes, owner=None):
                url = urlsplit(str(request.url))
                path = unquote(url.path)

                if path.endswith("/hello"):
                    fixture.announcements.append(json.loads(request.content)["analysis_offerings"])

                    return reply(receipt())

                if path.endswith("/jobs"):
                    kind = parse_qs(url.query)["analysis_kind_ref"][0]

                    fixture.feed_requests.put_nowait(kind)

                    if fixture.unavailable:
                        raise io_failure(
                            "The shared API transport is unavailable",
                            primary=ConnectionRefusedError(errno.ECONNREFUSED, "API fixture is offline"),
                            stage="connect",
                        )

                    jobs = [
                        {
                            **asdict(replace(facts(payload), job_ref=job)),
                            "analysis_kind_ref": kind,
                            "created_at": "2026-10-18T00:00:00.123456Z",
                        }
                        for (job, (selected, payload)) in fixture.jobs.items()
                        if (selected == kind) and (job not in fixture.started)
                    ]

                    return reply(
                        json.dumps(
                            {
                                "schema_id": "nmr.provider.jobs.list.response.v1",
                                "analysis_kind_ref": kind,
                                "has_provider_execution_attempt": False,
                                "jobs": jobs,
                                "next_cursor": None,
                            }
                        )
                        .encode()
                    )

                if path.endswith("/input"):
                    job = path.split("/")[-2]
                    fixture.input_reads.append((job, job in fixture.started))

                    if job in fixture.next_input_reply:
                        return fixture.next_input_reply.pop(job)

                    return reply(response(fixture.jobs[job][1], job_ref=job))

                if path.endswith("/start"):
                    job = json.loads(request.content)["job_ref"]
                    if job in fixture.next_start_reply:
                        return fixture.next_start_reply.pop(job)

                    reference = "execution_attempt:sha256:" + sha256(job.encode()).hexdigest()
                    fixture.attempts[reference] = job

                    fixture.started.append(job)

                    return reply(
                        start_response(
                            execution_attempt_ref=reference,
                            job_ref=job,
                            analysis_kind_ref=fixture.jobs[job][0],
                        )
                    )

                if path.endswith("/progress"):
                    reference = path.split("/")[-2]
                    progress = json.loads(request.content)

                    if progress["condition_code"] is None:
                        phase = progress["phase"]
                        fixture.phase_updates.append(phase)

                        if phase in fixture.next_phase_reply:
                            return fixture.next_phase_reply.pop(phase)

                    return reply(
                        progress_response(
                            execution_attempt_ref=reference,
                            phase=progress["phase"],
                            condition_code=progress["condition_code"],
                        )
                    )

                reference = path.split("/")[-1]

                return reply(observation(
                    execution_attempt_ref=reference,
                    job_ref=fixture.attempts[reference],
                    job_state="cancelled" if fixture.attempts[reference] in fixture.cancelled_jobs else "open",
                ))

        return api(Replies(), "https://api.example")


def no_hello_retries(_api):
    """Keep fixture failure semantics explicit while binding the actual API."""
    def reject(failure):
        raise failure
    return reject


# Share only immutable policy. Each scenario supplies its own hosts, exchanges,
# admission budget and stop signals, and overrides the settings it exercises.
job_service = partial(
    JobService,
    provider_ref="provider:example",
    display_name="Test provider",
    description=EXAMPLE_PROVIDER_DESCRIPTION,
    host_failure_policy=HostFailurePolicy.STOP,
    policy=JobServicePolicy(0.01, 10, 1, 0.02, 1),
    allowed_job_states=frozenset({"open"}),
    delivery_retry_initial_seconds=0.01,
    delivery_retry_max_seconds=0.02,
    observation_recovery=ObservationRecovery(90, 0.02, JobService.retry_notice, JobService.recovery_notice),
    condition_recovery=ConditionRecovery(90, 0.02, JobService.retry_notice, JobService.recovery_notice),
    new_hello_retry_policy=no_hello_retries,
    on_hello_accepted=None,
    pre_start_delay_seconds=None,
)
