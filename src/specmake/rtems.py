# SPDX-License-Identifier: BSD-2-Clause
""" Provides details of the RTEMS specification. """

# Copyright (C) 2021, 2026 embedded brains GmbH & Co. KG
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

import base64
import functools
import hashlib
import logging
import os
from typing import Any, Callable

from specitems import (EnabledSet, Item, ItemGetValueContext, ItemMapper, Link,
                       SpecVerifier, SubstitutionError)
from specitems.specformatter import SpecFormatter
from specware import (augment_with_test_case_links, augment_with_test_links,
                      get_inline_enumerators, get_register_block_hosts,
                      get_register_block_identifier, is_validation_by_test,
                      recursive_is_enabled)

from .pkgitems import (BuildItem, BuildItemFactory, BuildItemMapper,
                       GenericPackageComponent, PackageBuildDirector)
from .specitemcache import SpecItemCacheBase


def _add_unique_name(name_to_item: dict[str, Item], item: Item,
                     name: str) -> None:
    if name in name_to_item:
        raise ValueError(
            f"items {item.uid} and {name_to_item[name].uid} "
            f"specify the same interface group: {name.partition('/')[2]}")
    name_to_item[name] = item


def _name_default(name_to_item: dict[str, Item], item: Item) -> None:
    name_to_item[item.ident] = item


def _name_define(name_to_item: dict[str, Item], item: Item) -> None:
    if not item.enabled:
        return
    _name_default(name_to_item, item)
    name = f"define/{item['name']}"
    if name in name_to_item:
        if not name_to_item[name].type.startswith("interface/unspecified"):
            if not item.type.startswith("interface/unspecified"):
                raise ValueError(f"duplicate defines specified by {item.uid} "
                                 f"and {name_to_item[name].uid}")
            return
    name_to_item[name] = item


def _name_kind(kind: str, key: str, name_to_item: dict[str, Item],
               item: Item) -> None:
    if not item.enabled:
        return
    _name_default(name_to_item, item)
    _add_unique_name(name_to_item, item, f"{kind}/{item[key]}")


def _name_enum(name_to_item: dict[str, Item], item: Item) -> None:
    if not item.enabled:
        return
    _name_kind("enum", "name", name_to_item, item)
    for _, enumerator in get_inline_enumerators(item):
        _add_unique_name(name_to_item, item,
                         f"enumerator/{enumerator['name']}")


_name_enumerator = functools.partial(_name_kind, "enumerator", "name")
_name_function = functools.partial(_name_kind, "function", "name")
_name_group = functools.partial(_name_kind, "group", "identifier")
_name_object = functools.partial(_name_kind, "object", "name")
_name_perf_runtime_env = functools.partial(_name_kind, "perf-runtime-env",
                                           "name")


def _name_type(name_to_item: dict[str, Item], item: Item) -> None:
    if not item.enabled:
        return
    _name_default(name_to_item, item)
    name = item["name"]
    if item.type in ("interface/unspecified-struct",
                     "interface/unspecified-union"):
        definition_kind = "struct-only"
    else:
        definition_kind = item.get("definition-kind", "typedef-only")

    # A tag and a type definition name are in distinct C namespaces
    if definition_kind.startswith("typedef"):
        _add_unique_name(name_to_item, item, f"type/{name}")
    if definition_kind != "typedef-only":
        _add_unique_name(name_to_item, item, f"tag/{name}")


def _name_design_group(name_to_item: dict[str, Item], item: Item) -> None:
    if not item.enabled:
        return
    _name_default(name_to_item, item)
    identifier = item["identifier"]
    if identifier is None:
        return
    _add_unique_name(name_to_item, item, f"group/{identifier}")


def _name_register_block(name_to_item: dict[str, Item], item: Item) -> None:
    if not item.enabled:
        return
    _name_default(name_to_item, item)
    if item.get("identifier", None) is None and not any(
            link.data.get("identifier", None) is not None
            for link in get_register_block_hosts(item)):
        return
    _add_unique_name(name_to_item, item,
                     f"group/{get_register_block_identifier(item)}")


def _name_ident_group(name_to_item: dict[str, Item], item: Item) -> None:
    if not item.enabled:
        return
    _name_default(name_to_item, item)
    _add_unique_name(name_to_item, item, f"group/{item.ident}")


def _name_header(name_to_item: dict[str, Item], item: Item) -> None:
    if not item.enabled:
        return
    _name_default(name_to_item, item)
    name = item.get("prefix", "")
    if name:
        name = f"file/{name}/{item['path']}"
    else:
        name = f"file/{item['path']}"
    _add_unique_name(name_to_item, item, name)


def _name_appl_config_group(name_to_item: dict[str, Item], item: Item) -> None:
    if not item.enabled:
        return
    _name_default(name_to_item, item)
    _add_unique_name(name_to_item, item,
                     f"group/RTEMSApplConfig{item['name'].replace(' ', '')}")


def _name_test_program(name_to_item: dict[str, Item], item: Item) -> None:
    _name_default(name_to_item, item)
    _add_unique_name(name_to_item, item,
                     f"file/{os.path.basename(item['target'])}")


def _name_script(name_to_item: dict[str, Item], item: Item) -> None:
    if item.get("target", None):
        _name_test_program(name_to_item, item)


_NAME: dict[str, Callable[[dict[str, Item], Item], None]] = {
    "build/script": _name_script,
    "build/test-program": _name_test_program,
    "interface/appl-config-group": _name_appl_config_group,
    "interface/appl-config-option/feature": _name_define,
    "interface/appl-config-option/feature-enable": _name_define,
    "interface/appl-config-option/initializer": _name_define,
    "interface/appl-config-option/integer": _name_define,
    "interface/define": _name_define,
    "interface/enum": _name_enum,
    "interface/enumerator": _name_enumerator,
    "interface/function": _name_function,
    "interface/group": _name_group,
    "interface/header-file": _name_header,
    "interface/macro": _name_default,
    "interface/register-block": _name_register_block,
    "interface/struct": _name_type,
    "interface/typedef": _name_type,
    "interface/union": _name_type,
    "interface/unspecified-define": _name_define,
    "interface/unspecified-enum": _name_enum,
    "interface/unspecified-enumerator": _name_enumerator,
    "interface/unspecified-function": _name_function,
    "interface/unspecified-header-file": _name_header,
    "interface/unspecified-macro": _name_define,
    "interface/unspecified-object": _name_object,
    "interface/unspecified-struct": _name_type,
    "interface/unspecified-typedef": _name_type,
    "interface/unspecified-union": _name_type,
    "interface/variable": _name_object,
    "memory-benchmark": _name_ident_group,
    "requirement/functional/action": _name_ident_group,
    "requirement/non-functional/design-group": _name_design_group,
    "requirement/non-functional/performance-runtime-environment":
    _name_perf_runtime_env,
    "runtime-measurement-test": _name_ident_group,
    "test-case": _name_ident_group,
    "test-suite": _name_ident_group,
}


def _get_issue(ctx: ItemGetValueContext) -> str:
    mapper = ctx.mapper
    assert isinstance(mapper, BuildItemMapper)
    database = ctx.item.parent("issue-member")
    url = mapper.substitute(database["url"], ctx.item)
    identifier = mapper.substitute(database["format-identifier"], ctx.item)
    return mapper.format_link(f"{database['name']} {identifier}", url)


# The values of these type paths and of the spec key of every item need the
# context of a document.  The check substitutes an empty string for them.
_DOCUMENT_VALUES = (
    "glossary/term:/plural", "pkg:/cite", "pkg:/cite-group", "pkg:/cite-long",
    "pkg:/ref", "reference:/cite", "reference:/cite-long",
    "reference-location:/cite", "reference-location:/cite-long",
    "requirement/functional/action:/text-template",
    "requirement/non-functional/ecss:/clause",
    "requirement/non-functional/ecss:/clause-long",
    "requirement/non-functional/ecss:/clause-section",
    "requirement/non-functional/ecss:/standard-and-clause",
    "requirement/non-functional/ecss:/standard-and-clause-long",
    "requirement/non-functional/performance-runtime:/environment",
    "requirement/non-functional/performance-runtime:/limit-condition",
    "requirement/non-functional/performance-runtime:/limit-kind")


def _get_empty_value(_ctx: ItemGetValueContext) -> Any:
    return ""


class _MySTSubstitution(SpecFormatter):
    """ Substitutes each value which has the MyST format. """

    def __init__(self, mapper: ItemMapper) -> None:
        super().__init__("", {})
        self._mapper = mapper

    def format_value(self, item: Item, path: str, value: Any,
                     fmt: dict) -> None:
        if fmt["type"] == "myst":
            prefix, _, _ = path.rpartition("/")
            self._mapper.substitute(value, item, prefix=prefix)

    def save(self, item: Item) -> None:
        pass


def get_substitution_errors(root: Item) -> list[tuple[str, str]]:
    """
    Get the items with a text which fails the substitution.

    The check covers the enabled items of the item cache of the root except
    the package and specification type items.  It substitutes each value
    which has the MyST format according to the specification type of the
    item.  It returns the UID of each item with the first error.
    """
    mapper = ItemMapper(root)
    mapper.add_default_get_value("spec", _get_empty_value)
    for type_path_key in _DOCUMENT_VALUES:
        mapper.add_get_value(type_path_key, _get_empty_value)
    cache = root.cache
    errors: list[tuple[str, str]] = []
    # The verifier logs each type and each formatted value at the info level.
    previous_level = logging.root.manager.disable
    logging.disable(logging.INFO)
    try:
        verifier = SpecVerifier(cache, cache.type_provider.root_type_uid or "",
                                logging.DEBUG, _MySTSubstitution(mapper))
        for item in sorted(cache.values()):
            if not item.enabled or item.type.startswith(("pkg", "spec")):
                continue
            try:
                verifier.verify(item)
            except SubstitutionError as err:
                errors.append((item.uid, str(err)))
    finally:
        logging.disable(previous_level)
    return errors


class RTEMSItemCache(SpecItemCacheBase):
    """ Augments the items with RTEMS-specific attributes and links. """

    @classmethod
    def prepare_factory(cls, factory: BuildItemFactory,
                        type_name: str) -> None:
        BuildItem.prepare_factory(factory, type_name)
        factory.add_get_value("pkg/issue:/name", _get_issue)

    def __init__(self, director: PackageBuildDirector, item: Item):
        super().__init__(director, item)
        logging.info("%s: augment with test links", self.uid)
        augment_with_test_links(self.item_cache)
        logging.info("%s: augment with test case links", self.uid)
        augment_with_test_case_links(self.item_cache)
        logging.info("%s: gather name information", self.uid)
        self.name_to_item: dict[str, Item] = {}
        for item_2 in self.item_cache.values():
            _NAME.get(item_2.type, _name_default)(self.name_to_item, item_2)
        self.related_validations_by_test: set[Item] = set()

        # Calculate the overall item cache hash.  Ignore package configuration
        # items and specification type changes.
        state = hashlib.sha512()
        for item_2 in sorted(self.item_cache.values()):
            if not item_2.type.startswith(("pkg", "spec")):
                digest = item_2.get("workspace-digest", None)
                if digest is None:
                    digest = item_2.digest
                state.update(digest.encode("ascii"))
        self._hash = base64.urlsafe_b64encode(state.digest()).decode("ascii")

    def run(self) -> None:
        self.description.add("""Augment the component with an RTEMS-specific
view of the specification items.""")

    def _validate_using_test_results(self, item: Item,
                                     validated: bool) -> bool:
        if is_validation_by_test(item):
            self.related_validations_by_test.add(item)

            # A validation by test is a valid validation, if it has at least
            # one test result and the test did not unexpectedly fail (it passed
            # or is an expected failure) in all test results.
            results = False
            for test_results in item.view.get("test-results", {}).values():
                for data in test_results:
                    if data["status"] == "F":
                        return False
                    results = True
            if not results:
                return False
        elif item.type == "requirement/non-functional/design-target":
            if not item.view.get("no-unexpected-test-failures", False):
                return False
        return validated

    def validate_using_test_results(self) -> None:
        """ Validate the specification using test results. """
        self.validate_tree(self._validate_using_test_results)

    def has_changed(self, link: Link) -> bool:
        return link["hash"] is None or self._hash != link["hash"]

    def refresh_link(self, link: Link) -> None:
        link["hash"] = self._hash


class RTEMSPackageComponent(GenericPackageComponent):
    """ Provides a package with an RTEMS-specific item selection.  """

    def run(self) -> None:
        self.description.add("""Provide settings for the RTEMS-specific
component.""")

    def is_item_without_component_enabled(self, enabled_set: EnabledSet,
                                          item: Item) -> bool:
        return recursive_is_enabled(enabled_set, item)
