# SPDX-License-Identifier: BSD-2-Clause
""" Provides the check of the inspections. """

# Copyright (C) 2026 embedded brains GmbH & Co. KG
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions
# are met:
# 1. Redistributions of source code must retain the above copyright
#    notice, this list of conditions and the following disclaimer.
# 2. Redistributions in binary form must reproduce the above copyright
#    notice, this list of conditions and the following disclaimer in the
#    documentation and/or other materials provided with the distribution.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
# IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
# ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE
# LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
# CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
# SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
# INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
# CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
# ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
# POSSIBILITY OF SUCH DAMAGE.

from dataclasses import dataclass, replace
import enum
import fnmatch
import logging
import os
import posixpath
from typing import Any, Callable, Iterable, Iterator

from specitems import (DirectoryOf, Item, Link, Person, Ranges, TextContent,
                       is_enabled, data_digest, get_citation_group_members,
                       hash_file, list_terms, locate_scope, scope_name,
                       scope_ranges)
from specitems import item_digest as specitems_item_digest

from .directorystate import DirectoryState, subject_directory
from .pkgitems import BuildItemMapper
from .sarif import Artifact, Finding, load, source_file

#: The item data keys which the digest of an item scope does not cover.  A
#: copyright year bump does not change an artefact, and the buildspace adds
#: the workspace hash.
ITEM_DIGEST_EXCLUDED_KEYS = ("SPDX-License-Identifier", "copyrights",
                             "workspace-hash")

_INSPECTION_TYPE = "pkg/inspection"
_GROUP_TYPE = "pkg/inspection-group"

#: Maps an inspected artefact to its directory state, or to None if the
#: artefact has no directory state.
StateOf = Callable[[Item], DirectoryState | None]

_ROLE = "inspection-subject"

_FINDING_SCOPES = ("finding", "finding-pattern")


class State(enum.Enum):
    """ This class represents the state of an inspected scope. """

    VALID = "valid"
    STALE = "stale"
    SUPERSEDED = "superseded"
    ABSENT = "absent"
    LOST = "lost"
    NOT_BASELINED = "not baselined"
    NOT_CHECKED = "not checked"
    UNDISPOSITIONED = "undispositioned"
    UNJUDGED = "unjudged"
    UNTRACKED = "untracked"
    UNRELATED = "unrelated"

    def fails(self, strict: bool = False) -> bool:
        """
        Return true if the state fails the gate.

        Args:
            strict: If true, then the release gate applies.
        """
        return self in _FAILING_STATES or (strict
                                           and self in _STRICT_FAILING_STATES)


#: A stale scope is a judgement about content which changed.  A superseded
#: scope judges an inspection round which a newer round replaces, so the
#: judgement does not cover the current round.  A lost scope is
#: the evidence of a compliant or not applicable inspection which no longer
#: exists.  An undispositioned finding defeats the purpose of a group.  An
#: unjudged inspection records digests without a judgement.  An untracked
#: inspection found a defect which no issue tracks.  An unrelated inspection
#: is a member of a group which covers analyses, but it inspects no finding of
#: them.  All of them fail.
#:
#: An absent scope is the inspected content of a non-compliant inspection, or
#: a finding, which no longer exists.  This is the outcome of a corrected
#: defect, so it does not fail.
_FAILING_STATES = frozenset([
    State.STALE, State.SUPERSEDED, State.LOST, State.UNDISPOSITIONED,
    State.UNJUDGED, State.UNTRACKED, State.UNRELATED
])

#: The release gate also fails a scope which is not baselined or not checked,
#: since such a scope covers nothing.
_STRICT_FAILING_STATES = frozenset([State.NOT_BASELINED, State.NOT_CHECKED])


@dataclass(frozen=True)
class Result:
    """ This class represents the check result of one inspected scope. """

    uid: str
    state: State
    scope: str
    detail: str
    identifier: str | None = None
    subject: str | None = None

    def __str__(self) -> str:
        return f"{self.state.value.upper()} {self.uid} {self.scope}" \
            f": {self.detail}"


def item_digest(item: Item) -> str:
    """ Return the digest of the item which an item scope covers. """
    return specitems_item_digest(item, ITEM_DIGEST_EXCLUDED_KEYS)


def _is_scope_enabled(subject: Item, scope: dict) -> bool:
    """
    Return true, if the scope is enabled for the enabled set of the component
    of its inspection subject, otherwise false.  The component of an analysis
    is the configuration which produced its findings.
    """
    return is_enabled(subject.view["component"].selection.enabled_set,
                      scope.get("enabled-by", True))


def _scope_name(scope: dict) -> str:
    if scope["scope"] == "finding":
        location = scope.get("logical-location")
        where = scope["file"] if location is None else \
            f"{scope['file']} {location}"
        return f"finding {scope['identifier']} {scope['tool']} " \
            f"{scope['rule']} {where}: {scope['message']}"
    if scope["scope"] == "finding-pattern":
        location = scope.get("logical-location")
        where = scope["file"] if location is None else \
            f"{scope['file']} {location}"
        return f"finding pattern {scope['tool']} {scope['rule']} {where}: " \
            f"{scope['message']}"
    return scope_name(scope)


def finding_label(identifier: str) -> str:
    """ Return the label of the section of the finding in a findings annex. """
    return f"Finding{identifier.replace('-', '')}"


def inspection_label(item: Item) -> str:
    """ Return the label of the section of the inspection. """
    return f"Inspection{item.ident}"


def finding_identifier(scope: dict) -> str:
    """ Return the identifier of the finding of the inspection scope. """
    return str(scope["identifier"])


def _matches(scope: dict, finding: Finding) -> bool:
    return finding.identifier == scope["identifier"] and (
        finding.tool, finding.rule, finding.artifact.path,
        finding.logical_location,
        finding.message) == (scope["tool"], scope["rule"], scope["file"],
                             scope.get("logical-location"), scope["message"])


def matches_pattern(scope: dict, finding: Finding) -> bool:
    """
    Return true if the finding pattern scope matches the finding.

    The tool, the rule, the logical location and the message are exact.  The
    file is a shell-style pattern in which an asterisk also matches a slash.
    """
    return (finding.tool, finding.rule, finding.logical_location,
            finding.message) == (scope["tool"], scope["rule"],
                                 scope.get("logical-location"),
                                 scope["message"]) and fnmatch.fnmatchcase(
                                     finding.artifact.path, scope["file"])


def _finding_name(finding: Finding) -> str:
    location = finding.logical_location
    where = finding.artifact.path if location is None else \
        f"{finding.artifact.path} {location}"
    return f"{finding.identifier} {finding.tool} {finding.rule} {where}: " \
        f"{finding.message}"


class _Context:
    """ Provides the content of the inspected artefacts. """

    def __init__(self, state_of: StateOf, directory_of: DirectoryOf,
                 bases: list[str]) -> None:
        self._state_of = state_of
        self._directory_of = directory_of
        self._bases = bases
        self._findings: dict[str, list[Finding]] = {}

    def directory(self, target: Item) -> str | None:
        """
        Return the directory of the target, or None if it is not present.
        """
        directory = self._directory_of(target)
        if directory is None or not os.path.isdir(directory):
            return None
        return directory

    def findings(self, target: Item, user: Item) -> list[Finding]:
        """
        Return the findings of the SARIF files of the target.

        Raises:
            ValueError: The target is no directory state with SARIF files.
        """
        if target.uid not in self._findings:
            state = self._state_of(target)
            paths = [] if state is None else [
                path for path in state.files() if path.endswith(".sarif")
            ]
            if not paths:
                raise ValueError(f"{user.uid}: the analysis {target.uid} is "
                                 "no directory state with SARIF files")
            self._findings[target.uid] = list(load(paths, self._bases))
        return self._findings[target.uid]

    def locate(self, scope: dict, target: Item,
               user: Item) -> tuple[str | None, Ranges | None]:
        """
        Return the digest of the inspected content, or None if it is absent,
        and the line ranges which the content covers in the file.
        """
        kind = scope["scope"]
        if kind == "item":
            return item_digest(target), None
        if kind == "finding":
            return self._finding_digest(scope, target, user), None
        if kind == "finding-pattern":
            return self._pattern_digest(scope, target, user), None
        return locate_scope(scope, target, self.directory)

    def _finding_digest(self, scope: dict, target: Item,
                        user: Item) -> str | None:
        """
        Return the digest of the identity of the finding, or None if the
        target has no finding with the identifier, the tool, the rule, the
        file, the logical location and the message of the scope.

        The count of the findings with the identity is no part of the digest.
        One inspection judges a finding in each variant of an analysis, and
        the count may differ between the variants.
        """
        for finding in self.findings(target, user):
            if _matches(scope, finding):
                return data_digest({"finding": list(finding.key)})
        return None

    def _pattern_digest(self, scope: dict, target: Item,
                        user: Item) -> str | None:
        """
        Return the digest of the set of the digests of the artifacts of the
        findings which the pattern matches, or None if it matches no finding.

        The digest covers the content of the artifacts and not their paths,
        so that an artifact with the same content under another path keeps
        the digest.
        """
        artifacts = {
            (finding.artifact.path, finding.artifact.digest): finding.artifact
            for finding in self.findings(target, user)
            if matches_pattern(scope, finding)
        }
        digests = {
            self._artifact_digest(artifact, target, user)
            for artifact in artifacts.values()
        }
        if not digests:
            return None
        return data_digest({"finding-pattern": sorted(digests)})

    def _artifact_digest(self, artifact: Artifact, target: Item,
                         user: Item) -> str:
        """
        Return the digest of the artifact which the log gives, otherwise the
        digest of the file of the artifact in the base directories.  The digest
        of a symbolic link is the digest of the file which it refers to.

        Raises:
            ValueError: The artifact has no digest.
        """
        if artifact.digest is not None:
            return artifact.digest
        path = source_file(artifact, self._bases)
        if path is None:
            raise ValueError(f"{user.uid}: the artifact {artifact.path} of "
                             f"the analysis {target.uid} has no digest")
        return hash_file(os.path.realpath(path))


def _check_superseded(item: Item, scope: dict, target: Item) -> Result | None:
    """
    Return a result if the item scope inspects a superseded inspection round.
    """
    if scope["scope"] != "item" or not _is_superseded_inspection(target):
        return None
    current = ", ".join(round_item.uid
                        for round_item in current_rounds(target))
    return Result(item.uid, State.SUPERSEDED, _scope_name(scope),
                  f"{target.uid} is superseded by {current}")


def _absent(item: Item, scope: dict, name: str) -> Result:
    """ Return the result of a scope whose content no longer exists. """
    if scope["scope"] == "finding-pattern":
        return Result(item.uid, State.STALE, name,
                      "the pattern matches no finding")
    if scope["scope"] == "finding" or item["verdict"] == "non-compliant":
        return Result(item.uid, State.ABSENT, name,
                      "the inspected content no longer exists")
    return Result(item.uid, State.LOST, name,
                  "the evidence of the judgement no longer exists")


def _check_scope(item: Item, scope: dict, target: Item,
                 context: _Context) -> Result:
    name = _scope_name(scope)
    if scope["scope"] == "file" and context.directory(target) is None:
        return Result(item.uid, State.NOT_CHECKED, name,
                      f"the directory of {target.uid} is not present")
    expected = scope["hash"]
    if expected is None:
        if scope["scope"] == "finding-pattern" and context.locate(
                scope, target, item)[0] is None:
            return _absent(item, scope, name)
        return Result(item.uid, State.NOT_BASELINED, name,
                      "no digest is recorded")
    actual, ranges = context.locate(scope, target, item)
    if actual is None:
        return _absent(item, scope, name)
    if actual != expected:
        return Result(item.uid, State.STALE, name,
                      f"expected {expected} but got {actual}")
    detail = "the digest matches"
    if ranges is not None and ranges != scope_ranges(scope):
        moved = ",".join(f"{begin}:{last}" for begin, last in ranges)
        detail = f"{detail} at lines {moved}"
    return Result(item.uid, State.VALID, name, detail)


def _newer_rounds(item: Item) -> list[Item]:
    """
    Return the rounds which supersede the inspection directly.

    A newer round declares an inspection supersedes link.  A superseded round
    declares an inspection superseded by link, so that it may reside in
    another specification than the newer round.
    """
    newer = [
        link.item for link in item.links_to_children("inspection-supersedes")
    ]
    newer.extend(item.parents("inspection-superseded-by"))
    return list(dict.fromkeys(newer))


def _older_rounds(item: Item) -> list[Item]:
    """Return the rounds which the inspection supersedes directly."""
    older = list(item.parents("inspection-supersedes"))
    older.extend(
        link.item
        for link in item.links_to_children("inspection-superseded-by"))
    return list(dict.fromkeys(older))


def is_superseded(item: Item) -> bool:
    """Return true if a newer inspection supersedes the item."""
    return bool(_newer_rounds(item))


def current_rounds(item: Item) -> list[Item]:
    """
    Return the current rounds of the inspection.

    A round which no newer round supersedes is current.  A round may be
    superseded by more than one round, for example if the findings of one
    round are split into several.
    """
    rounds: list[Item] = []
    newer = _newer_rounds(item)
    if not newer:
        return [item]
    for newer_round in sorted(newer, key=lambda round_item: round_item.uid):
        rounds.extend(current_rounds(newer_round))
    return list(dict.fromkeys(rounds))


def _is_superseded_inspection(target: Item) -> bool:
    return target.type == _INSPECTION_TYPE and is_superseded(target)


def _current_target(target: Item) -> Item:
    """
    Return the current round of a superseded inspection if it has exactly
    one, otherwise the target.
    """
    if _is_superseded_inspection(target):
        rounds = current_rounds(target)
        if len(rounds) == 1:
            return rounds[0]
    return target


def _get_inspectors(item: Item) -> list[str]:
    return [
        _linked_person(Person(link.item), item["date"])
        for link in item.links_to_parents("inspector")
    ]


def get_methods(item: Item) -> list[Item]:
    """
    Get the citation groups of the methods which the inspection applies.

    The inspection applies the methods of its groups, of the groups of these
    groups, and its own.
    """
    methods: list[Item] = []
    for group in item.parents("inspection-member"):
        methods.extend(get_methods(group))
    methods.extend(item.parents("inspection-method"))
    return list(dict.fromkeys(methods))


def _check_judgement(item: Item) -> Iterator[Result]:
    judgement = {
        "date": item["date"],
        "inspectors": _get_inspectors(item),
        "method": get_methods(item),
        "verdict": item["verdict"]
    }
    missing = [key for key, value in judgement.items() if not value]
    if missing:
        yield Result(item.uid, State.UNJUDGED, "judgement",
                     f"no {', '.join(missing)} is recorded")
    if item["verdict"] == "non-compliant" and not any(
            item.links_to_parents("issue")):
        yield Result(item.uid, State.UNTRACKED, "judgement",
                     "no issue tracks the non-compliance")


def _check_relation(item: Item) -> Iterator[Result]:
    """
    Yield a result if the inspection is a member of a group which covers
    analyses and inspects no finding of them.
    """
    covered = {
        link.item.uid
        for group in item.parents("inspection-member")
        for link in group.links_to_parents("inspection-covered-analysis")
    }
    if covered and not any(scope["scope"] in _FINDING_SCOPES
                           for link in item.links_to_parents(_ROLE)
                           if link.item.uid in covered
                           for scope in link["scopes"]):
        yield Result(
            item.uid, State.UNRELATED, "findings",
            "the inspection relates to no finding of the analyses which "
            "its group covers")


#: Returns the inspection of the finding of the analysis with the UID, or None
#: if no member of the inspection group inspects it.
InspectionOf = Callable[[str, Finding], Item | None]


def inspected_findings(group: Item, judged_only: bool = False) -> InspectionOf:
    """
    Return the inspections which the current members of the inspection group
    make of the findings of the analyses.

    A finding scope inspects the finding with its identifier.  A finding
    pattern scope inspects each finding which it matches.  A finding scope
    takes precedence over a finding pattern scope.

    Args:
        group: The inspection group.
        judged_only: If true, then only the inspections with a verdict
            count.
    """
    exact: dict[tuple[str, str], Item] = {}
    patterns: list[tuple[str, dict, Item]] = []
    for member in group.links_to_children("inspection-member"):
        inspection = member.item
        if is_superseded(inspection) or (judged_only
                                         and inspection["verdict"] is None):
            continue
        for link in inspection.links_to_parents(_ROLE):
            for scope in link["scopes"]:
                if not _is_scope_enabled(link.item, scope):
                    continue
                if scope["scope"] == "finding":
                    exact[(link.item.uid,
                           finding_identifier(scope))] = inspection
                elif scope["scope"] == "finding-pattern":
                    patterns.append((link.item.uid, scope, inspection))

    def _inspection_of(analysis: str, finding: Finding) -> Item | None:
        inspection = exact.get((analysis, finding.identifier))
        if inspection is not None:
            return inspection
        for uid, scope, pattern_inspection in patterns:
            if uid == analysis and matches_pattern(scope, finding):
                return pattern_inspection
        return None

    return _inspection_of


def _check_group(group: Item, context: _Context) -> Iterator[Result]:
    """
    Yield a result for each finding of a covered analysis which no member
    inspects.
    """
    inspection_of = inspected_findings(group)
    for link in group.links_to_parents("inspection-covered-analysis"):
        open_findings = {
            finding.identifier: finding
            for finding in context.findings(link.item, group)
        }
        for finding in sorted(
            (finding for finding in open_findings.values()
             if inspection_of(link.item.uid, finding) is None),
                key=lambda finding: (finding.key[:5], finding.identifier)):
            yield Result(
                group.uid, State.UNDISPOSITIONED, _finding_name(finding),
                f"no member inspects this finding of {link.item.uid}",
                finding.identifier)


def _items_of_type(items: Iterable[Item], item_type: str) -> list[Item]:
    return sorted((item for item in items if item.type == item_type),
                  key=lambda item: item.uid)


def check(items: Iterable[Item], state_of: StateOf, directory_of: DirectoryOf,
          bases: list[str]) -> list[Result]:
    """
    Check every inspection and every inspection group of the items.

    A superseded inspection is historical evidence.  It keeps the digests
    which it was baselined with, so the check skips it.
    """
    items = list(items)
    context = _Context(state_of, directory_of, bases)
    results: list[Result] = []
    for item in _items_of_type(items, _INSPECTION_TYPE):
        if is_superseded(item):
            continue
        results.extend(_check_judgement(item))
        results.extend(_check_relation(item))
        for link in item.links_to_parents(_ROLE):
            for scope in link["scopes"]:
                if not _is_scope_enabled(link.item, scope):
                    continue
                result = _check_superseded(item, scope, link.item) \
                    or _check_scope(item, scope, link.item, context)
                results.append(replace(result, subject=link.item.uid))
    for group in _items_of_type(items, _GROUP_TYPE):
        results.extend(_check_group(group, context))
    return results


def _scope_identity(scope: dict) -> dict:
    return {key: value for key, value in scope.items() if key != "hash"}


def _current(scope: dict, digest: str | None, ranges: Ranges | None) -> dict:
    current: dict[str, Any] = {
        "scope": _scope_identity(scope),
        "digest": digest
    }
    if ranges is not None:
        current["ranges"] = [list(line_range) for line_range in ranges]
    return current


def current_digests(items: Iterable[Item], state_of: StateOf,
                    directory_of: DirectoryOf,
                    bases: list[str]) -> dict[str, list[dict]]:
    """
    Return the current digests of the scopes of every current inspection.

    The value of an inspection lists its inspection subject links in the order
    of the item.  Each link lists its scopes without their recorded digest,
    the current digest of their content, and for line ranges the lines which
    the content covers.  A link names the UID which the item links under
    "linked", also if the link resolves through a proxy.  A link to a
    superseded inspection names the linked round under "superseded".  A
    scope which is not enabled reports its recorded digest.  If the
    linked round has exactly one current round, then the link reports this
    round, otherwise the linked round.
    """
    context = _Context(state_of, directory_of, bases)
    digests: dict[str, list[dict]] = {}
    for item in _items_of_type(items, _INSPECTION_TYPE):
        if is_superseded(item):
            continue
        links = []
        for link in item.links_to_parents(_ROLE):
            target = _current_target(link.item)
            reported: dict[str, Any] = {
                "linked":
                _abs_uid(item.uid, link["uid"]),
                "uid":
                target.uid,
                "scopes": [
                    _current(scope, *context.locate(scope, target, item))
                    if _is_scope_enabled(link.item, scope) else _current(
                        scope, scope["hash"], None) for scope in link["scopes"]
                ]
            }
            if _is_superseded_inspection(link.item):
                reported["superseded"] = link.item.uid
            links.append(reported)
        digests[item.uid] = links
    return digests


def _inspected_links(data: dict) -> list[dict]:
    return [link for link in data["links"] if link["role"] == _ROLE]


def _abs_uid(uid: str, abs_or_rel_uid: str) -> str:
    if posixpath.isabs(abs_or_rel_uid):
        return abs_or_rel_uid
    return posixpath.normpath(
        posixpath.join(posixpath.dirname(uid), abs_or_rel_uid))


def _report_links(data: dict, uid: str, report: dict) -> list[dict]:
    try:
        links = report["inspections"][uid]
    except KeyError as err:
        raise ValueError(f"the report has no inspection {uid}") from err
    recorded = [(_abs_uid(uid, link["uid"]),
                 [_scope_identity(scope) for scope in link["scopes"]])
                for link in _inspected_links(data)]
    reported = [(link.get("linked", link.get("superseded", link["uid"])),
                 [scope["scope"] for scope in link["scopes"]])
                for link in links]
    if recorded != reported:
        raise ValueError(f"the inspection subject links of {uid} changed "
                         "since the "
                         "build of the report")
    return links


def baseline(data: dict, uid: str, report: dict) -> int:
    """
    Record the digests of the report in the scopes which have none.

    A scope with a digest keeps it, so a judgement stays bound to the content
    which the inspectors saw.  The lines of a content anchored scope whose
    content moved follow the content.  A link to a superseded round keeps its
    scopes, since only a new round can judge the current round.

    Args:
        data: The data of the inspection item in the workspace.
        uid: The UID of the inspection item.
        report: The report of an inspection check.

    Returns:
        The count of the changed scopes.
    """
    count = 0
    for link, reported in zip(_inspected_links(data),
                              _report_links(data, uid, report)):
        if "superseded" in reported:
            continue
        for scope, current in zip(link["scopes"], reported["scopes"]):
            if scope["hash"] is None:
                if current["digest"] is not None:
                    scope["hash"] = current["digest"]
                    count += 1
            elif scope["hash"] == current["digest"] and "ranges" in current \
                    and current["ranges"] != scope["ranges"]:
                scope["ranges"] = current["ranges"]
                count += 1
    return count


def _renewed_uid(link: dict, reported: dict) -> str:
    """
    Return the UID of the current round if the link inspects a superseded
    round with exactly one current round, otherwise the UID of the link.
    """
    if reported.get("superseded", reported["uid"]) != reported["uid"]:
        return reported["uid"]
    return link["uid"]


def renew(data: dict, uid: str, report: dict) -> dict:
    """
    Return the data of a new inspection round which supersedes the item.

    The digests come from the report.  A scope whose content no longer exists
    keeps its recorded digest, so that the new round reports the content as
    absent or lost, like the round which it supersedes.  A link to a
    superseded round moves to the current round.  The judgement of the
    inspectors stays unset, so the new round fails the check until a person
    records it.

    Args:
        data: The data of the inspection item in the workspace.
        uid: The UID of the inspection item.
        report: The report of an inspection check.
    """
    links: list[dict] = [{"role": "inspection-supersedes", "uid": uid}]
    for link, reported in zip(_inspected_links(data),
                              _report_links(data, uid, report)):
        scopes = []
        for scope, current in zip(link["scopes"], reported["scopes"]):
            fresh = dict(scope)
            if current["digest"] is not None:
                fresh["hash"] = current["digest"]
            if "ranges" in current:
                fresh["ranges"] = current["ranges"]
            scopes.append(fresh)
        links.append({
            "role": _ROLE,
            "uid": _renewed_uid(link, reported),
            "scopes": scopes
        })
    for link in data["links"]:
        if link["role"] not in (_ROLE, "inspection-supersedes", "inspector"):
            links.append(dict(link))
    return {
        "SPDX-License-Identifier": data["SPDX-License-Identifier"],
        "copyrights": data["copyrights"],
        "date": None,
        "enabled-by": data["enabled-by"],
        "links": links,
        "pkg-type": "inspection",
        "rationale": None,
        "subject": data["subject"],
        "type": "pkg",
        "verdict": None,
    }


class InspectionCheck(DirectoryState):
    """
    Checks the inspections of the package.

    The check is a function of the inspections and of the content which they
    inspect.  It costs one digest per scope, so it runs in every build.
    """

    def is_build_necessary(self) -> bool:
        return True

    def _state_of(self, target: Item) -> DirectoryState | None:
        build_item = self.director[target.uid]
        if isinstance(build_item, DirectoryState):
            return build_item
        return None

    def _directory_of(self, target: Item) -> str | None:
        return subject_directory(self.director, target)

    def run(self) -> None:
        items = [item for item in self.item.cache.values() if item.enabled]
        bases = []
        for state in self.inputs("source"):
            assert isinstance(state, DirectoryState)
            bases.append(state.directory)
        results = check(items, self._state_of, self._directory_of, bases)
        for result in results:
            if result.state.fails():
                logging.warning("%s: %s", self.uid, result)
        report: dict[str, Any] = {
            "inspections":
            current_digests(items, self._state_of, self._directory_of, bases),
            "strict":
            self["strict"],
            "results": [{
                "detail": result.detail,
                "fails": result.state.fails(),
                "identifier": result.identifier,
                "fails-strict": result.state.fails(strict=True),
                "scope": result.scope,
                "state": result.state.value,
                "subject": result.subject,
                "uid": result.uid
            } for result in results]
        }
        self.json_dump(report)
        self.description.add(
            "Check the digests and the judgements of the inspections and "
            f"produce the report {self.description.path(self.file)}.")


def _linked_person(person: Person, date: str | None) -> str:
    organizations = ", ".join(organization["name"]
                              for organization in person.affiliations(date))
    return f"{person.full_name} ({organizations})" if organizations \
        else person.full_name


def _issue(mapper: BuildItemMapper, link: Link) -> str:
    issue = link.item
    database = issue.parent("issue-member")
    url = mapper.substitute(database["url"], issue)
    identifier = mapper.substitute(database["format-identifier"], issue)
    name = f"{database['name']} {identifier}"
    return f"{mapper.format_link(name, url)} ({link['status']})"


def _optional(value: str | None) -> str:
    return "not recorded" if value is None else value.strip()


def _history(item: Item) -> list[str]:
    rounds: list[str] = []
    while True:
        superseded = _older_rounds(item)
        if not superseded:
            return rounds
        item = superseded[0]
        rounds.append(f"{_optional(item['date'])} "
                      f"({_optional(item['verdict'])})")


def _add_inspected_findings(content: TextContent, findings: list[str]) -> None:
    """
    Add a sentence which relates the inspection to the one finding, or a list
    of the findings which a sentence introduces.
    """
    if not findings:
        return
    content.add("Inspected findings")
    with content.indent():
        if len(findings) == 1:
            content.wrap(f"This inspection relates to {findings[0]}.")
        else:
            content.add_list(
                findings, "This inspection relates to the following findings:")


def _finding_term(content: TextContent, identifier: str, state: str) -> str:
    """
    Return the term of the inspected finding with its state unless it is
    valid.  A findings annex has a section only for a finding which an
    analysis reports, so an absent or a lost finding gets no reference.
    """
    if state in (State.ABSENT.value, State.LOST.value):
        return f"{content.escape(identifier)} ({state})"
    reference = content.reference(finding_label(identifier), identifier)
    if state == State.VALID.value:
        return reference
    return f"{reference} ({state})"


def _methods(item: Item, format_member: Callable[[Link], str]) -> str:
    return list_terms([
        format_member(member) for method in get_methods(item)
        for member in get_citation_group_members(method)
    ]) or "not recorded"


def _add_inspection(content: TextContent, mapper: BuildItemMapper, item: Item,
                    states: dict[tuple[str, str | None, str], dict],
                    format_member: Callable[[Link], str]) -> None:
    with content.section(f"Inspection {item.uid}",
                         label=inspection_label(item)):
        if (item.uid, None, "findings") in states:
            with content.directive("error"):
                content.wrap("This inspection relates to no finding of the "
                             "analyses which its group covers.")
        inspectors = ", ".join(_get_inspectors(item))
        content.add_definition_item("Inspectors", inspectors or "not recorded")
        content.add_definition_item("Date", _optional(item["date"]))
        content.add_definition_item(
            "Verdict",
            _optional(item["verdict"]).replace("-", " "))
        content.add_definition_item("Method", _methods(item, format_member))
        if item["subject"] is not None:
            content.add_definition_item(
                "Subject", mapper.substitute(item["subject"].strip(), item))
        content.add_definition_item(
            "Rationale", mapper.substitute(_optional(item["rationale"]), item))
        issues = [
            _issue(mapper, link) for link in item.links_to_parents("issue")
        ]
        if issues:
            content.add_definition_item("Issues", ", ".join(issues))
        history = _history(item)
        if history:
            content.add_definition_item("Supersedes", ", ".join(history))
        judgement = states.get((item.uid, None, "judgement"))
        if judgement is not None:
            content.add_definition_item("Judgement", judgement["state"])
        _add_scopes(content, item, states)


def _add_scopes(content: TextContent, item: Item,
                states: dict[tuple[str, str | None, str], dict]) -> None:
    """
    Add the scopes of the inspection which the check report has a state for.
    """
    findings: list[str] = []
    for link in item.links_to_parents(_ROLE):
        rendered: set[str] = set()
        for scope in link["scopes"]:
            name = _scope_name(scope)
            result = states.get((item.uid, link.item.uid, name))
            if result is None or name in rendered:
                continue
            rendered.add(name)
            state = result["state"]
            if scope["scope"] == "finding":
                findings.append(
                    _finding_term(content, scope["identifier"], state))
            else:
                content.add_definition_item(
                    content.escape(name),
                    f"{content.escape(link.item.uid)}: {state}")
    _add_inspected_findings(content, findings)


def render_group(content: TextContent, mapper: BuildItemMapper, group: Item,
                 report: dict, format_member: Callable[[Link], str]) -> None:
    """
    Render the inspection group with the states of the check report.

    The label of the section of the group follows from the UID of the group,
    so that a citation group member link to the section survives a change of
    the group name.

    Args:
        content: The content which receives the inspection group.
        mapper: The mapper of the document.
        group: The inspection group item.
        report: The report of the inspection check.
        format_member: Formats a link to the section of a member of the
            citation group of a method.
    """
    states = {
        (result["uid"], result["subject"], result["scope"]): result
        for result in report["results"]
    }
    with content.section(group["name"], label_tail=group.ident):
        undispositioned = [
            result for result in report["results"]
            if result["uid"] == group.uid
        ]
        if undispositioned:
            with content.directive("error"):
                content.add("These findings have no inspection:")
                content.add_list(
                    content.reference(finding_label(result["identifier"]),
                                      result["identifier"])
                    for result in undispositioned)
        content.add(content.convert(mapper.substitute(group["text"], group)))
        members = sorted(
            (link.item for link in group.links_to_children("inspection-member")
             if not is_superseded(link.item)),
            key=lambda item: item.uid)
        for member in members:
            _add_inspection(content, mapper, member, states, format_member)
