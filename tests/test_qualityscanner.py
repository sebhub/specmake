# SPDX-License-Identifier: BSD-2-Clause
""" Tests for the qualityscanner module. """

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

import importlib.metadata
import json
from pathlib import Path
from types import SimpleNamespace

from specmake.qualityscanner import _Types

from .util import create_package, get_and_clear_log


def _summary(run: dict, result: dict) -> tuple:
    location = result["locations"][0]
    artifact_location = location["physicalLocation"]["artifactLocation"]
    artifact = run["artifacts"][artifact_location["index"]]
    assert artifact["location"]["uri"] == artifact_location["uri"]
    assert "suppressions" not in result
    if artifact["properties"]["kind"] == "item":
        properties = location["properties"]
        assert location["logicalLocations"] == [{
            "fullyQualifiedName":
            f"{artifact['properties']['uid']}:{properties['attribute']}",
            "kind": "member"
        }]
        return (artifact["properties"]["uid"], properties["attribute"],
                result["ruleId"], properties["line-in-value"],
                properties["column-in-value"], properties["text"])
    region = location["physicalLocation"]["region"]
    assert region["endColumn"] == region["startColumn"] + 3
    assert region["snippet"]["text"] == result["ruleId"]
    context = location["physicalLocation"]["contextRegion"]
    assert context["startLine"] == region["startLine"]
    assert context["startColumn"] == 1
    assert context["endColumn"] == len(context["snippet"]["text"]) + 1
    return (artifact["properties"]["uid"], artifact["properties"]["path"],
            result["ruleId"], region["startLine"], region["startColumn"],
            context["snippet"]["text"])


def test_qualityscanner(caplog, tmpdir):
    tmp_dir = Path(tmpdir)
    package = create_package(caplog, tmp_dir, Path("spec-packagebuild"),
                             ["quality-scanner"])
    director = package.director
    director.item_cache["/pkg/component"]["build-description"] = (
        "The step searches for TBD and TBC.")
    director.build_package()

    scanner = director["/pkg/deployment/quality-scanner"]
    sarif_file = Path(scanner.file)
    assert sarif_file.name == "tbd-tbc-in-documentation-sources.sarif"
    with open(sarif_file, "r", encoding="utf-8") as src:
        sarif = json.load(src)
    assert sarif["version"] == "2.1.0"
    assert len(sarif["runs"]) == 1
    run = sarif["runs"][0]
    assert run["columnKind"] == "unicodeCodePoints"
    driver = run["tool"]["driver"]
    assert driver["name"] == "QualityScanner"
    assert driver["version"] == importlib.metadata.version("specmake")
    assert "semanticVersion" not in driver
    assert [rule["id"] for rule in driver["rules"]] == ["TBD", "TBC"]

    properties = [artifact["properties"] for artifact in run["artifacts"]]
    documents = [entry for entry in properties if entry["kind"] == "document"]
    assert documents == [{
        "kind": "document",
        "path": "source/chapter#1.md",
        "uid": "/pkg/source/quality-scanner-document"
    }, {
        "kind": "document",
        "path": "source/chapter.md",
        "uid": "/pkg/source/quality-scanner-document"
    }, {
        "kind": "document",
        "path": "source/chapter.rst",
        "uid": "/pkg/source/quality-scanner-document"
    }]
    item_uids = [
        entry["uid"] for entry in properties if entry["kind"] == "item"
    ]
    assert "/glossary/tbd" in item_uids
    assert "/glossary/tbd-disabled" not in item_uids
    locations = dict((artifact["properties"]["uid"], artifact["location"])
                     for artifact in run["artifacts"])
    assert locations["/glossary/tbd"] == {
        "uri": "glossary/tbd.yml",
        "uriBaseId": "SPEC"
    }
    assert locations["/pkg/source/quality-scanner-document"]["uriBaseId"] == (
        "/pkg/source/quality-scanner-document")
    reserved = next(
        artifact["location"] for artifact in run["artifacts"]
        if artifact["properties"].get("path") == "source/chapter#1.md")
    assert reserved == {
        "uri": "source/chapter%231.md",
        "uriBaseId": "/pkg/source/quality-scanner-document"
    }
    assert sorted(run["originalUriBaseIds"]) == [
        "/pkg/source/quality-scanner-document", "SPEC"
    ]
    # The scanner ignores itself, the linked group and its members.  An item
    # which two links reach is ignored once.
    assert "/pkg/deployment/quality-scanner" not in item_uids
    assert "/pkg/quality-scanner/ignored-group" not in item_uids
    assert "/pkg/quality-scanner/ignored-member" not in item_uids
    assert len(item_uids) == len(set(item_uids))

    for result in run["results"]:
        assert result["level"] == "note"
        assert result["message"]["text"] == f"{result['ruleId']} found"
        assert driver["rules"][result["ruleIndex"]]["id"] == result["ruleId"]
    assert [_summary(run, result) for result in run["results"]] == [
        ("/glossary/tbd", "/term", "TBD", 1, 1, "TBD"),
        ("/pkg/source/quality-scanner-document", "source/chapter.rst", "TBD",
         4, 14, "The value is TBD and TBC, but not TBDX, XTBC or tbd."),
        ("/pkg/source/quality-scanner-document", "source/chapter.rst", "TBC",
         4, 22, "The value is TBD and TBC, but not TBDX, XTBC or tbd."),
        ("/pkg/source/quality-scanner-document", "source/chapter.rst", "TBD",
         5, 7, "It is TBD."),
        ("/pkg/source/quality-scanner-document", "source/chapter.rst", "TBC",
         6, 1,
         "TBC is here, but TBD_LIMIT and _TBD_ are no markers, unlike TBD"),
        ("/pkg/source/quality-scanner-document", "source/chapter.rst", "TBD",
         6, 61,
         "TBC is here, but TBD_LIMIT and _TBD_ are no markers, unlike TBD"),
    ]

    # The scanner runs in each build, since no input tracks all items
    director.build_package()
    log = get_and_clear_log(caplog)
    assert "/pkg/deployment/quality-scanner: build is necessary" in log


def test_qualityscanner_attribute_types(caplog, tmpdir):
    package = create_package(caplog, Path(tmpdir), Path("spec-packagebuild"),
                             ["quality-scanner"])
    director = package.director
    director.build_package()
    # The scanner skips a value of a digest type.  It scans a value of an
    # unknown attribute and a value whose type does not match.
    document = director.item_cache["/pkg/source/quality-scanner-document"]
    document["hash"] = "a-TBD-b"
    document["links"][0]["hash"] = "a-TBC-b"
    document["files"][0]["hash"] = "a-TBD-b"
    document["x-unknown"] = {"x": ["TBD", 1]}
    document["copyrights"] = "TBC"
    scanner = director["/pkg/deployment/quality-scanner"]
    scanner.run()
    with open(scanner.file, "r", encoding="utf-8") as src:
        run = json.load(src)["runs"][0]
    assert [
        _summary(run, result) for result in run["results"]
        if result["locations"][0]["physicalLocation"]["artifactLocation"]
        ["uriBaseId"] == "SPEC"
    ] == [("/glossary/tbd", "/term", "TBD", 1, 1, "TBD"),
          ("/pkg/source/quality-scanner-document", "/copyrights", "TBC", 1, 1,
           "TBC"),
          ("/pkg/source/quality-scanner-document", "/x-unknown/x[0]", "TBD", 1,
           1, "TBD")]


def test_qualityscanner_generic_attribute_types():

    def _spec(uid: str, name: str, info: dict) -> SimpleNamespace:
        return SimpleNamespace(uid=uid,
                               data={
                                   "spec-type": name,
                                   "spec-info": info,
                                   "links": []
                               })

    root = _spec(
        "/root", "root", {
            "dict": {
                "generic-attributes": {
                    "key-spec-type": "str",
                    "value-spec-type": "value"
                }
            }
        })
    value = _spec(
        "/value", "value", {
            "dict": {
                "attributes": {
                    "digest": {
                        "spec-type": "sha256"
                    },
                    "text": {
                        "spec-type": "str"
                    }
                }
            }
        })
    digest = _spec("/sha256", "sha256", {"str": {}})
    item_cache = SimpleNamespace(
        type_provider=SimpleNamespace(root_type_uid="/root"),
        items_by_type={"spec": [root, value, digest]})
    # The value of a generic attribute has the value type of the generic
    # attributes, so its digest is no text.
    assert list(
        _Types(item_cache).item_values({"k": {
            "digest": "TBD",
            "text": "TBC"
        }})) == [("/k/text", "TBC")]
    # A refinement selects the type of the item.  A discriminator which is no
    # hashable value selects no refinement.
    root = _spec("/root", "root", {"dict": {}})
    value.data["links"] = [{
        "role": "spec-refinement",
        "spec-key": "kind",
        "spec-value": "v",
        "uid": "root"
    }]
    item_cache.items_by_type["spec"] = [root, value, digest]
    types = _Types(item_cache)
    assert list(types.item_values({
        "kind": "v",
        "digest": "TBD"
    })) == [("/kind", "v")]
    assert list(types.item_values({
        "kind": ["v"],
        "digest": "TBD"
    })) == [("/digest", "TBD"), ("/kind[0]", "v")]
