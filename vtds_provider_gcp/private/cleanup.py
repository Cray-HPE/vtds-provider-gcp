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
"""Layer private module providing a robust removal of a vTDS GCP
deployment. Terragrunt is used first, the way it always has been. If
that fails, or leaves the project behind, explicit 'gcloud' and
'gsutil' operations finish the job and the cached Terraform state is
cleaned up at the end.

"""
import json
import os
from os.path import join as path_join
from shutil import rmtree
from subprocess import PIPE

from vtds_base import (
    ContextualError,
    run,
    log_paths,
    info_msg,
    warning_msg
)

# Lifecycle state GCP reports for a project that is still in use.
ACTIVE = "ACTIVE"
# Placeholder state for a project that GCP no longer describes.
GONE = "GONE"
# Name of the file, in the layer build directory, in which project IDs
# are remembered across a failed 'remove' so a re-run can finish the
# job even though the project can no longer be found by name.
REMOVE_STATE_FILE = "remove-state.json"


class Remover:
    """Removes everything the provider layer created, falling back to
    explicit operations if Terragrunt cannot do it all.

    """
    def __init__(self, common, terragrunt):
        """Constructor

        """
        self.common = common
        self.terragrunt = terragrunt

    def __project_setting(self, key, default):
        """Get a setting from the 'provider.project' configuration.

        """
        return self.common.get('project', {}).get(key, default)

    def __organization_setting(self, key):
        """Get a setting from the 'provider.organization'
        configuration.

        """
        return self.common.get('organization', {}).get(key, None)

    def __command(self, name):
        """Get the command to use for 'name' ('gcloud' or 'gsutil')
        from the configuration.

        """
        return self.common.get('commands', {}).get(name, name)

    def __names(self):
        """Return the (organization name, project base name) tuple
        that determines the project name and the state bucket name.

        """
        org_name = self.__organization_setting('name')
        base_name = self.__project_setting('base_name', None)
        if not org_name or not base_name:
            raise ContextualError(
                "provider config error: 'provider.organization.name' and "
                "'provider.project.base_name' are required to remove a vTDS"
            )
        return org_name, base_name

    def __bucket(self):
        """Return the gs:// URL of the Terraform state bucket (see the
        'remote_state' block in the root terragrunt.hcl).

        """
        org_name, base_name = self.__names()
        return "gs://%s-%s-tf-state" % (org_name, base_name)

    def __exec(self, command, args, logname):
        """Run a 'gcloud' or 'gsutil' command without raising on
        failure. Returns the CompletedProcess with stdout and stderr
        captured as text.

        """
        return run(
            [self.__command(command)] + args,
            log_paths(self.common.build_dir(), logname),
            stdout=PIPE,
            stderr=PIPE,
            check=False
        )

    def __state_path(self):
        """Path of the file used to remember project IDs.

        """
        return path_join(self.common.build_dir(), REMOVE_STATE_FILE)

    def __load_projects(self):
        """Return the project IDs remembered from an earlier, failed
        removal.

        """
        try:
            with open(self.__state_path(), 'r', encoding="UTF-8") as state:
                return set(json.load(state).get('projects', []))
        except (OSError, ValueError):
            return set()

    def __save_projects(self, projects):
        """Remember the project IDs we are removing.

        """
        try:
            with open(self.__state_path(), 'w', encoding="UTF-8") as state:
                json.dump({'projects': sorted(projects)}, state)
        except OSError as err:
            warning_msg("cannot save '%s': %s" % (self.__state_path(), err))

    def __forget_projects(self):
        """Forget everything remembered about earlier removals.

        """
        try:
            os.remove(self.__state_path())
        except FileNotFoundError:
            pass
        self.common.forget_project_id()

    def __find_projects(self):
        """Return the IDs of all active projects named for this vTDS.

        """
        org_name, base_name = self.__names()
        result = self.__exec(
            'gcloud',
            [
                'projects', 'list',
                '--filter=name=%s-%s AND lifecycleState=%s' % (
                    org_name, base_name, ACTIVE
                ),
                '--format=value(projectId)'
            ],
            "remove-find-projects"
        )
        if result.returncode != 0:
            raise ContextualError(
                "cannot list GCP projects: %s" % result.stderr.strip()
            )
        return {line.strip() for line in result.stdout.splitlines()
                if line.strip()}

    def __project_state(self, project_id):
        """Return the lifecycle state of a project or GONE if GCP no
        longer describes it.

        """
        result = self.__exec(
            'gcloud',
            [
                'projects', 'describe', project_id,
                '--format=value(lifecycleState)'
            ],
            "remove-describe-%s" % project_id
        )
        if result.returncode != 0:
            return GONE
        return result.stdout.strip() or GONE

    def __active_projects(self, projects):
        """Return the sorted subset of 'projects' that are still active.

        """
        return sorted(
            project for project in projects
            if self.__project_state(project) == ACTIVE
        )

    def __destroy(self):
        """Run the Terragrunt destroy, retrying once after clearing
        stale state locks if allowed. Returns None on success or the
        error from the last attempt.

        """
        try:
            self.terragrunt.remove("remove")
            return None
        except ContextualError as err:
            first_error = err
        if not self.__project_setting('remove_fallback', True):
            return first_error
        warning_msg(
            "terragrunt destroy failed (%s), clearing stale state locks "
            "and retrying" % first_error
        )
        self.__clear_locks()
        try:
            self.terragrunt.remove("remove-retry")
            return None
        except ContextualError as err:
            return err

    def __clear_locks(self):
        """Delete stale Terraform state locks left by an interrupted
        run. Safe here because a vTDS removal is a single user
        operation and nothing else is running Terragrunt against this
        state.

        """
        bucket = self.__bucket()
        result = self.__exec(
            'gsutil', ['ls', "%s/**" % bucket], "remove-list-locks"
        )
        if result.returncode != 0:
            return
        for url in result.stdout.splitlines():
            if url.strip().endswith(".tflock"):
                info_msg("removing stale state lock '%s'" % url.strip())
                self.__exec('gsutil', ['rm', url.strip()], "remove-lock")

    def __delete_project(self, project_id):
        """Delete a project that Terragrunt left behind, removing any
        liens that block deletion first. Returns True if GCP accepts
        the deletion.

        """
        liens = self.__exec(
            'gcloud',
            [
                'resource-manager', 'liens', 'list',
                '--project=%s' % project_id, '--format=value(name)'
            ],
            "remove-list-liens-%s" % project_id
        )
        for lien in liens.stdout.splitlines():
            if lien.strip():
                self.__exec(
                    'gcloud',
                    [
                        'resource-manager', 'liens', 'delete',
                        lien.strip().rsplit('/', maxsplit=1)[-1]
                    ],
                    "remove-delete-lien"
                )
        result = self.__exec(
            'gcloud',
            ['projects', 'delete', project_id, '--quiet'],
            "remove-delete-project-%s" % project_id
        )
        if result.returncode != 0:
            warning_msg(
                "cannot delete project '%s': %s" % (
                    project_id, result.stderr.strip()
                )
            )
            return False
        return True

    def __iam_roles_configured(self, key):
        """Return True if any virtual blade class is configured to
        grant roles for the service account IAM target 'key'.

        """
        blades = self.common.get('virtual_blades', {})
        return any(
            (blade.get('service_account_iam') or {}).get(key)
            for blade in blades.values()
        )

    def __iam_scopes(self):
        """Return the places outside the vTDS project where the
        blade service accounts were granted roles, as configured in
        'service_account_iam'. Each is a tuple of (description,
        gcloud command words, resource ID, whether conditions are
        supported). These mirror the 'iam' Terragrunt modules. Targets
        with no configured roles are left alone, so a service account
        that cannot read their IAM policies does not cause a failure.

        """
        scopes = []
        seed = self.__organization_setting('seed_project')
        if seed and self.__iam_roles_configured('seed_project'):
            scopes.append(("seed project", ['projects'], seed, True))
        org_id = self.__organization_setting('org_id')
        if org_id and self.__iam_roles_configured('organization'):
            scopes.append((
                "organization", ['organizations'],
                str(org_id).rsplit('/', maxsplit=1)[-1], True
            ))
        folder_id = self.__project_setting('folder_id', "")
        if folder_id and self.__iam_roles_configured('clusters_folder'):
            scopes.append((
                "clusters folder", ['resource-manager', 'folders'],
                str(folder_id).rsplit('/', maxsplit=1)[-1], True
            ))
        billing = self.__organization_setting('billing_account')
        if billing and self.__iam_roles_configured('billing'):
            scopes.append((
                "billing account", ['billing', 'accounts'], billing, False
            ))
        return scopes

    def __clean_scope_iam(self, scope, suffixes):
        """Remove the bindings of the removed projects' service
        accounts from one IAM scope. Returns True if everything went
        well.

        """
        description, words, resource, conditions = scope
        result = self.__exec(
            'gcloud',
            words + ['get-iam-policy', resource, '--format=json'],
            "remove-get-iam-%s" % description.replace(' ', '-')
        )
        if result.returncode != 0:
            warning_msg(
                "cannot read IAM policy of %s '%s': %s" % (
                    description, resource, result.stderr.strip()
                )
            )
            return False
        try:
            bindings = json.loads(result.stdout).get('bindings', [])
        except ValueError:
            bindings = []
        success = True
        for binding in bindings:
            if binding.get('condition'):
                continue
            for member in binding.get('members', []):
                # 'deleted:' members are service accounts that are
                # already gone and still appear in the policy.
                if not member.startswith(
                        ('serviceAccount:', 'deleted:serviceAccount:')
                ):
                    continue
                if not any(suffix in member for suffix in suffixes):
                    continue
                args = words + [
                    'remove-iam-policy-binding', resource,
                    '--member=%s' % member, '--role=%s' % binding['role'],
                ]
                if conditions:
                    args.append('--condition=None')
                outcome = self.__exec('gcloud', args, "remove-iam-binding")
                if outcome.returncode != 0:
                    warning_msg(
                        "cannot remove '%s' from %s '%s': %s" % (
                            member, description, resource,
                            outcome.stderr.strip()
                        )
                    )
                    success = False
        return success

    def __clean_iam(self, projects):
        """Remove IAM bindings for the blade service accounts of the
        removed projects from the scopes outside the project.
        Returns True if everything went well.

        """
        suffixes = tuple(
            "@%s.iam.gserviceaccount.com" % project for project in projects
        )
        if not suffixes:
            return True
        results = [
            self.__clean_scope_iam(scope, suffixes)
            for scope in self.__iam_scopes()
        ]
        return all(results)

    def __clean_state(self):
        """Remove the cached Terraform state bucket and the local
        Terragrunt tree. Fails if the bucket cannot be removed since
        stale state would break the next deployment of this vTDS.

        """
        bucket = self.__bucket()
        exists_result = self.__exec(
            'gsutil', ['ls', '-b', bucket], "remove-state-bucket-check"
        )
        if exists_result.returncode == 0:
            top = self.__exec('gsutil', ['ls', "%s/" % bucket],
                              "remove-state-bucket-list")
            foreign = [
                url.strip() for url in top.stdout.splitlines()
                if url.strip() and not url.strip().startswith(
                    "%s/system/" % bucket
                )
            ]
            if foreign:
                warning_msg(
                    "not removing state bucket '%s': it contains data "
                    "this layer did not create (%s)" % (bucket, foreign[0])
                )
            else:
                self.__exec('gsutil', ['-m', 'rm', '-r', "%s/**" % bucket],
                            "remove-state-objects")
                result = self.__exec('gsutil', ['rb', bucket],
                                     "remove-state-bucket")
                if result.returncode != 0:
                    raise ContextualError(
                        "cannot remove Terraform state bucket '%s': %s" % (
                            bucket, result.stderr.strip()
                        )
                    )
                info_msg("removed Terraform state bucket '%s'" % bucket)
        rmtree(self.terragrunt.build_path("terragrunt"), ignore_errors=True)

    def remove(self):
        """Remove the vTDS GCP deployment.

        """
        fallback = self.__project_setting('remove_fallback', True)
        projects = self.__load_projects() | self.__find_projects()
        self.__save_projects(projects)

        error = self.__destroy()
        if error is not None and not fallback:
            raise error
        active = self.__active_projects(projects)
        if error is not None or active:
            if not fallback:
                raise ContextualError(
                    "terragrunt destroy succeeded but project(s) %s remain "
                    "(set 'provider.project.remove_fallback' to remove "
                    "them explicitly)" % ", ".join(active)
                )
            if error is not None:
                warning_msg(
                    "terragrunt destroy failed again (%s), removing "
                    "remaining resources explicitly" % error
                )
            for project in active:
                self.__delete_project(project)
            problems = [
                "project '%s' is still active" % project
                for project in self.__active_projects(active)
            ]
            if not self.__clean_iam(projects):
                problems.append("IAM bindings could not all be removed")
            if problems:
                raise ContextualError(
                    "vtds remove did not complete: %s. The state bucket "
                    "was left in place; fix the problem and run remove "
                    "again" % "; ".join(problems),
                    error.output if error else None,
                    error.error if error else None
                )
            if error is not None and not projects:
                warning_msg(
                    "no project found for this vTDS, assuming it was "
                    "already removed; IAM bindings for a previously "
                    "removed project cannot be identified and may remain"
                )
        if self.__project_setting('remove_state', True):
            self.__clean_state()
        self.__forget_projects()
