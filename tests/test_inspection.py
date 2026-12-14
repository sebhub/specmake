# SPDX-License-Identifier: BSD-2-Clause
""" Tests for the inspection module. """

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

import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from specitems import (CommonMarkContent, ItemSelection, SphinxContent,
                       create_unique_link, data_digest, hash_file,
                       hash_file_lines, lines_digest, load_data)

from specmake.cliupdateinspections import cliupdateinspections
from specmake.directorystate import reference_directory
from specmake.inspection import (State, _add_inspected_findings, _Context,
                                 _finding_term, baseline, current_rounds,
                                 inspected_findings, is_superseded,
                                 item_digest, renew)

from specware import inspection_problems

import specmake.inspection
import specmake.packagemanual

from .util import create_package, get_and_clear_log

_A_TXT = "eilvq1Nks0zj4EdtVb8pG9QaoIXl7PKpaIPlk6oYNv7SL3JCr0jVSvGPVcjR3vE-" \
    "yTFMkmZmoLpj92Y1AAkFZQ=="

_INSPECTIONS = Path(__file__).parent / "spec-packagebuild" / "pkg" / \
    "inspection"


def _build(caplog, tmp_dir: Path):
    package = create_package(caplog, tmp_dir, Path("spec-packagebuild"),
                             ["inspection"])
    check = package.director["/pkg/inspection/check"]
    check.build()
    return package.director, check.json_load()


def _states(report: dict) -> dict[tuple[str, str], str]:
    return {
        (result["uid"], result["scope"]): result["state"]
        for result in report["results"]
    }


def test_inspection_check(caplog, tmpdir):
    director, report = _build(caplog, Path(tmpdir))
    states = _states(report)
    assert report["strict"] is False
    pre = "/pkg/inspection/"
    assert states[(f"{pre}file-ok", "file dir/a.txt")] == "valid"
    assert states[(f"{pre}file-ok",
                   "file dir/e.txt lines 1:1")] == "not baselined"
    assert states[(f"{pre}file-stale", "file dir/a.txt")] == "stale"
    chapter = "file quality-scanner/doc/chapter.rst lines 3:4"
    # The content anchored lines moved to the begin of the file.
    assert states[(f"{pre}file-moved", chapter)] == "valid"
    assert states[(f"{pre}file-shifted", chapter)] == "stale"
    assert states[(f"{pre}file-changed", chapter)] == "stale"
    assert states[(f"{pre}file-lost", "file dir/gone.txt")] == "lost"
    assert states[(f"{pre}file-fixed", "file dir/gone.txt")] == "absent"
    assert (f"{pre}file-fixed", "judgement") not in states
    assert states[(f"{pre}not-baselined", "file dir/a.txt")] == \
        "not baselined"
    assert states[(f"{pre}unjudged", "judgement")] == "unjudged"
    assert states[(f"{pre}non-compliant", "judgement")] == "untracked"
    assert states[(f"{pre}new-round", "file dir/a.txt")] == "valid"
    assert not any(uid == f"{pre}old-round" for uid, _ in states)
    # A superseded round may declare the link to the newer round.
    assert states[(f"{pre}reverse-new", "file dir/a.txt")] == "valid"
    assert not any(uid == f"{pre}reverse-old" for uid, _ in states)
    old = director.item_cache[f"{pre}reverse-old"]
    assert is_superseded(old)
    assert current_rounds(old) == [director.item_cache[f"{pre}reverse-new"]]
    assert states[(f"{pre}item-scope", "item")] == "not baselined"
    # A reference takes the directory of the directory state which provides
    # its files.
    assert states[(f"{pre}file-reference", "file dir/a.txt")] == "valid"
    assert states[(f"{pre}file-reference", "file dir/e.txt")] == \
        "not checked"
    gone = "CPC-2KHYYB Cppcheck variableScope cpukit/gone.c: The scope of the " \
        "variable 'z' can be reduced."
    assert states[(f"{pre}finding-ok",
                   "finding CPC-OVRINA Cppcheck variableScope "
                   "cpukit/a.c: The scope of the variable 'x' can be "
                   "reduced.")] == "not baselined"
    # A member which inspects the finding in another analysis does not
    # disposition the finding of the covered analysis.
    assert states[(f"{pre}finding-other-analysis",
                   "finding CPC-7VCNIL Cppcheck "
                   "variableScope cpukit/b.c: The scope of the variable 'y' "
                   "can be reduced.")] == "absent"
    assert not any(uid == f"{pre}finding-old" for uid, _ in states)
    assert states[(f"{pre}finding-absent", f"finding {gone}")] == "absent"
    undispositioned = sorted(
        (scope
         for (uid, scope), state in states.items() if uid == f"{pre}group"),
        key=lambda scope: scope.split(" ", 1)[1])
    # A member inspects the finding of a.c.  The member which inspects the
    # finding of b.c is superseded or inspects another analysis.
    assert undispositioned == [
        "CPC-GQY46Q Cppcheck checkersReport -: Active checkers: 160/592",
        "CPC-BYHUSI Cppcheck missingIncludeSystem cpukit/b.c: Include file: <stdio.h> "
        "not found.",
        "CPC-AW4UEL Cppcheck syntaxError /elsewhere/c.c: syntax error",
        "CPC-GZXWYB Cppcheck unusedFunction cpukit/dev ice.c: The function 'g' is "
        "never used.",
        "CPC-A3GPTL Cppcheck unusedFunction cpukit/driver#1.c: The "
        "function 'f' is never used.",
        "CPC-7VCNIL Cppcheck variableScope cpukit/b.c: The scope of the "
        "variable 'y' can be reduced."
    ]
    failing = sorted(
        {result["state"]
         for result in report["results"] if result["fails"]})
    assert failing == [
        "lost", "stale", "superseded", "undispositioned", "unjudged",
        "unrelated", "untracked"
    ]
    # A member of a group which covers an analysis has to inspect a finding
    # of it.
    assert states[(f"{pre}finding-other-analysis", "findings")] == "unrelated"
    assert states[(f"{pre}file-fixed", "findings")] == "unrelated"
    assert (f"{pre}finding-ok", "findings") not in states
    # An inspection applies the methods which it and its groups link.  An
    # inspection without a method is not judged.
    details = {
        (result["uid"], result["scope"]): result["detail"]
        for result in report["results"]
    }
    assert details[(f"{pre}no-method", "judgement")] == \
        "no method is recorded"
    assert details[(f"{pre}unjudged", "judgement")] == \
        "no date, inspectors, verdict is recorded"
    assert (f"{pre}finding-ok", "judgement") not in states
    strict = sorted({
        result["state"]
        for result in report["results"] if result["fails-strict"]
    })
    assert strict == [
        "lost", "not baselined", "not checked", "stale", "superseded",
        "undispositioned", "unjudged", "unrelated", "untracked"
    ]

    details = {
        (result["uid"], result["scope"]): result["detail"]
        for result in report["results"]
    }
    assert details[(f"{pre}file-moved", chapter)] == \
        "the digest matches at lines 1:2"
    moved = report["inspections"][f"{pre}file-moved"][0]["scopes"][0]
    assert moved["ranges"] == [[1, 2]]
    shifted = report["inspections"][f"{pre}file-shifted"][0]["scopes"][0]
    assert shifted["ranges"] == [[3, 4]]
    assert shifted["digest"] != moved["digest"]
    log = get_and_clear_log(caplog)
    assert "WARNING /pkg/inspection/check: STALE /pkg/inspection/file-stale " \
        "file dir/a.txt: expected " in log

    # The report carries the current digests in the order of the item.
    digests = report["inspections"][f"{pre}file-ok"]
    assert digests[0]["uid"] == "/pkg/source/test-files"
    assert digests[0]["scopes"][0]["digest"] == _A_TXT
    assert digests[0]["scopes"][0]["scope"] == {
        "anchor": "line",
        "file": "dir/a.txt",
        "ranges": None,
        "scope": "file"
    }
    assert digests[1]["scopes"][0]["digest"] is not None
    item = director.item_cache["/req/usage-constraints"]
    assert report["inspections"][f"{pre}item-scope"][0]["scopes"][0][
        "digest"] == item_digest(item)
    assert report["inspections"][f"{pre}file-lost"][0]["scopes"][0][
        "digest"] is None

    # A target without a directory leaves its file scopes not checked.
    item = director.item_cache[f"{pre}file-ok"]
    item.data["links"][0]["uid"] = "/pkg/component"
    director.item_cache.reinitialize_links()
    check = director["/pkg/inspection/check"]
    check.build()
    states = _states(check.json_load())
    assert states[(f"{pre}file-ok", "file dir/a.txt")] == "not checked"


def test_inspection_superseded_target(caplog, tmpdir):
    director, report = _build(caplog, Path(tmpdir))
    pre = "/pkg/inspection/"
    results = {
        (result["uid"], result["scope"]): result
        for result in report["results"]
    }

    # An item scope on the current round is checked as usual.
    assert results[(f"{pre}sample-current", "item")]["state"] == \
        "not baselined"

    # An item scope on a superseded round fails, even with a digest which
    # matches the superseded round.
    for sample, target in (("sample-superseded", "old-round"), ("sample-split",
                                                                "split-old")):
        data = load_data(str(_INSPECTIONS / f"{sample}.yml"))
        assert data["links"][0]["scopes"][0]["hash"] == item_digest(
            director.item_cache[f"{pre}{target}"])
    superseded = results[(f"{pre}sample-superseded", "item")]
    assert superseded["state"] == "superseded"
    assert superseded["fails"]
    assert superseded["detail"] == \
        f"{pre}old-round is superseded by {pre}new-round"
    split = results[(f"{pre}sample-split", "item")]
    assert split["state"] == "superseded"
    assert split["detail"] == \
        f"{pre}split-old is superseded by {pre}split-a, {pre}split-b"

    # The report names each linked superseded round.  It reports the current
    # round of a link to a round with exactly one current round.
    link = report["inspections"][f"{pre}sample-superseded"][0]
    assert link["uid"] == f"{pre}new-round"
    assert link["superseded"] == f"{pre}old-round"
    assert link["scopes"][0]["digest"] == item_digest(
        director.item_cache[f"{pre}new-round"])
    link = report["inspections"][f"{pre}sample-split"][0]
    assert link["uid"] == f"{pre}split-old"
    assert link["superseded"] == f"{pre}split-old"
    assert "superseded" not in report["inspections"][f"{pre}sample-current"][0]

    # The baseline keeps the scopes of a link to a superseded round, also of a
    # round with several current rounds.
    for sample in ("sample-superseded", "sample-split"):
        data = load_data(str(_INSPECTIONS / f"{sample}.yml"))
        data["links"][0]["scopes"][0]["hash"] = None
        assert baseline(data, f"{pre}{sample}", report) == 0
        assert data["links"][0]["scopes"][0]["hash"] is None

    # A new round moves the link to the current round.
    data = load_data(str(_INSPECTIONS / "sample-superseded.yml"))
    uid = f"{pre}sample-superseded"
    new = renew(data, uid, report)
    assert new["links"][1] == {
        "role": "inspection-subject",
        "uid": f"{pre}new-round",
        "scopes": [{
            "scope": "item",
            "hash": link_digest(report, uid)
        }]
    }
    data = load_data(str(_INSPECTIONS / "sample-split.yml"))
    new = renew(data, f"{pre}sample-split", report)
    assert new["links"][1]["uid"] == "split-old"

    # An absolute UID of the same inspected item matches the report.
    data = load_data(str(_INSPECTIONS / "sample-superseded.yml"))
    data["links"][0]["uid"] = f"{pre}old-round"
    assert renew(data, uid, report)["links"][1]["uid"] == f"{pre}new-round"

    # A report built for another inspected item is rejected.
    data = load_data(str(_INSPECTIONS / "sample-superseded.yml"))
    data["links"][0]["uid"] = "split-old"
    with pytest.raises(
            ValueError,
            match="the inspection subject links of .* changed since"):
        renew(data, uid, report)


def test_inspection_subject_through_proxy(caplog, tmpdir):
    director, _ = _build(caplog, Path(tmpdir))
    uid = "/pkg/inspection/finding-ok"
    item = director.item_cache[uid]
    item.data["links"][0]["uid"] = "../spamr/cppcheck-proxy"
    director.item_cache.reinitialize_links()
    check = director["/pkg/inspection/check"]
    check.build()
    report = check.json_load()

    # The report names the member which the check inspects and the proxy
    # which the item links.
    link = report["inspections"][uid][0]
    assert link["uid"] == "/pkg/spamr/cppcheck"
    assert link["linked"] == "/pkg/spamr/cppcheck-proxy"
    assert link["scopes"][0]["digest"] is not None

    # The item in the workspace links the proxy, so the report matches it.
    data = load_data(str(_INSPECTIONS / "finding-ok.yml"))
    data["links"][0]["uid"] = "../spamr/cppcheck-proxy"
    assert baseline(data, uid, report) == 1
    assert data["links"][0]["scopes"][0]["hash"] == \
        link["scopes"][0]["digest"]
    data["links"][0]["scopes"][0]["hash"] = None
    new = renew(data, uid, report)
    assert new["links"][1]["uid"] == "../spamr/cppcheck-proxy"

    # The link to the member is another link than the one of the report.
    data = load_data(str(_INSPECTIONS / "finding-ok.yml"))
    with pytest.raises(
            ValueError,
            match="the inspection subject links of .* changed since"):
        baseline(data, uid, report)


def link_digest(report: dict, uid: str) -> str:
    """ Return the digest of the first scope of the first link. """
    return report["inspections"][uid][0]["scopes"][0]["digest"]


def test_inspection_check_no_analysis(caplog, tmpdir):
    package = create_package(caplog, Path(tmpdir), Path("spec-packagebuild"),
                             ["inspection", "inspection-error"])
    with pytest.raises(ValueError,
                       match="^/pkg/inspection/finding-no-analysis: the "
                       "analysis /pkg/spamr/rtems is no directory "
                       "state with SARIF files$"):
        package.director["/pkg/inspection/check"].build()


def test_inspection_check_no_state(caplog, tmpdir):
    package = create_package(caplog, Path(tmpdir), Path("spec-packagebuild"),
                             ["inspection", "inspection-no-state"])
    with pytest.raises(ValueError,
                       match="^/pkg/inspection/finding-no-state: the "
                       "analysis /ref/test-files is no directory "
                       "state with SARIF files$"):
        package.director["/pkg/inspection/check"].build()


def test_reference_directory(caplog, tmpdir):
    package = create_package(caplog, Path(tmpdir), Path("spec-packagebuild"),
                             ["inspection"])
    director = package.director
    item_cache = director.item_cache
    reference = item_cache["/ref/misc"]
    assert reference_directory(director, reference) is None
    component = item_cache["/pkg/component"]
    create_unique_link(component, reference, {
        "role": "reference-directory",
        "uid": reference.uid
    })
    with pytest.raises(ValueError,
                       match="^/ref/misc: /pkg/component provides the files "
                       "of the reference but is no directory state$"):
        reference_directory(director, reference)
    reference = item_cache["/ref/test-files"]
    assert reference_directory(
        director, reference) == director["/pkg/source/test-files"].directory
    create_unique_link(item_cache["/pkg/source/a"], reference, {
        "role": "reference-directory",
        "uid": reference.uid
    })
    with pytest.raises(ValueError,
                       match="^/ref/test-files: the directory states "
                       "/pkg/source/test-files, /pkg/source/a provide the "
                       "files of the reference$"):
        reference_directory(director, reference)


def test_inspection_subject_item_scope(caplog, tmpdir):
    package = create_package(caplog, Path(tmpdir), Path("spec-packagebuild"),
                             ["test-plan"])
    director = package.director
    item_cache = director.item_cache
    reference = item_cache["/ref/misc"]
    assert "workspace-hash" in reference.data
    validation = item_cache["/rtems/val/by-inspection"]
    create_unique_link(
        validation, reference, {
            "role": "inspection-subject",
            "scopes": [{
                "hash": item_digest(reference),
                "scope": "item"
            }],
            "uid": reference.uid
        })
    director["/pkg/steps/rtems-item-cache"].validate_using_test_results()
    assert inspection_problems(validation) == []


def test_inspection_finding_identity(caplog, tmpdir):
    package = create_package(caplog, Path(tmpdir), Path("spec-packagebuild"),
                             ["inspection", "paf-spamr"])
    check = package.director["/pkg/inspection/check"]
    check.build()
    report = check.json_load()
    states = _states(report)
    nopinion = "finding NOP-5U2JQX nopinion TN-0009/back-to-back-store " \
        "LIBDIR/librtemscpu.a/m.o f: TN-0009 back-to-back-store"
    assert states[("/pkg/spamr/inspection-nopinion",
                   nopinion)] == "not baselined"
    # The digest covers the identity of the finding and not its count
    digest = report["inspections"]["/pkg/spamr/inspection-nopinion"][0][
        "scopes"][0]["digest"]
    assert digest == data_digest({
        "finding": [
            "nopinion", "TN-0009/back-to-back-store",
            "LIBDIR/librtemscpu.a/m.o", "f", "TN-0009 back-to-back-store",
            None, 0
        ]
    })
    item = package.director.item_cache["/pkg/spamr/inspection-nopinion"]
    item.data["links"][0]["scopes"][0]["hash"] = digest
    check.build()
    report = check.json_load()
    assert _states(report)[("/pkg/spamr/inspection-nopinion",
                            nopinion)] == "valid"
    # A scope with a digest and without ranges stays as it is
    assert baseline(item.data, "/pkg/spamr/inspection-nopinion", report) == 0
    # Each finding of a covered analysis needs an inspection
    scanner = sorted((scope for (uid, scope), state in states.items()
                      if uid == "/pkg/spamr/group-quality-scanner"),
                     key=lambda scope: scope.split(" ", 1)[1])
    assert scanner == [
        "QSC-52256U QualityScanner TBC /pkg/component /pkg/component:/name: TBC found",
        "QSC-3B57TE QualityScanner TBC /pkg/source/doc-a: source/a.rst: TBC found",
        "QSC-O5IZWM QualityScanner TBD /pkg/source/doc-a: source/a.rst: TBD found",
        "QSC-N6LNMA QualityScanner TBD /rtems/req/action /rtems/req/action:/text: "
        "TBD found"
    ]


_N_O = "sha-256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"


def test_inspection_finding_pattern(caplog, tmpdir):
    package = create_package(caplog, Path(tmpdir), Path("spec-packagebuild"),
                             ["inspection", "paf-spamr"])
    uid = "/pkg/spamr/inspection-nopinion"
    item = package.director.item_cache[uid]
    scope = {
        "scope": "finding-pattern",
        "file": "LIBDIR/librtemscpu.a/*.o",
        "logical-location": "f",
        "message": "TN-0009 back-to-back-store",
        "rule": "TN-0009/back-to-back-store",
        "tool": "nopinion",
        "hash": None
    }
    item.data["links"][0]["scopes"] = [scope]
    check = package.director["/pkg/inspection/check"]
    check.build()
    report = check.json_load()
    states = _states(report)
    name = "finding pattern nopinion TN-0009/back-to-back-store " \
        "LIBDIR/librtemscpu.a/*.o f: TN-0009 back-to-back-store"
    assert states[(uid, name)] == "not baselined"
    # The digest covers the content of the matched artifacts
    digest = report["inspections"][uid][0]["scopes"][0]["digest"]
    assert digest == data_digest({"finding-pattern": [_N_O]})
    scope["hash"] = digest
    check.build()
    report = check.json_load()
    states = _states(report)
    assert states[(uid, name)] == "valid"
    # A scope with a digest and without ranges stays as it is
    assert baseline(item.data, uid, report) == 0
    # The pattern dispositions the finding of m.o, and not the finding of
    # app.exe with the same rule and message.
    group = [
        scope for (group_uid, scope), state in states.items()
        if group_uid == "/pkg/spamr/group-nopinion"
    ]
    assert group == [
        "NOP-JTB64K nopinion TN-0009/back-to-back-store LIBDIR/app.exe g: "
        "TN-0009 back-to-back-store"
    ]
    # The logical location is exact
    scope["logical-location"] = "g"
    check.build()
    name = "finding pattern nopinion TN-0009/back-to-back-store " \
        "LIBDIR/librtemscpu.a/*.o g: TN-0009 back-to-back-store"
    assert _states(check.json_load())[(uid, name)] == "stale"
    # A pattern without a digest which matches no finding is stale
    scope["hash"] = None
    check.build()
    assert _states(check.json_load())[(uid, name)] == "stale"
    # The check skips a scope which is not enabled.  It inspects no finding
    # and the report keeps its digest.
    scope["logical-location"] = "f"
    scope["hash"] = digest
    scope["enabled-by"] = {"not": "pkg.bsp.sparc.gr712rc"}
    check.build()
    report = check.json_load()
    states = _states(report)
    name = "finding pattern nopinion TN-0009/back-to-back-store " \
        "LIBDIR/librtemscpu.a/*.o f: TN-0009 back-to-back-store"
    assert states[(uid, name)] == "valid"
    scope["enabled-by"] = "no-such-enable"
    check.build()
    report = check.json_load()
    states = _states(report)
    assert (uid, name) not in states
    assert report["inspections"][uid][0]["scopes"][0]["digest"] == digest
    assert not any(result["fails"]
                   for result in report["results"] if result["uid"] == uid)
    assert "NOP-5U2JQX nopinion TN-0009/back-to-back-store " \
        "LIBDIR/librtemscpu.a/m.o f: TN-0009 back-to-back-store" in [
            scope for (group_uid, scope), state in states.items()
            if group_uid == "/pkg/spamr/group-nopinion"
        ]
    assert baseline(item.data, uid, report) == 0
    # Of two scopes with the same criteria, the enabled one gives the state
    twin = dict(scope, hash="x")
    item.data["links"][0]["scopes"] = [scope, twin]
    twin["enabled-by"] = {"not": "no-such-enable"}
    check.build()
    assert _states(check.json_load())[(uid, name)] == "stale"
    item.data["links"][0]["scopes"] = [twin, scope]
    twin["enabled-by"] = "no-such-enable"
    scope["enabled-by"] = {"not": "no-such-enable"}
    check.build()
    assert _states(check.json_load())[(uid, name)] == "valid"


def _pattern_context(tmp_path: Path, results: list[dict],
                     artifacts: list[dict]) -> tuple[_Context, dict]:
    sarif = tmp_path / "a.sarif"
    sarif.write_text(json.dumps({
        "runs": [{
            "tool": {
                "driver": {
                    "name": "t"
                }
            },
            "artifacts": artifacts,
            "results": results
        }]
    }),
                     encoding="utf-8")
    state = SimpleNamespace(files=lambda: [str(sarif)])
    context = _Context(lambda target: state, lambda target: None,
                       [str(tmp_path)])
    scope = {
        "scope": "finding-pattern",
        "file": "*.c",
        "message": "m",
        "rule": "r",
        "tool": "t",
        "hash": None
    }
    return context, scope


def _result(index: int) -> dict:
    return {
        "ruleId": "r",
        "message": {
            "text": "m"
        },
        "locations": [{
            "physicalLocation": {
                "artifactLocation": {
                    "index": index
                }
            }
        }]
    }


def test_finding_pattern_digest(monkeypatch, tmpdir):
    tmp_path = Path(tmpdir)
    (tmp_path / "a.c").write_text("a\n", encoding="utf-8")
    (tmp_path / "b.c").write_text("a\n", encoding="utf-8")
    artifacts = [{
        "location": {
            "uri": "a.c"
        }
    }, {
        "location": {
            "uri": "b.c"
        }
    }, {
        "location": {
            "uri": "x.c"
        },
        "hashes": {
            "sha-256": "00"
        }
    }, {
        "location": {
            "uri": "gone.c"
        }
    }]
    target = SimpleNamespace(uid="/a")
    user = SimpleNamespace(uid="/u")
    # Two artifacts with the same content give one digest.  An artifact
    # without a digest in the log gets the digest of its file.
    context, scope = _pattern_context(tmp_path,
                                      [_result(0), _result(1)], artifacts)
    same = data_digest({"finding-pattern": [hash_file(str(tmp_path / "a.c"))]})
    assert context.locate(scope, target, user) == (same, None)
    context, scope = _pattern_context(tmp_path,
                                      [_result(0), _result(2)], artifacts)
    assert context.locate(scope, target, user)[0] == data_digest({
        "finding-pattern":
        sorted([hash_file(str(tmp_path / "a.c")), "sha-256:00"])
    })
    scope["file"] = "z*"
    assert context.locate(scope, target, user) == (None, None)
    # A location without an artifact index takes the digest of the artifact
    # with the same URI
    uri_only = _result(0)
    uri_only["locations"][0]["physicalLocation"]["artifactLocation"] = {
        "uri": "x.c"
    }
    context, scope = _pattern_context(tmp_path, [uri_only], artifacts)
    assert context.locate(scope, target, user)[0] == data_digest(
        {"finding-pattern": ["sha-256:00"]})
    # Each artifact is hashed once
    hashed: list[str] = []

    def _hash_file(path: str) -> str:
        hashed.append(path)
        return hash_file(path)

    monkeypatch.setattr(specmake.inspection, "hash_file", _hash_file)
    context, scope = _pattern_context(tmp_path,
                                      [_result(0), _result(0)], artifacts)
    assert context.locate(scope, target, user) == (same, None)
    assert hashed == [str(tmp_path / "a.c")]
    # A symbolic link gives the digest of the file which it refers to
    (tmp_path / "l.c").symlink_to("a.c")
    context, scope = _pattern_context(tmp_path, [_result(0)], [{
        "location": {
            "uri": "l.c"
        }
    }])
    assert context.locate(scope, target, user) == (same, None)
    # An item or a document artifact takes the digest of the log
    items = [{
        "properties": {
            "uid": "/x",
            "kind": "item"
        },
        "hashes": {
            "sha-256": "01"
        }
    }, {
        "properties": {
            "uid": "/x",
            "kind": "document",
            "path": "d.c"
        },
        "hashes": {
            "sha-256": "02"
        }
    }]
    context, scope = _pattern_context(tmp_path,
                                      [_result(0), _result(1)], items)
    scope["file"] = "/x*"
    assert context.locate(scope, target, user)[0] == data_digest(
        {"finding-pattern": ["sha-256:01", "sha-256:02"]})
    # The loadable digest of a member takes precedence over the digest of
    # its content
    members = [{
        "location": {
            "uri": "a.a"
        }
    }, {
        "location": {
            "uri": "m.o"
        },
        "parentIndex": 0,
        "hashes": {
            "sha-256": "03"
        },
        "properties": {
            "loadable-sha-256": "04"
        }
    }, {
        "location": {
            "uri": "n.o"
        },
        "parentIndex": 0,
        "hashes": {
            "sha-256": "05"
        }
    }]
    context, scope = _pattern_context(tmp_path,
                                      [_result(1), _result(2)], members)
    scope["file"] = "a.a/*"
    assert context.locate(scope, target, user)[0] == data_digest(
        {"finding-pattern": ["loadable-sha-256:04", "sha-256:05"]})
    context, scope = _pattern_context(tmp_path, [_result(3)], artifacts)
    with pytest.raises(ValueError,
                       match="^/u: the artifact gone.c of the analysis /a "
                       "has no digest$"):
        context.locate(scope, target, user)


def test_inspection_group(caplog, tmpdir):
    package = create_package(caplog, Path(tmpdir), Path("spec-packagebuild"),
                             ["inspection", "sphinx-builder"])
    package.director["/pkg/inspection/check"].build()
    doc = package.director["/pkg/deployment/doc"]
    text = doc.substitute("${.:/inspection-group:1:/pkg/inspection/group}")
    # The error box of the findings without an inspection begins the
    # section.
    assert text.startswith(""".. _PkgInspectionGroup:

Static analysis
---------------

.. error::

    These findings have no inspection:

    - :ref:`CPC-GQY46Q <FindingCPCGQY46Q>`
""")
    # The group text, the subject and the rationale are substituted in the
    # context of their item.  The MyST code span of the group text becomes a
    # reStructuredText literal.
    assert "FindingCPC7VCNIL>`\n\nThe members of Static analysis " \
        "inspect the ``findings``.\n" in text
    assert """Inspection /pkg/inspection/finding-ok
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Inspectors
    Erika Mustermann (New Company)

Date
    2026-11-24

Verdict
    not applicable

Method
    `The Title, Review <pkg/doc/method.html#methodreview>`__
    :cite:`PkgDeploymentDoc` and `The Title, Interview
    <pkg/doc/method.html#methodinterview>`__ :cite:`PkgDeploymentDoc`

Subject
    Inspection of the artefact of 2026-11-24.

Rationale
    The artefact of 2026-11-24 needs no change.
""" in text
    assert """Supersedes
    2026-11-24 (not-applicable)""" in text
    assert """Supersedes
    2026-11-20 (compliant)""" in text
    # An error box begins the section of an inspection which relates to no
    # finding of the analyses which its group covers.
    assert """Inspection /pkg/inspection/finding-other-analysis
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

.. error::

    This inspection relates to no finding of the analyses which its group
    covers.
""" in text
    assert "Inspection /pkg/inspection/finding-ok\n" \
        "^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^\n\nInspectors" in text
    assert "Issues\n    `Issue issue 42 <https://www.foo.org/bar?id=42>`__ " \
        "(closed)" in text
    assert """Inspectors
    not recorded

Date
    not recorded""" in text
    assert "Judgement\n    unjudged\n" in text
    assert "file dir/gone.txt\n    /pkg/source/test-files: absent\n" in text
    # The section of an inspection has a label, which a disposition in a
    # findings annex references.
    assert ".. _InspectionPkgInspectionFindingOk:\n\nInspection " \
        "/pkg/inspection/finding-ok\n" in text
    # A finding scope references the section of the finding in a findings
    # annex.
    # The definition list of the inspection relates the inspection to the
    # inspected finding with the state of the check unless it is valid.
    assert "Inspected findings\n    This inspection relates to " \
        ":ref:`CPC-OVRINA <FindingCPCOVRINA>` (not\n    baselined).\n" \
        in text
    # An absent finding has no section in a findings annex, so the inspection
    # names it by its identifier without a reference.
    assert "This inspection relates to CPC-7VCNIL (absent).\n" in text
    # The section of an inspection leaves out a scope which is not enabled
    item = package.director.item_cache["/pkg/inspection/finding-ok"]
    scopes = item.data["links"][0]["scopes"]
    scopes.append({
        **scopes[0], "identifier": "CPC-DISABL",
        "enabled-by": "no-such-enable"
    })
    package.director["/pkg/inspection/check"].build()
    text = doc.substitute("${.:/inspection-group:1:/pkg/inspection/group}")
    assert "CPC-DISABL" not in text
    assert ":ref:`CPC-OVRINA <FindingCPCOVRINA>`" in text
    # The section of an inspection shows the scopes which the check judged.
    # The document may render under another enabled set than the check.
    scopes[-1]["enabled-by"] = True
    text = doc.substitute("${.:/inspection-group:1:/pkg/inspection/group}")
    assert "CPC-DISABL" not in text
    package.director["/pkg/inspection/check"].build()
    scopes[-1]["enabled-by"] = "no-such-enable"
    text = doc.substitute("${.:/inspection-group:1:/pkg/inspection/group}")
    assert "CPC-DISABL" in text
    package.director["/pkg/inspection/check"].build()
    # The enabled set of the component of the inspection subject decides
    # whether a scope is enabled, not the enabled set of the caller.
    item_cache = package.director.item_cache
    group = item_cache["/pkg/inspection/group"]
    finding = SimpleNamespace(identifier="CPC-DISABL")
    selection = ItemSelection(item_cache,
                              [*item_cache.enabled_set, "no-such-enable"])
    with item_cache.selection(selection):
        text = doc.substitute("${.:/inspection-group:1:/pkg/inspection/group}")
        assert inspected_findings(group)("/pkg/spamr/cppcheck",
                                         finding) is None
    assert "CPC-DISABL" not in text
    # A scope has the state of the check of its own inspection subject.  The
    # scope of another analysis with the same criteria is not enabled.
    create_unique_link(
        item, item_cache["/pkg/spamr/clang-analyzer"], {
            "role": "inspection-subject",
            "scopes": [{
                **scopes[0], "enabled-by": "no-such-enable"
            }],
            "uid": "/pkg/spamr/clang-analyzer"
        })
    package.director["/pkg/inspection/check"].build()
    report = package.director["/pkg/inspection/check"].json_load()
    assert [
        result["subject"] for result in report["results"]
        if result["uid"] == item.uid and "CPC-OVRINA" in result["scope"]
    ] == ["/pkg/spamr/cppcheck"]
    text = doc.substitute("${.:/inspection-group:1:/pkg/inspection/group}")
    assert text.count(":ref:`CPC-OVRINA <FindingCPCOVRINA>`") == 1
    # An error box lists the findings without an inspection by their
    # identifiers, each a reference to the section of the finding.
    assert "    - :ref:`CPC-GQY46Q <FindingCPCGQY46Q>`\n\n" \
        "    - :ref:`CPC-BYHUSI <FindingCPCBYHUSI>`\n" in text
    assert ".. table::" not in text
    # A round without scopes and without a judgement result has no table.
    text = doc.substitute(
        "${.:/inspection-group:1:/pkg/inspection/group-history}")
    assert "Subject\n    Review without scopes.\n" in text
    # The affiliation follows the date 2021-11-26 of the inspection.
    assert """Inspectors
    Erika Mustermann (Old Company), Reviewer A""" in text
    assert ".. table::" not in text
    text = doc.substitute(
        "${.:/inspection-group:1:/pkg/inspection/group-empty}")
    assert text == """.. _PkgInspectionGroupEmpty:

No inspections
--------------

The group has no members."""


def _summary(director) -> str:
    director["/pkg/inspection/check"].build()
    summary = director["/pkg/deployment/doc-package-summary"]
    # The repositories of the fixture package are not built.
    summary.item["list-repositories"] = False
    summary.build(force=True)
    with open(summary.file, "r", encoding="utf-8") as src:
        return src.read()


def test_package_summary(caplog, tmpdir):
    package = create_package(caplog, Path(tmpdir), Path("spec-packagebuild"),
                             ["inspection", "package-manual"])
    director = package.director
    text = _summary(director)
    report = director["/pkg/inspection/check"].json_load()
    total = len(report["results"])
    failed = [result for result in report["results"] if result["fails"]]
    assert f"{total - len(failed)} of {total} inspection scopes pass" in text
    assert "| Specification | ❌" in text
    assert "## Failed inspections" in text
    assert "/pkg/inspection/file-stale" in text
    assert "/pkg/inspection/not-baselined" not in text

    # The release gate also fails the scopes which are not baselined.
    director.item_cache["/pkg/inspection/check"]["strict"] = True
    text = _summary(director)
    report = director["/pkg/inspection/check"].json_load()
    assert report["strict"] is True
    failed = [result for result in report["results"] if result["fails-strict"]]
    assert f"{total - len(failed)} of {total} inspection scopes pass" in text
    assert "/pkg/inspection/not-baselined" in text


def test_package_summary_passed():
    aggregations = specmake.packagemanual._Aggregations([], [], [], [], [])
    area = specmake.packagemanual._specification_area(
        aggregations, False, specmake.packagemanual._Inspections([], 3))
    assert area[:3] == ("Specification", "✅",
                        "root not inspected, 3 of 3 inspection scopes pass")


def test_state_fails():
    assert State.STALE.fails()
    assert not State.NOT_CHECKED.fails()
    assert State.NOT_CHECKED.fails(strict=True)
    assert not State.ABSENT.fails(strict=True)
    assert not State.VALID.fails(strict=True)


def test_lines_digest():
    # The content search of specitems computes the digest of
    # hash_file_lines() on lines in memory.  Both have to agree.
    path = Path(__file__).parent / "test-files" / "quality-scanner" / "doc" / \
        "chapter.rst"
    lines = path.read_bytes().splitlines()
    for ranges in ([(1, 2)], [(1, 1), (3, 6)], [(6, 6)], [(5, 9)]):
        assert lines_digest(lines,
                            ranges) == hash_file_lines(str(path), ranges)


def _report(uid: str, digests: list[list[tuple[dict, str | None]]]) -> dict:
    return {
        "inspections": {
            uid: [{
                "uid":
                "/source/test-files",
                "scopes": [{
                    "scope": scope,
                    "digest": digest
                } for scope, digest in link]
            } for link in digests]
        },
        "results": []
    }


def test_baseline_moved_ranges():
    data = load_data(str(_INSPECTIONS / "file-moved.yml"))
    scope = dict(data["links"][0]["scopes"][0])
    digest = scope.pop("hash")
    report = _report("/i", [[(scope, digest)]])
    report["inspections"]["/i"][0]["scopes"][0]["ranges"] = [[1, 2]]
    assert baseline(data, "/i", report) == 1
    assert data["links"][0]["scopes"][0]["ranges"] == [[1, 2]]
    assert data["links"][0]["scopes"][0]["hash"] == digest
    new = renew(load_data(str(_INSPECTIONS / "file-moved.yml")), "/i", report)
    assert new["links"][1]["scopes"][0]["ranges"] == [[1, 2]]


def _data() -> dict:
    return load_data(str(_INSPECTIONS / "file-ok.yml"))


def test_baseline():
    data = _data()
    report = _report("/i", [[({
        "anchor": "line",
        "file": "dir/a.txt",
        "ranges": None,
        "scope": "file"
    }, "x")],
                            [({
                                "anchor": "line",
                                "file": "dir/e.txt",
                                "ranges": [[1, 1]],
                                "scope": "file"
                            }, "y")]])
    assert baseline(data, "/i", report) == 1
    # A recorded digest stays.
    assert data["links"][0]["scopes"][0]["hash"] == _A_TXT
    assert data["links"][1]["scopes"][0]["hash"] == "y"
    assert baseline(data, "/i", report) == 0
    data["links"][1]["scopes"][0]["hash"] = None
    report["inspections"]["/i"][1]["scopes"][0]["digest"] = None
    assert baseline(data, "/i", report) == 0
    with pytest.raises(ValueError, match="the report has no inspection /j"):
        baseline(data, "/j", report)
    data["links"][1]["scopes"][0]["file"] = "dir/b.txt"
    with pytest.raises(
            ValueError,
            match="the inspection subject links of /i changed since the build"
    ):
        baseline(data, "/i", report)


def test_renew():
    data = load_data(str(_INSPECTIONS / "file-fixed.yml"))
    data["links"].append({"role": "inspector", "uid": "/person/p0001"})
    report = _report("/i", [[({
        "anchor": "line",
        "file": "dir/gone.txt",
        "ranges": None,
        "scope": "file"
    }, None)]])
    new = renew(data, "/i", report)
    assert new["date"] is None
    assert new["verdict"] is None
    assert new["subject"] == "Inspection of the artefact."
    assert new["rationale"] is None
    assert "inspectors" not in new
    assert new["pkg-type"] == "inspection"
    assert new["links"] == [{
        "role": "inspection-supersedes",
        "uid": "/i"
    }, {
        "role":
        "inspection-subject",
        "uid":
        "../source/test-files",
        "scopes": [{
            "anchor": "line",
            "file": "dir/gone.txt",
            "hash": _A_TXT,
            "ranges": None,
            "scope": "file"
        }]
    }, {
        "role": "inspection-member",
        "uid": "group"
    }, {
        "role": "issue",
        "status": "closed",
        "uid": "../issue/issue"
    }]


def test_renew_keeps_the_digest_of_gone_content():
    # The renewed round of a corrected finding keeps the finding scope with
    # its recorded digest, so that the check reports the finding as absent
    # and the round still relates to a finding of the covered analysis.
    data = load_data(str(_INSPECTIONS / "finding-absent.yml"))
    scope = dict(data["links"][0]["scopes"][0])
    recorded = scope.pop("hash")
    assert recorded is not None
    report = _report("/i", [[(scope, None)]])
    report["inspections"]["/i"][0]["uid"] = "/spamr/cppcheck"
    new = renew(data, "/i", report)
    assert new["links"][1]["scopes"][0]["hash"] == recorded

    # A scope without a recorded digest stays without one.
    data["links"][0]["scopes"][0]["hash"] = None
    new = renew(data, "/i", report)
    assert new["links"][1]["scopes"][0]["hash"] is None


def _spec(tmp_path: Path) -> Path:
    spec = tmp_path / "spec"
    (spec / "pkg" / "inspection").mkdir(parents=True)
    shutil.copy(_INSPECTIONS / "file-ok.yml", spec / "pkg" / "inspection")
    return spec


def _run(tmp_path: Path, *args: str) -> None:
    cliupdateinspections([
        "specupdateinspections", "--spec-directory",
        str(tmp_path / "spec"), "--cache-directory",
        str(tmp_path / "cache"), *args
    ])


def test_cliupdateinspections(caplog, tmpdir):
    tmp_path = Path(tmpdir)
    _, report = _build(caplog, tmp_path / "build")
    report_file = tmp_path / "report.json"
    report_file.write_text(json.dumps(report), encoding="utf-8")
    spec = _spec(tmp_path)
    item_file = spec / "pkg" / "inspection" / "file-ok.yml"
    uid = "/pkg/inspection/file-ok"
    _run(tmp_path, uid, str(report_file))
    data = load_data(str(item_file))
    assert data["links"][0]["scopes"][0]["hash"] == _A_TXT
    assert data["links"][1]["scopes"][0]["hash"] is not None
    before = item_file.read_text(encoding="utf-8")
    _run(tmp_path, uid, str(report_file))
    assert item_file.read_text(encoding="utf-8") == before
    output = tmp_path / "new.yml"
    _run(tmp_path, "--renew", "--output", str(output), uid, str(report_file))
    assert load_data(str(output))["links"][0] == {
        "role": "inspection-supersedes",
        "uid": uid
    }


def test_cliupdateinspections_errors(tmpdir):
    tmp_path = Path(tmpdir)
    _spec(tmp_path)
    report_file = tmp_path / "report.json"
    report_file.write_text(json.dumps({"inspections": {}}), encoding="utf-8")
    uid = "/pkg/inspection/file-ok"
    with pytest.raises(SystemExit, match="--renew needs an --output file"):
        _run(tmp_path, "--renew", uid, str(report_file))
    with pytest.raises(SystemExit, match="there is no item /nope"):
        _run(tmp_path, "/nope", str(report_file))
    with pytest.raises(SystemExit,
                       match=f"{uid}: the report has no inspection {uid}"):
        _run(tmp_path, uid, str(report_file))


def test_inspected_findings():
    content = SphinxContent(context="CC-BY-SA-4.0")
    _add_inspected_findings(content, [])
    assert not list(content)
    _add_inspected_findings(content, ["A", "B"])
    assert "\n".join(content) == """Inspected findings
    This inspection relates to the following findings:

    - A

    - B"""


def test_finding_term():
    content = SphinxContent(context="CC-BY-SA-4.0")
    # A reported finding references its section in the SPAMR.
    assert _finding_term(content, "CPC-A", "valid") == \
        ":ref:`CPC-A <FindingCPCA>`"
    assert _finding_term(content, "CPC-A", "stale") == \
        ":ref:`CPC-A <FindingCPCA>` (stale)"
    # The SPAMR has no section of a finding which no analysis reports.
    assert _finding_term(content, "CPC-A", "absent") == "CPC-A (absent)"
    assert _finding_term(content, "CPC-A", "lost") == "CPC-A (lost)"
