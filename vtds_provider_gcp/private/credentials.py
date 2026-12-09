#
# MIT License
#
# (C) Copyright 2026 Hewlett Packard Enterprise Development LP
#
# Permission is hereby granted, free of charge, to any person obtaining a
# copy of this software and associated documentation files (the "Software"),
# to deal in the Software without restriction, including without limitation
# the rights to use, copy, modify, merge, publish, distribute, sublicense,
# and/or sell copies of the Software, and to permit persons to whom the
# Software is furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included
# in all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL
# THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR
# OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE,
# ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR
# OTHER DEALINGS IN THE SOFTWARE.
"""Layer private module providing an early, clear failure when GCP
credentials are unusable. Expired credentials are the most common
reason for a long running 'terragrunt' or 'gcloud' operation to fail
half way through.

"""
import os
from subprocess import PIPE
from time import monotonic

from vtds_base import (
    ContextualError,
    run,
    log_paths
)

# Environment variables that supply credentials other than the
# application default login of an interactive user.
CREDENTIAL_ENVIRONMENT = (
    "GOOGLE_APPLICATION_CREDENTIALS",
    "GOOGLE_IMPERSONATE_SERVICE_ACCOUNT",
    "CLOUDSDK_AUTH_ACCESS_TOKEN",
    "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE",
    "CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT",
)
# A successful check is remembered for this many seconds so that
# operations that call the check repeatedly (for example opening a
# connection to each blade) do not each run 'gcloud'.
CACHE_SECONDS = 120
# Time (monotonic) at which the last successful check was made.
LAST_OK = {"time": None}


def _gcloud(common, args, logname):
    """Run 'gcloud' without raising on failure and return the
    CompletedProcess with stdout and stderr captured.

    """
    command = common.get('commands', {}).get('gcloud', 'gcloud')
    return run(
        [command] + args,
        log_paths(common.build_dir(), logname),
        stdout=PIPE,
        stderr=PIPE,
        check=False
    )


def _non_interactive(common, account):
    """Return True if the credentials in use are not a human user's. A
    service account supplies both the user and the application default
    credentials (through a key, the metadata server, impersonation or
    workload identity federation), so there is no separate application
    login to check.

    """
    if account.endswith(".gserviceaccount.com"):
        return True
    if any(os.environ.get(name) for name in CREDENTIAL_ENVIRONMENT):
        return True
    impersonated = _gcloud(
        common,
        ['config', 'get', 'auth/impersonate_service_account'],
        "credentials-check-impersonation"
    )
    return bool(impersonated.stdout.strip())


def check_credentials(common):
    """Fail early if the application default credentials of an
    interactive user are missing or have expired. Nothing is checked
    for service accounts and unrecognized credential setups, and the
    check can be disabled with 'provider.project.check_credentials'. If
    'gcloud' cannot authenticate at all, the first operation that uses
    it fails with a clear error of its own.

    """
    if not common.get('project', {}).get('check_credentials', True):
        return
    last_ok = LAST_OK["time"]
    if last_ok is not None and monotonic() - last_ok < CACHE_SECONDS:
        return
    user = _gcloud(
        common,
        ['auth', 'list', '--filter=status:ACTIVE', '--format=value(account)'],
        "credentials-check-user"
    )
    account = user.stdout.strip() if user.returncode == 0 else ""
    if account and not _non_interactive(common, account):
        adc = _gcloud(
            common,
            ['auth', 'application-default', 'print-access-token'],
            "credentials-check-adc"
        )
        if adc.returncode != 0:
            raise ContextualError(
                "gcloud application-default credentials are missing or "
                "expired, run 'gcloud auth application-default login' "
                "and try again (or set 'provider.project.check_credentials' "
                "to false if your credentials are provided another way)"
            )
    LAST_OK["time"] = monotonic()
