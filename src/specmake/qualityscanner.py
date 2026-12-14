# SPDX-License-Identifier: BSD-2-Clause
""" Scans items and documents for TBD and TBC. """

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
import os
import posixpath
import re
from collections.abc import Hashable
from typing import Any, Iterator
import urllib.parse

from specitems import Item

from .directorystate import DirectoryState

_SCHEMA = ("https://docs.oasis-open.org/sarif/sarif/v2.1.0/errata01/os/"
           "schemas/sarif-schema-2.1.0.json")

_RULES = ({
    "id": "TBD",
    "shortDescription": {
        "text": "To be defined"
    }
}, {
    "id": "TBC",
    "shortDescription": {
        "text": "To be confirmed"
    }
})

_RULE_INDEX = dict((rule["id"], index) for index, rule in enumerate(_RULES))

_WORD = re.compile(r"\b(TBD|TBC)\b")

_DOCUMENT_SUFFIXES = (".md", ".rst")

# A build step writes these attributes.  They are no specification text.
_GENERATED_ATTRIBUTES = frozenset(("build-description", ))

# The values of these attribute types are digests or identifiers.  They are
# no specification text.
_DENIED_TYPES = frozenset(
    ("absolute-uid", "inspection-optional-hash", "optional-sha256",
     "optional-sha256-hex", "optional-sha512", "optional-sha512-hex",
     "pkg-git-hash", "pkg-optional-git-hash", "pkg-optional-hash", "sha256",
     "sha256-hex", "sha512", "sha512-hex", "spdx-license-identifier", "uid"))

# The URI of an item artifact is relative to the specification directory
# which contains the item file.  The URI of a document artifact is relative to
# the directory of the document input, which the UID of the input names.
_SPEC_BASE = "SPEC"


def _attribute_values(value: Any, path: str) -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for key in sorted(value):
            yield from _attribute_values(value[key], f"{path}/{key}")
    elif isinstance(value, list):
        for index, element in enumerate(value):
            yield from _attribute_values(element, f"{path}[{index}]")


class _Types:
    """
    Yields the string values of an item with the attribute type of each value
    where the specification types of the item cache define it.
    """

    def __init__(self, item_cache: Any) -> None:
        self._root = item_cache.type_provider.root_type_uid
        self._specs: dict[str, dict] = {}
        uid_by_name: dict[str | None, str] = {}
        self._refinements: dict[str, tuple[str, dict[Any, str]]] = {}
        for spec in item_cache.items_by_type.get("spec", []):
            uid = spec.uid
            data = spec.data
            self._specs[uid] = data["spec-info"]
            uid_by_name[data["spec-type"]] = uid
            for link in data["links"]:
                if link["role"] == "spec-refinement":
                    parent = posixpath.normpath(
                        posixpath.join(posixpath.dirname(uid), link["uid"]))
                    self._refinements.setdefault(
                        parent,
                        (link["spec-key"], {}))[1][link["spec-value"]] = uid
        self._uid_by_name = uid_by_name
        self._denied = {
            uid_by_name[name]
            for name in _DENIED_TYPES if name in uid_by_name
        }

    def _attributes(self, uid: str,
                    value: dict) -> tuple[dict[str, str], str | None]:
        attributes: dict[str, str] = {}
        generic = None
        while True:
            info = self._specs[uid].get("dict", {})
            for key, attribute in info.get("attributes", {}).items():
                attributes[key] = attribute["spec-type"]
            generic = info.get("generic-attributes",
                               {}).get("value-spec-type", generic)
            key, refinements = self._refinements.get(uid, ("", {}))
            discriminator = value.get(key)
            refinement = refinements.get(discriminator) if isinstance(
                discriminator, Hashable) else None
            if refinement is None:
                return attributes, generic
            uid = refinement

    def values(self, value: Any, path: str,
               uid: str | None) -> Iterator[tuple[str, str]]:
        """
        Yield the path and the string value of each string value of the value
        of the type with the UID which is not of a denied type.  A value of
        an unknown type yields each string value.
        """
        if uid is None:
            yield from _attribute_values(value, path)
        elif uid in self._denied:
            return
        elif isinstance(value, dict):
            attributes, generic = self._attributes(uid, value)
            for key in sorted(value):
                yield from self.values(
                    value[key], f"{path}/{key}",
                    self._uid_by_name.get(attributes.get(key, generic)))
        elif isinstance(value, list):
            element = self._uid_by_name.get(self._specs[uid].get(
                "list", {}).get("spec-type"))
            for index, item in enumerate(value):
                yield from self.values(item, f"{path}[{index}]", element)
        else:
            yield from _attribute_values(value, path)

    def item_values(self, data: dict) -> Iterator[tuple[str, str]]:
        """ Yield the path and the value of each scanned string value. """
        yield from self.values(data, "", self._root)


class _Results:

    def __init__(self, types: _Types) -> None:
        self._types = types
        self.artifacts: list[dict[str, Any]] = []
        self.results: list[dict[str, Any]] = []
        self.base_ids: dict[str, Any] = {
            _SPEC_BASE: {
                "description": {
                    "text":
                    "The specification directory which contains "
                    "the item file."
                }
            }
        }

    def add_artifact(self, uri: str, base_id: str,
                     properties: dict[str, str]) -> int:
        """ Add the artifact and return its index. """
        index = len(self.artifacts)
        self.artifacts.append({
            "location": {
                "uri": urllib.parse.quote(uri, safe="/"),
                "uriBaseId": base_id
            },
            "properties": properties
        })
        return index

    def add_document_base(self, uid: str) -> None:
        """ Add the base of the document input. """
        self.base_ids[uid] = {
            "description": {
                "text": f"The directory of the document input {uid}."
            }
        }

    def add(self, word: str, location: dict[str, Any]) -> None:
        """ Add the result of an occurrence at the location. """
        result: dict[str, Any] = {
            "level": "note",
            "locations": [location],
            "message": {
                "text": f"{word} found"
            },
            "ruleId": word,
            "ruleIndex": _RULE_INDEX[word]
        }
        self.results.append(result)

    def scan_item(self, item: Item) -> None:
        """ Scan the string values of the item. """
        index = self.add_artifact(f"{item.uid.lstrip('/')}.yml", _SPEC_BASE, {
            "kind": "item",
            "uid": item.uid
        })
        artifact = self.artifacts[index]["location"]
        data = {
            key: value
            for key, value in item.data.items()
            if key not in _GENERATED_ATTRIBUTES
        }
        for attribute, value in self._types.item_values(data):
            for line_number, line in enumerate(value.split("\n"), start=1):
                for match in _WORD.finditer(line):
                    self.add(
                        match.group(1), {
                            "logicalLocations": [{
                                "fullyQualifiedName":
                                f"{item.uid}:{attribute}",
                                "kind": "member"
                            }],
                            "physicalLocation": {
                                "artifactLocation": {
                                    "index": index,
                                    **artifact
                                }
                            },
                            "properties": {
                                "attribute": attribute,
                                "column-in-value": match.start() + 1,
                                "line-in-value": line_number,
                                "text": line
                            }
                        })

    def scan_document_file(self, uid: str, path: str,
                           relative_path: str) -> None:
        """ Scan the lines of the document file. """
        index = self.add_artifact(relative_path, uid, {
            "kind": "document",
            "path": relative_path,
            "uid": uid
        })
        artifact = self.artifacts[index]["location"]
        with open(path, "r", encoding="utf-8", errors="replace") as src:
            for line_number, line in enumerate(src, start=1):
                text = line.rstrip("\n")
                for match in _WORD.finditer(text):
                    self.add(
                        match.group(1), {
                            "physicalLocation": {
                                "artifactLocation": {
                                    "index": index,
                                    **artifact
                                },
                                "contextRegion": {
                                    "endColumn": len(text) + 1,
                                    "snippet": {
                                        "text": text
                                    },
                                    "startColumn": 1,
                                    "startLine": line_number
                                },
                                "region": {
                                    "endColumn": match.end() + 1,
                                    "snippet": {
                                        "text": match.group(1)
                                    },
                                    "startColumn": match.start() + 1,
                                    "startLine": line_number
                                }
                            }
                        })


def _ignored(scanner: Item) -> set[str]:
    """
    Return the UIDs of the items which the scanner does not scan.

    The scanner does not scan itself, the items which it ignores, and the
    members of an ignored inspection group.
    """
    ignored = {scanner.uid}
    pending = list(scanner.parents("quality-scanner-ignore"))
    while pending:
        item = pending.pop()
        if item.uid not in ignored:
            ignored.add(item.uid)
            pending.extend(
                link.item
                for link in item.links_to_children("inspection-member"))
    return ignored


class QualityScanner(DirectoryState):
    """ Scans items and documents for TBD and TBC. """

    def is_build_necessary(self) -> bool:
        # The scanner reads every item, and no input tracks all of them.
        super().is_build_necessary()
        return True

    def run(self) -> None:
        results = _Results(_Types(self.item.cache))
        ignored = _ignored(self.item)
        for item in sorted(self.item.cache.values()):
            if item.uid not in ignored and item.enabled:
                results.scan_item(item)
        for _, document in self.input_links("document"):
            assert isinstance(document, DirectoryState)
            results.add_document_base(document.uid)
            for path in document.files():
                if path.endswith(_DOCUMENT_SUFFIXES):
                    results.scan_document_file(
                        document.uid, path,
                        os.path.relpath(path, document.directory))
        self.json_dump({
            "$schema":
            _SCHEMA,
            "version":
            "2.1.0",
            "runs": [{
                "artifacts": results.artifacts,
                "columnKind": "unicodeCodePoints",
                "originalUriBaseIds": results.base_ids,
                "results": results.results,
                "tool": {
                    "driver": {
                        "name": "QualityScanner",
                        "rules": list(_RULES),
                        "version": importlib.metadata.version("specmake")
                    }
                }
            }]
        })
        self.description.add(f"""Scan the items and the documents for TBD and
TBC and produce the SARIF file {self.description.path(self.file)}""")
