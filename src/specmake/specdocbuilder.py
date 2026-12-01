# SPDX-License-Identifier: BSD-2-Clause
""" Builds documents presenting specification items. """

# Copyright (C) 2022, 2026 embedded brains GmbH & Co. KG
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

# pylint: disable=too-many-lines

import functools
import itertools
import os
import re
from typing import Any, Callable, Iterable, NamedTuple

from specitems import (COL_SPAN, EnabledSet, GenericContent, Item,
                       ItemGetValueContext, ItemMapper, ROW_SPAN, is_enabled,
                       Link, link_is_enabled, make_label, TextContent)
from specware import (CodeMapper, TransitionMap, PreCondsOfPostCond,
                      align_declarations, document_directive, document_option,
                      forward_declaration, get_interface_container,
                      get_inline_enumerators, get_register_block_layout)

from .docbuilder import DocumentBuilder
from .pkgitems import PackageBuildDirector
from .linkhub import get_kind, spec_label, SpecMapper
from .perfimages import environment_order
from .rtems import RTEMSItemCache
from .speccompare import CompareSpecsRegistry
from .specitemcache import SpecItemCacheBase
from .testaggregator import get_test_result_status
from .util import duration


class _Context(NamedTuple):
    content: TextContent
    item: Item
    mapper: SpecMapper
    code_mapper: ItemMapper
    spec: SpecItemCacheBase
    file_path: str


def _add_pair_table(content: TextContent, pairs: list[tuple[str,
                                                            str]]) -> None:
    """ Add the name and text pairs as a table without a header row. """
    rows: list[Iterable[str | int]] = list(pairs)
    content.add_grid_table(rows, [30, 70], header_rows=0)


def _add_text(ctx: _Context, key: str, name: str) -> None:
    text = ctx.item.get(key, None)
    if text:
        with ctx.content.topic(name):
            ctx.content.wrap(ctx.mapper.substitute(text))


def _add_brief(ctx: _Context) -> None:
    """ Add the brief of the item.  The heading of the item names it. """
    brief = ctx.item.get("brief", None)
    if brief:
        ctx.content.wrap(ctx.mapper.substitute(brief))


def _add_sdd_link(ctx: _Context) -> None:
    path = ctx.item.view.get("document-paths", {}).get("sdd", None)
    if path:
        kind = get_kind(ctx.item)
        name = ctx.item.view["sdd-name"]
        with ctx.content.topic("Software design"):
            ctx.content.add(f"This {kind} is realised by the "
                            "software design element "
                            f"{ctx.mapper.format_link(name, path)}.")


def _add_up_links(ctx: _Context, up_items: list[Item], kind: str,
                  up_phrase: str) -> None:
    get_link = ctx.mapper.get_link
    if len(up_items) == 1:
        up_item = up_items[0]
        up_kind = get_kind(up_item)
        ctx.content.wrap(f"This {kind} {up_phrase} the "
                         f"{up_kind} {get_link(up_item)}.")
    elif len(up_items) > 1:
        ctx.content.add_list([get_link(up_item) for up_item in up_items],
                             f"This {kind} {up_phrase} the following items:")


def _add_down_links(ctx: _Context, down_items: list[Item], kind: str,
                    down_phrase: str, down_prefix: str) -> None:
    # pylint: disable=too-many-arguments
    # pylint: disable=too-many-positional-arguments
    get_link = ctx.mapper.get_link
    if len(down_items) == 1:
        down_item = down_items[0]
        down_kind = get_kind(down_item)
        ctx.content.wrap(f"{down_prefix} {kind} {down_phrase} the "
                         f"{down_kind} {get_link(down_item)}.")
    elif len(down_items) > 1:
        ctx.content.add_list(
            [get_link(down_item) for down_item in down_items],
            f"{down_prefix} {kind} {down_phrase} the following items:")


def _add_links(ctx: _Context,
               up_parent_role: str | tuple[str, ...],
               name: str,
               up_phrase: str,
               down_phrase: str,
               down_prefix: str = "This",
               is_link_enabled: Callable[[Link], bool] = link_is_enabled,
               down_name: str | None = None,
               down_parent_role: str | tuple[str, ...] | None = None) -> None:
    # pylint: disable=too-many-arguments
    # pylint: disable=too-many-positional-arguments
    # pylint: disable=too-many-locals
    up_items = [
        link.item for link in itertools.chain(
            ctx.item.links_to_parents(up_parent_role),
            ctx.item.links_to_children(down_parent_role or ()))
        if is_link_enabled(link)
    ]
    down_items = [
        link.item for link in itertools.chain(
            ctx.item.links_to_children(up_parent_role),
            ctx.item.links_to_parents(down_parent_role or ()))
        if is_link_enabled(link)
    ]
    if down_parent_role is not None:
        # A link of the down parent role relates the same items as a link of
        # the up parent role in the other direction.  The order of the items
        # does not depend on the item which holds the link.
        up_items.sort(key=lambda item: item.uid)
        down_items.sort(key=lambda item: item.uid)
    kind = get_kind(ctx.item)
    if down_name is None:
        if up_items or down_items:
            plural = "s" if len(up_items) + len(down_items) > 1 else ""
            with ctx.content.topic(f"{name}{plural}"):
                _add_up_links(ctx, up_items, kind, up_phrase)
                _add_down_links(ctx, down_items, kind, down_phrase,
                                down_prefix)
        return
    if up_items:
        with ctx.content.topic(name):
            _add_up_links(ctx, up_items, kind, up_phrase)
    if down_items:
        with ctx.content.topic(down_name):
            _add_down_links(ctx, down_items, kind, down_phrase, down_prefix)


def _add_default_links(ctx: _Context) -> None:
    _add_sdd_link(ctx)
    _add_links(ctx, "interface-enumerator", "Enumerator", "provides",
               "is provided by")
    _add_links(ctx,
               "requirement-refinement",
               "Refines",
               "refines",
               "is refined by",
               down_name="Refined by")
    _add_links(ctx, ("interface-ingroup", "interface-ingroup-hidden"),
               "Group membership",
               "is a member of",
               "contains",
               down_parent_role="interface-group-member")
    _add_links(ctx,
               "interface-placement",
               "Interface placement",
               "is placed into",
               "contains",
               down_name="Interface members",
               down_parent_role=("interface-host", "register-block-host"))
    _add_links(ctx,
               "register-block-base",
               "Register block base",
               "is derived from",
               "is the base of",
               down_name="Register block derivatives")
    _add_links(ctx,
               "interface-function",
               "Interface function",
               "specifies the function of",
               "is specified by",
               down_prefix="The function of this")
    _add_links(ctx, "function-implementation", "Function implementation",
               "uses functions implemented by",
               "implements a function used by")
    _add_links(ctx,
               "interface-include",
               "Interface include",
               "includes",
               "is included by",
               is_link_enabled=functools.partial(_is_include_enabled,
                                                 ctx.spec.enabled_set))
    _add_links(ctx,
               "errata-resolution",
               "Erratum",
               "resolves",
               "is resolved by",
               down_name="Resolutions")


def _add_validated_items(ctx: _Context) -> None:
    _add_links(ctx, "validation", "Validated item", "validates", "oops")


def _add_code_block(content: TextContent, code: GenericContent) -> None:
    with content.topic("Interface"):
        with content.directive("code-block", "c"):
            content.add(code)


def _add_type_definition(content: TextContent, name: str, definition_kind: str,
                         type_name: str, code: list[str]) -> None:
    if definition_kind == f"{type_name}-only":
        code.insert(0, f"{type_name} {name} {{")
        code.append("};")
    elif definition_kind == "typedef-only":
        code.insert(0, f"typedef {type_name} {{")
        code.append(f"}} {name};")
    else:
        code.insert(0, f"typedef {type_name} {name} {{")
        code.append(f"}} {name};")
    _add_code_block(content, code)


def _definition(definition: dict, mapper: ItemMapper,
                enabled_set: EnabledSet) -> Any:
    enabled_set = frozenset(f"defined({enable})" for enable in enabled_set)
    for variant in definition["variants"]:
        if is_enabled(enabled_set,
                      mapper.substitute_data(variant["enabled-by"])):
            return variant["definition"]
    return definition["default"]


def _item_definition(item: Item, mapper: ItemMapper,
                     enabled_set: EnabledSet) -> str:
    return mapper.substitute(
        _definition(item["definition"], mapper, enabled_set)).strip()


def _document_unspecified(ctx: _Context,
                          prefix: str = "",
                          postfix: str = "") -> None:
    kind = get_kind(ctx.item)
    name = f"{prefix}{ctx.item['name']}{postfix}"
    container = get_interface_container(ctx.item)
    container_kind = get_kind(container)
    with ctx.content.topic("Requirement"):
        ctx.content.wrap(
            f"The {ctx.mapper.get_link(container)} {container_kind} "
            f"shall provide the {kind} {ctx.content.code(name)}.")


def _document_unspecified_type(ctx: _Context) -> None:
    type_kind = ctx.item['interface-type'][12:]
    _document_unspecified(ctx, prefix=f"{type_kind} ")
    _add_code_block(ctx.content, f"{type_kind} {ctx.item['name']} {{ ... }};")
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_unspecified_define(ctx: _Context) -> None:
    _document_unspecified(ctx)
    _add_code_block(ctx.content, f"#define {ctx.item['name']} ...")
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_unspecified_enumerator(ctx: _Context) -> None:
    _document_unspecified(ctx)
    _add_code_block(
        ctx.content,
        ["enum ... {", "  ....", f"  {ctx.item['name']} ...", "  ....", "};"])
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_unspecified_function(ctx: _Context) -> None:
    _document_unspecified(ctx, postfix="()")
    _add_code_block(ctx.content, f"... {ctx.item['name']}( ... );")
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_unspecified_group(ctx: _Context) -> None:
    _document_unspecified(ctx)
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_unspecified_object(ctx: _Context) -> None:
    _document_unspecified(ctx)
    _add_code_block(ctx.content, f"extern ... {ctx.item['name']} ...;")
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_unspecified_typedef(ctx: _Context) -> None:
    _document_unspecified(ctx)
    _add_code_block(ctx.content, f"typedef ... {ctx.item['name']} ...;")
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_constraint(ctx: _Context) -> None:
    _add_text(ctx, "text", "Constraint")
    _add_text(ctx, "rationale", "Rationale")
    _add_default_links(ctx)
    _add_links(ctx, "constraint", "Constraint item", "constrained by",
               "is applicable to")


def _add_errata_documents(ctx: _Context) -> None:
    documents: list[str] = []
    for link in ctx.item.links_to_parents("reference"):
        document = link.item
        url = document.get("work-url", None)
        if url:
            text = ctx.mapper.format_link(document["title"], url)
        else:
            text = document["title"]
        location = link.data.get("location", None)
        if location:
            text = f"{text}, {location}"
        documents.append(text)
    with ctx.content.topic("Source"):
        ctx.content.add_list(documents, "The vendor states this erratum in:")


def _document_errata(ctx: _Context) -> None:
    with ctx.content.topic("Erratum"):
        ctx.content.wrap(f"{ctx.item['identifier']}: "
                         f"{ctx.item['title']}")
    _add_errata_documents(ctx)
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_requirement(ctx: _Context) -> None:
    _add_text(ctx, "text", "Requirement")
    _add_text(ctx, "rationale", "Rationale")
    _add_default_links(ctx)
    _add_validations(ctx)


def _add_perf_measurement(ctx: _Context,
                          test_results: list[dict[str, Any]]) -> None:
    for measurement_data in test_results:
        test_case = measurement_data["test-case"]
        test_suite = test_case["test-suite"]
        config_data = test_suite["config"]
        test_case_link = ctx.mapper.format_link(
            ctx.item.cache[test_case["uid"]].spec_2, test_case["link"])
        test_suite_link = ctx.mapper.format_link(
            ctx.item.cache[test_suite["uid"]].spec_2, test_suite["link"])
        measurements_link = ctx.mapper.format_link(
            "runtime performance measurements", measurement_data["link"])
        # Only a performance images item sets the base of the image.
        base = measurement_data.get("boxplot")
        if base is None:
            ctx.content.wrap(f"""For the configuration
{ctx.content.code(config_data['name'])}, the test case {test_case_link} of the
test suite {test_suite_link} reported {measurements_link}.""")
            continue
        ctx.content.wrap(f"""For the configuration
{ctx.content.code(config_data['name'])}, the test case {test_case_link} of the
test suite {test_suite_link} reported the following {measurements_link}:""")
        ctx.content.add_image(
            os.path.relpath(f"{base}.*", os.path.dirname(ctx.file_path)),
            "50%")


def _document_perf_runtime(ctx: _Context) -> None:
    _add_text(ctx, "text", "Requirement")
    for link in ctx.item.links_to_children("performance-runtime-limits"):
        for target in link.item.children(
                "performance-runtime-limits-provider"):
            caption = (f"For the {ctx.mapper.get_link(target)} target, the "
                       "following runtime performance limits shall apply.")
            rows: list[tuple[str | int, ...]] = [
                (caption, COL_SPAN, COL_SPAN),
                ("${ENVIRONMENT}", "${LIMIT_KIND}", "${LIMIT_CONDITION}")
            ]
            for env, limits in sorted(link["limits"].items(),
                                      key=environment_order):
                env_name, _, _ = env.partition("/")
                assert isinstance(ctx.spec, RTEMSItemCache)
                env_item = ctx.spec.name_to_item[
                    f"perf-runtime-env/{env_name}"]
                lower_bound = limits["min-lower-bound"]
                rows.append(
                    (f":ref:`{env} <{make_label(env_item.spec)}>`", "Minimum",
                     f"{duration(lower_bound)} :math:`\\leq` Minimum"))
                lower_bound = limits["median-lower-bound"]
                upper_bound = limits["median-upper-bound"]
                rows.append((ROW_SPAN, "Median",
                             f"{duration(lower_bound)} :math:`\\leq` Median "
                             f":math:`\\leq` {duration(upper_bound)}"))
                upper_bound = limits["max-upper-bound"]
                rows.append((ROW_SPAN, "Maximum",
                             f"Maximum :math:`\\leq` {duration(upper_bound)}"))
            ctx.content.add_grid_table(rows, [25, 25, 50], header_rows=2)
            try:
                test_results = ctx.item.view["test-results"][target.uid]
            except KeyError:
                with ctx.content.directive("warning"):
                    ctx.content.wrap("""There are no runtime measurements
available for this requirement.""")
            else:
                _add_perf_measurement(ctx, test_results)
    _add_text(ctx, "rationale", "Rationale")
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_perf_runtime_env(ctx: _Context) -> None:
    _document_requirement(ctx)
    with ctx.content.topic("Name"):
        ctx.content.wrap(f"""The RTEMS Test Framework name of this runtime
measurement environment is {ctx.content.code(ctx.item['name'])}.""")


_UPPER = re.compile(r"[A-Z]+")


def _upper_spacify(match: re.Match[str]) -> str:
    return f"\u200b{match.group(0)}"


def _spacify(name: str) -> str:
    return _UPPER.sub(_upper_spacify, name).lstrip("\u200b")


def _name_ref(ctx: _Context, name: str, which: str) -> str:
    label = make_label(f"{ctx.item.spec} {which} {name}")
    return f":ref:`{_spacify(name)} <{label}>`"


def _add_pre_condition_variants(ctx: _Context, transition_map: TransitionMap,
                                pre_conds: Any) -> None:
    for row in pre_conds:
        entries = []
        for co_idx, co_states in enumerate(row):
            co_name = transition_map.pre_co_idx_to_co_name(co_idx)
            co_name = _name_ref(ctx, co_name, "Pre")
            states = [
                transition_map.pre_co_idx_st_idx_to_st_name(co_idx, st_idx)
                for st_idx in set(co_states)
            ]
            if len(states) == 1:
                entries.append(f"{co_name} = {states[0]}")
            else:
                entries.append(f"{co_name} = {{{', '.join(states)}}}")
        ctx.content.add("")
        ctx.content.add("    * " + ", ".join(entries))


def _states(transition_map: TransitionMap, co_idx: int,
            states: list[int]) -> str:
    return ", ".join(
        _spacify(transition_map.pre_co_idx_st_idx_to_st_name(co_idx, st_idx))
        for st_idx in set(states))


def _add_transition_map(
    ctx: _Context
) -> tuple[TransitionMap, list[tuple[str, PreCondsOfPostCond]]]:
    infeasible_pre_conds: list[tuple[str, PreCondsOfPostCond]] = []
    transition_map = TransitionMap(ctx.item, "N/A")
    rows: list[Iterable[str | int]] = [
        ("Pre-Conditions", ) + (COL_SPAN, ) *
        (transition_map.pre_co_count - 1) + ("Post-Conditions", ) +
        (COL_SPAN, ) * (transition_map.post_co_count - 1)
    ]
    rows.append(
        tuple(
            itertools.chain((_name_ref(ctx, condition["name"], "Pre")
                             for condition in ctx.item["pre-conditions"]),
                            (_name_ref(ctx, condition["name"], "Post")
                             for condition in ctx.item["post-conditions"]))))
    for post_co, pre_co_collection in transition_map.get_post_conditions(
            ctx.spec.enabled_set):
        if post_co[0]:
            infeasible_pre_conds.append(
                (transition_map.skip_idx_to_name(post_co[0]),
                 pre_co_collection))
            post_co_row = ((_name_ref(
                ctx, transition_map.skip_idx_to_name(post_co[0]), "Skip"), ) +
                           (COL_SPAN, ) * (transition_map.post_co_count - 1))
            post_co_col_span: tuple[str | int,
                                    ...] = ((ROW_SPAN, ) +
                                            (ROW_SPAN | COL_SPAN, ) *
                                            (transition_map.post_co_count - 1))
        else:
            post_co_row = tuple(
                _spacify(
                    transition_map.post_co_idx_st_idx_to_st_name(
                        co_idx, st_idx))
                for co_idx, st_idx in enumerate(post_co[1:]))
            post_co_col_span = (ROW_SPAN, ) * transition_map.post_co_count
        for pre_co in pre_co_collection:
            pre_co_row = tuple(
                _states(transition_map, co_idx, co_states)
                for co_idx, co_states in enumerate(pre_co))
            rows.append(pre_co_row + post_co_row)
            post_co_row = post_co_col_span
    co_count = transition_map.pre_co_count + transition_map.post_co_count
    with ctx.content.latex_environment("landscape", use=co_count > 10):
        font_size = -((co_count + 4) // 5)
        with ctx.content.latex_font_size(font_size):
            # Sphinx normalises the widths, so equal values give equal
            # columns.
            widths = [1] * co_count
            ctx.content.add_grid_table(rows, widths=widths, header_rows=2)
    return transition_map, infeasible_pre_conds


def _add_conditions(ctx: _Context, which: str) -> None:
    caption = which[0].upper() + which[1:]
    with ctx.content.topic(f"{caption}-conditions"):
        for condition in ctx.item[f"{which}-conditions"]:
            name = condition['name']
            ctx.content.add_label(
                make_label(f"{ctx.item.spec} {caption} {name}"))
            rows: list[Iterable[str | int]] = [
                (f"{name} ({which}-condition)", COL_SPAN),
            ]
            for state in condition["states"]:
                rows.append((state["name"],
                             ctx.mapper.substitute(state["text"]).strip()))
            ctx.content.add_grid_table(rows, [20, 80], header_rows=1)


def _add_infeasible(
        ctx: _Context, transition_map: TransitionMap,
        infeasible_pre_conds: list[tuple[str, PreCondsOfPostCond]]) -> None:
    for reason, pre_conds in infeasible_pre_conds:
        ctx.content.add_label(make_label(f"{ctx.item.spec} Skip {reason}"))
        ctx.content.add(f"{ctx.content.emphasize(reason)}:")
        ctx.content.paste(
            ctx.mapper.substitute(ctx.item["skip-reasons"][reason]))
        ctx.content.paste("""Therefore, the following pre-condition state
variants are infeasible:""")
        _add_pre_condition_variants(ctx, transition_map, pre_conds)


def _document_action_requirement(ctx: _Context) -> None:
    with ctx.content.topic("Requirement"):
        ctx.content.wrap(
            """The function shall be specified by the following state
transition map which defines for each feasible pre-condition state variant the
resulting post-condition state variant produced by the trigger action.""")
    _add_text(ctx, "rationale", "Rationale")
    _add_default_links(ctx)
    _add_validations(ctx)
    _add_conditions(ctx, "pre")
    with ctx.content.topic("Trigger action"):
        ctx.content.wrap(ctx.mapper.substitute(ctx.item["text"]))
    _add_conditions(ctx, "post")
    with ctx.content.topic("Transition map"):
        ctx.content.wrap(
            """For each of the resulting post-condition state variants
below, the set of producing pre-condition variants is listed.""")
    transition_map, infeasible_pre_conds = _add_transition_map(ctx)
    if infeasible_pre_conds:
        with ctx.content.topic("Infeasible pre-condition variants"):
            _add_infeasible(ctx, transition_map, infeasible_pre_conds)


def _document_acfg_group(ctx: _Context) -> None:
    _add_brief(ctx)
    _add_text(ctx, "text", "Requirement")
    _add_text(ctx, "rationale", "Rationale")
    _add_text(ctx, "description", "Description")
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_acfg_option(ctx: _Context) -> None:
    container = get_interface_container(ctx.item)
    container_kind = get_kind(container)
    with ctx.content.topic("Requirement"):
        ctx.content.wrap(
            f"The {ctx.mapper.get_link(container)} {container_kind} shall "
            "provide the application configuration option "
            f"{ctx.content.code(ctx.item['name'])}.")
    document_option(ctx.content, ctx.mapper, ctx.item, ctx.spec.enabled_set)
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_directive(ctx: _Context) -> None:
    _add_brief(ctx)
    _document_unspecified(ctx, postfix="()")
    document_directive(ctx.content, ctx.mapper, ctx.item, ctx.spec.enabled_set)
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_register_block(ctx: _Context) -> None:
    _add_brief(ctx)
    _document_unspecified(ctx)
    rows: list[tuple[str | int, ...]] = [("Register block", COL_SPAN),
                                         ("Offset", "Register")]
    layout = get_register_block_layout(ctx.item)
    for member in (part.data for part in layout.definition):
        definition = _definition(member, ctx.mapper, ctx.spec.enabled_set)
        count = definition["count"]
        array = f"[ {count} ]" if count > 1 else ""
        rows.append((f"{member['offset']:#x}", f"{definition['name']}{array}"))
    ctx.content.add_grid_table(rows, [20, 80], header_rows=2)
    for reg in (part.data for part in layout.registers):
        rows = [(f"{reg['name']} (register)", COL_SPAN),
                (f"Bits [0:{reg['width'] - 1}]", f"{reg['brief'].strip()}")]
        for bits in reg["bits"]:
            definition = _definition(bits, ctx.mapper, ctx.spec.enabled_set)
            for field in definition:
                start = field["start"]
                width = field["width"]
                if width == 1:
                    pos = str(start)
                else:
                    pos = f"[{start}:{start + width - 1}]"
                rows.append((pos, field["name"]))
        ctx.content.add_grid_table(rows, [20, 80], header_rows=2)
    _add_text(ctx, "description", "Description")
    _add_text(ctx, "notes", "Notes")
    _add_default_links(ctx)
    _add_validations(ctx)


def _compound_member(ctx: _Context, member: dict,
                     prefix: str) -> tuple[str, Any]:
    enabled_set = frozenset(f"defined({enable})"
                            for enable in ctx.spec.enabled_set)
    for index, variant in enumerate(member["variants"]):
        if is_enabled(enabled_set,
                      ctx.mapper.substitute_data(variant["enabled-by"])):
            return f"{prefix}/variants[{index}]/definition", variant[
                "definition"]
    return f"{prefix}/default", member["default"]


def _align_compound_entries(entries: list[str | list[str]]) -> list[str]:
    decls = iter(
        align_declarations(
            [entry for entry in entries if isinstance(entry, str)]))
    lines: list[str] = []
    for entry in entries:
        if isinstance(entry, str):
            lines.append(f"{next(decls)};")
        else:
            lines.extend(entry)
    return lines


def _compound_members(ctx: _Context, compound_members: list[dict], prefix: str,
                      scope: str, members: list[tuple[str, str]]) -> list[str]:
    entries: list[str | list[str]] = []
    for index, member in enumerate(compound_members):
        prefix_2, definition = _compound_member(
            ctx, member, os.path.join(prefix, f"definition[{index}]"))
        if definition is None:
            continue
        name = definition["name"]
        if name:
            text = definition["brief"].strip()
            if definition["description"]:
                text += "\n" + definition["description"].strip()
            members.append(
                (f"{scope}{name}", ctx.mapper.substitute(text,
                                                         prefix=prefix_2)))
        if definition["kind"] == "member":
            entries.append(
                ctx.code_mapper.substitute(definition["definition"],
                                           prefix=prefix_2))
        else:
            # The members of an anonymous compound belong to the scope of
            # the enclosing compound.
            entries.append([f"{definition['kind']} {{"] + [
                f"  {line}" for line in _compound_members(
                    ctx, definition["definition"], prefix_2,
                    f"{scope}{name}." if name else scope, members)
            ] + [f"}} {name};" if name else "};"])
    return _align_compound_entries(entries)


def _document_compound(ctx: _Context) -> None:
    _add_brief(ctx)
    _document_unspecified(ctx)
    members: list[tuple[str, str]] = []
    decls = [
        f"  {line}" for line in _compound_members(ctx, ctx.item["definition"],
                                                  "", "", members)
    ]
    _add_type_definition(ctx.content, ctx.item["name"],
                         ctx.item["definition-kind"],
                         ctx.item["interface-type"], decls)
    if members:
        with ctx.content.topic("Members"):
            _add_pair_table(ctx.content, members)
    _add_text(ctx, "description", "Description")
    _add_text(ctx, "notes", "Notes")
    _add_default_links(ctx)
    _add_validations(ctx)


_SPACE = re.compile(r"\s+")


def _enumerator(item: Item, mapper: ItemMapper,
                enabled_set: EnabledSet) -> str:
    definition = _item_definition(item, mapper, enabled_set)
    name = item["name"]
    if definition:
        definition = _SPACE.sub(" ", definition)
        return f"{name} = {definition}"
    return name


def _inline_enumerator(item: Item, index: int, enumerator: dict[str, Any],
                       mapper: ItemMapper) -> str:
    name = enumerator["name"]
    value = enumerator.get("value", None)
    if value is None:
        return name
    value = mapper.substitute(str(value), item,
                              f"enumerators[{index}]/value").strip()
    return f"{name} = {_SPACE.sub(' ', value)}"


def _document_enumeration(ctx: _Context) -> None:
    _add_brief(ctx)
    _document_unspecified(ctx)
    enumerators = [
        f"  {_enumerator(name, ctx.code_mapper, ctx.spec.enabled_set)},"
        for name in ctx.item.parents("interface-enumerator")
    ]
    for index, enumerator in get_inline_enumerators(ctx.item):
        line = _inline_enumerator(ctx.item, index, enumerator, ctx.code_mapper)
        enumerators.append(f"  {line},")
    _add_type_definition(ctx.content, ctx.item["name"],
                         ctx.item["definition-kind"], "enum", enumerators)
    _add_text(ctx, "description", "Description")
    _add_text(ctx, "notes", "Notes")
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_enumerator(ctx: _Context) -> None:
    name = ctx.item["name"]
    enum = ctx.item.child('interface-enumerator')
    _add_brief(ctx)
    with ctx.content.topic("Requirement"):
        ctx.content.wrap(
            f"The {ctx.mapper.get_link(enum)} enumeration "
            f"shall provide the enumerator {ctx.content.code(name)}.")
    enumerator = [
        "  ...",
        f"  {_enumerator(ctx.item, ctx.code_mapper, ctx.spec.enabled_set)}",
        "  ...",
    ]
    _add_type_definition(ctx.content, enum["name"], enum["definition-kind"],
                         "enum", enumerator)
    _add_text(ctx, "description", "Description")
    _add_text(ctx, "notes", "Notes")
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_define(ctx: _Context) -> None:
    _add_brief(ctx)
    _document_unspecified(ctx)
    _add_code_block(
        ctx.content, f"#define {ctx.item['name']} "
        f"{_item_definition(ctx.item, ctx.code_mapper, ctx.spec.enabled_set)}")
    _add_text(ctx, "description", "Description")
    _add_text(ctx, "notes", "Notes")
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_domain(ctx: _Context) -> None:
    with ctx.content.topic("Requirement"):
        ctx.content.wrap("There shall be the interface domain "
                         f"{ctx.content.code(ctx.item['name'])}.")
    _add_text(ctx, "description", "Description")
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_group(ctx: _Context) -> None:
    what = f"the interface group {ctx.content.code(ctx.item['name'])}"
    try:
        parent = ctx.item.parent("interface-ingroup")
        parent_kind = get_kind(parent)
        body = (f"The {ctx.mapper.get_link(parent)} "
                f"{parent_kind} shall contain {what}.")
    except IndexError:
        body = f"There shall be {what}."
    _add_brief(ctx)
    with ctx.content.topic("Requirement"):
        ctx.content.wrap(body)
    _add_text(ctx, "description", "Description")
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_header_file(ctx: _Context) -> None:
    path = ctx.item["path"]
    formatted_path = ctx.content.code(f"<{path}>")
    container = get_interface_container(ctx.item)
    container_kind = get_kind(container)
    _add_brief(ctx)
    with ctx.content.topic("Requirement"):
        ctx.content.wrap(
            f"The {ctx.mapper.get_link(container)} {container_kind} "
            f"shall provide the header file {formatted_path}.")
    _add_code_block(ctx.content, f"#include <{path}>")
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_forward_declaration(ctx: _Context) -> None:
    container = get_interface_container(ctx.item)
    container_kind = get_kind(container)
    with ctx.content.topic("Requirement"):
        ctx.content.wrap(
            f"The {ctx.mapper.get_link(container)} {container_kind} shall "
            "provide a forward declaration of "
            f"{ctx.mapper.get_link(ctx.item.parent('interface-target'))}.")
    _add_code_block(ctx.content, f"{forward_declaration(ctx.item)};")
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_object(ctx: _Context) -> None:
    _add_brief(ctx)
    _document_unspecified(ctx)
    definition = _SPACE.sub(
        " ", _item_definition(ctx.item, ctx.code_mapper, ctx.spec.enabled_set))
    _add_code_block(ctx.content, f"extern {definition};")
    _add_text(ctx, "description", "Description")
    _add_text(ctx, "notes", "Notes")


def _document_typedef(ctx: _Context) -> None:
    _add_brief(ctx)
    _document_unspecified(ctx)
    definition = _SPACE.sub(
        " ", _item_definition(ctx.item, ctx.code_mapper, ctx.spec.enabled_set))
    _add_code_block(ctx.content, f"typedef {definition};")
    _add_text(ctx, "description", "Description")
    _add_text(ctx, "notes", "Notes")
    _add_default_links(ctx)
    _add_validations(ctx)


def _document_validation_by_analysis(ctx: _Context) -> None:
    _add_text(ctx, "text", "Analysis")
    _add_validated_items(ctx)


def _document_validation_by_inspection(ctx: _Context) -> None:
    _add_text(ctx, "text", "Inspection")
    _add_validated_items(ctx)


def _document_validation_by_review_of_design(ctx: _Context) -> None:
    _add_text(ctx, "text", "Review of design")
    _add_validated_items(ctx)


_ITEM_DOCUMENTER = {
    "constraint": _document_constraint,
    "errata": _document_errata,
    "glossary/group": _document_requirement,
    "glossary/term": _document_requirement,
    "interface/appl-config-group": _document_acfg_group,
    "interface/appl-config-option/feature": _document_acfg_option,
    "interface/appl-config-option/feature-enable": _document_acfg_option,
    "interface/appl-config-option/initializer": _document_acfg_option,
    "interface/appl-config-option/integer": _document_acfg_option,
    "interface/define": _document_define,
    "interface/domain": _document_domain,
    "interface/enum": _document_enumeration,
    "interface/enumerator": _document_enumerator,
    "interface/forward-declaration": _document_forward_declaration,
    "interface/function": _document_directive,
    "interface/group": _document_group,
    "interface/header-file": _document_header_file,
    "interface/macro": _document_directive,
    "interface/register-block": _document_register_block,
    "interface/struct": _document_compound,
    "interface/typedef": _document_typedef,
    "interface/union": _document_compound,
    "interface/unspecified-define": _document_unspecified_define,
    "interface/unspecified-enum": _document_unspecified_type,
    "interface/unspecified-enumerator": _document_unspecified_enumerator,
    "interface/unspecified-function": _document_unspecified_function,
    "interface/unspecified-group": _document_unspecified_group,
    "interface/unspecified-header-file": _document_header_file,
    "interface/unspecified-macro": _document_unspecified_function,
    "interface/unspecified-object": _document_unspecified_object,
    "interface/unspecified-struct": _document_unspecified_type,
    "interface/unspecified-typedef": _document_unspecified_typedef,
    "interface/unspecified-union": _document_unspecified_type,
    "interface/variable": _document_object,
    "memory-benchmark": _document_requirement,
    "requirement/functional/action": _document_action_requirement,
    "requirement/functional/capability": _document_requirement,
    "requirement/functional/interface-define-not-defined":
    _document_requirement,
    "requirement/functional/function": _document_requirement,
    "requirement/non-functional/design": _document_requirement,
    "requirement/non-functional/design-group": _document_requirement,
    "requirement/non-functional/design-property": _document_requirement,
    "requirement/non-functional/errata-group": _document_requirement,
    "requirement/non-functional/design-target": _document_requirement,
    "requirement/non-functional/interface": _document_requirement,
    "requirement/non-functional/interface-requirement": _document_requirement,
    "requirement/non-functional/performance": _document_requirement,
    "requirement/non-functional/performance-runtime": _document_perf_runtime,
    "requirement/non-functional/performance-runtime-environment":
    _document_perf_runtime_env,
    "requirement/non-functional/quality": _document_requirement,
    "runtime-measurement-test": _document_requirement,
    "test-case": _document_requirement,
    "test-suite": _document_requirement,
    "validation/by-analysis": _document_validation_by_analysis,
    "validation/by-inspection": _document_validation_by_inspection,
    "validation/by-review-of-design": _document_validation_by_review_of_design,
}


def _status(item: Item) -> str:
    if not item.view["pre-qualified"]:
        return "not pre-qualified"
    if item.view["validated"]:
        return "validated"
    return "**not validated**"


def _validation_role(item: Item, role: str) -> str:
    if role.startswith("validation"):
        return role
    return f"{_status(item)} {role}"


def _validation_status(item: Item, role: str) -> str:
    if role.startswith("validation"):
        return role
    return f"{_status(item)} {role}"


def _is_include_enabled(enabled_set: EnabledSet, link: Link) -> bool:
    return is_enabled(enabled_set, link["enabled-by"])


def _add_validations(ctx: _Context) -> None:
    status = _status(ctx.item)
    kind = get_kind(ctx.item)
    validations = ctx.item.view["validation-dependencies"]
    if len(validations) == 0:
        with ctx.content.topic("Validation"):
            ctx.content.add(f"This {kind} is {status}.")
    elif len(validations) == 1:
        validation = validations[0]
        item_2 = ctx.item.cache[validation[0]]
        link = ctx.mapper.get_link(ctx.item.cache[validation[0]],
                                   document_key="test-plan")
        if ctx.item == item_2:
            body = (f"This {kind} is validated by a {validation[1]} "
                    f"specified by {link}.")
        else:
            body = (f"This {status} {kind} is validated by the "
                    f"{_validation_status(item_2, validation[1])} {link}.")
        with ctx.content.topic("Validation"):
            ctx.content.add(body)
    else:
        items: list[str] = []
        for validation in validations:
            item_2 = ctx.item.cache[validation[0]]
            link = ctx.mapper.get_link(item_2, document_key="test-plan")
            items.append(
                f"{link} ({_validation_status(item_2, validation[1])})")
        with ctx.content.topic("Validations"):
            ctx.content.add_list(
                items, f"The validation of this {status} {kind} "
                "depends on the following items:")


_VALIDATION_APPROACH = """The specification is a tree of specification items.
The root of the specification tree is ${/req/root:/spec}.  For each requirement
and interface a validation status can be determined.  An interface is *not
pre-qualified* if and only if at least one of the following conditions is met:

* *N1*: It has the ${/acfg/constraint/option-not-pre-qualified:/spec} usage
  constraint.

* *N2*: It has the ${/constraint/constant-not-pre-qualified:/spec} usage
  constraint.

* *N3*: It has the ${/constraint/directive-not-pre-qualified:/spec} usage
  constraint.

* *N4*: It is an interface container and all interfaces placed into this
  container are *not pre-qualified*.

An item is *validated* if and only if at least one of the following conditions
is met:

* *V1*: It has at least one not *not pre-qualified* refinement and all its
  refinements are *validated* or *not pre-qualified*.

* *V2*: It is a validation by test and at least one test result is available
  for this test and there are no unexpected test failures in the test results
  for this test.

* *V3*: It is a validation by analysis, inspection, or review of design.

* *V4*: It is a glossary term and its a member of a glossary group.

* *V5*: It is a constraint and it is a refinement of
  ${/req/usage-constraints:/spec}.

* *V6*: It is a design target and at least one test result is available for
  this target and there are no unexpected test failures in the test results for
  this target.

* *V7*: It is an erratum and each errata group which reaches it has at least
  one validation which resolves the erratum, and all these validations are
  *validated*.

* *V8*: It is an errata document and all its enabled errata are *validated*.

An errata group reaches each enabled erratum of the errata documents which it
references.  An errata group refines its errata documents in the sense of
*V1*.

An item which is neither *validated* nor *not pre-qualified* is *not
validated*.  To check that all items are validated it is sufficient to check
the status of the root item: SPEC_ROOT.

Because of condition *V1* it is important to also consider the *not
pre-qualified* items in the validation procedure.  Some of the not
pre-qualified interfaces are fully specified with documentation entries.  They
are used to generate the ${/glossary/api:/term} header files and documentation.
In the generated API header files, there is a mix of pre-qualified and not
pre-qualified interfaces.  The not pre-qualified interfaces have no functional
specification and their implementation is removed from the pre-qualified
libraries.  For example, the use of a not pre-qualified function, would lead to
unresolved symbols at application link time.  In the user documentation, they
are marked as not pre-qualified through the corresponding usage constraint.

There are the following roles of refinement and validation items:

* *refinement*: The item is a requirement which refines a more general
  requirement.

* *group member*: The item is a member of an interface group.  Interfaces are
  organized in interface groups.  The interface groups define the software
  architecture and detailed design components.

* *interface placement*: The item is placed into an interface container.  For
  example, header files are interface containers.

* *interface function*: The item is a functional requirement which defines a
  function of an interface.

* *interface enumerator*: The item is an enumerator of an enumeration
  interface.

* *function implementation*: The item is the specification of a function used
  to implement interface functions.

* *validation by test*: The item is a test case which validates a requirement.
  The test case status is listed along the role in parenthesis where ``P``
  indicates a passed test case, ``F`` indicates an unexpectedly failed test
  case, and ``X`` indicates an expectedly failed test case.  For each test
  result, a status is listed.

* *validation by analysis*, *validation by inspection*, *validation by review
  of design*: The item is an analysis, inspection, or review of design which
  validates a requirement.

The table below lists for each requirement and interface related to the current
document, the validation status (*validated*, *not pre-qualified*, or *not
validated*), the associated refinement or validation items, and the role of the
refinement or validation item.  The table is a linearization of the
specification tree.  Parent items are on the left hand side.  Child items are
on the right hand side.  The table is ordered by the tree depth of parent items
starting with the root item.  Some items contain a functional or performance
specification along the associated validation test code.  These items show up
both as parent and child item in the same row where the child item has a
validation by test role.  The *not pre-qualified* interfaces (with the
exception of interface groups and containers) have no associated refinements or
validations, so the corresponding table entries are N/A."""


class SpecDocumentBuilder(DocumentBuilder):
    """ Builds documents presenting specification items. """

    # True where the document reproduces the documentation of its items.  A
    # document which only refers to an item reproduces nothing of it and names
    # no license of it.
    documents_items = False

    def __init__(self, director: PackageBuildDirector, item: Item):
        super().__init__(director, item)
        self.mapper.topic_as_definition = True
        spec = self.input("spec")
        assert isinstance(spec, SpecItemCacheBase)
        self.spec = spec
        try:
            spec_compare_registry = self.input("spec-compare-registry")
            assert isinstance(spec_compare_registry, CompareSpecsRegistry)
        except KeyError:
            spec_compare_registry = None
        self.spec_compare_registry = spec_compare_registry
        my_type = self.item.type
        self.mapper.add_get_value(f"{my_type}:/validation-verification",
                                  self._validation_verification)
        self.mapper.add_get_value(f"{my_type}:/spec-tree", self._spec_tree)

    def get_items_of_document(self) -> list[Item]:
        """ Get the items of this document. """
        return self.spec.get_related_interfaces_and_requirements()

    def get_parts_of_document(self) -> list[Item]:
        if not self.documents_items:
            return []
        return self.get_items_of_document()

    def add_item_changes(self, content: TextContent, item: Item) -> None:
        """ Add the item changes to the content. """
        spec_compare_registry = self.spec_compare_registry
        if spec_compare_registry is not None:
            with content.topic("Changes"):
                spec_compare_registry.add_item_changes(content, item.uid)

    def add_item(self, content: TextContent, item: Item) -> None:
        """ Add the item documentation to the content. """
        with content.section(item.spec, label=spec_label(item)):
            self._add_item_body(content, item)

    def _add_item_body(self, content: TextContent, item: Item) -> None:
        content.register_license_and_copyrights_of_item(item)
        with self.mapper.scope(item):
            _ITEM_DOCUMENTER[item.type](_Context(content, item, self.mapper,
                                                 CodeMapper(item), self.spec,
                                                 self.file_path))
            self.add_item_changes(content, item)

    def _validation_status(self, item: Item) -> str:
        validation_status = item.view.get("validation-status", "N/A")
        if isinstance(validation_status, str):
            return validation_status
        validation_status = self.mapper.format_link(validation_status[0],
                                                    validation_status[1])
        return f"N/A ({validation_status})"

    def _get_validation_table_target(self, item: Item) -> str:
        target = f"_`{item.uid}`"
        if item.type.startswith("reference/"):
            # An errata document has no section, so its row cites the work.
            cite = self.mapper.substitute(f"${{{item.uid}:/cite}}")
            return f"{target} {cite}"
        return target

    def _add_validation_table(self, content: TextContent) -> None:
        """ Add the document item validation table to the content. """
        get_link = self.mapper.get_link
        item_cache = self.item.cache
        items = self.get_items_of_document()
        root_item = item_cache["/req/root"]
        if root_item in items:
            spec_root = ":ref:`spec:/req/root </req/root>`"
        else:
            spec_root = get_link(root_item)
        content.add(
            self.mapper.substitute(
                _VALIDATION_APPROACH.replace("SPEC_ROOT", spec_root)))
        rows: list[tuple[str | int,
                         ...]] = [("Interface / Requirement", "Status",
                                   "Refinement / Validation", "Role")]
        for item in sorted(items,
                           key=lambda x:
                           (len(x.view["order"]), x.view["order"])):
            req: str | int = self._get_validation_table_target(item)
            status: str | int = _status(item)
            for validation in item.view["validation-dependencies"]:
                item_2 = item_cache[validation[0]]
                role = _validation_role(item_2, validation[1])
                if role == "validation by test":
                    role = (f"{role} "
                            f"{get_test_result_status(item_2, self.mapper)}")
                if item != item_2 and item_2 in items:
                    item_2_ref = f"`{item_2.uid}`_"
                elif item_2.type == "memory-benchmark":
                    item_2_ref = (f":ref:`{item_2.uid} "
                                  f"<BenchmarkSpec{item_2.ident}>`")
                else:
                    item_2_ref = get_link(item_2,
                                          document_key="test-plan").replace(
                                              "spec:", "")
                rows.append((req, status, item_2_ref, role))
                req = ROW_SPAN
                status = ROW_SPAN
            if isinstance(req, str) and req:
                rows.append(
                    (req, status, "N/A", self._validation_status(item)))
        content.add_grid_table(rows, [32, 14, 32, 22], font_size=-4)

    def _validation_verification(self, ctx: ItemGetValueContext) -> str:
        with self.section_content(ctx) as (content, _):
            self._add_validation_table(content)
            return content.join()

    def _spec_tree(self, ctx: ItemGetValueContext) -> str:
        """
        Present the root item and each item which the validation reaches from
        it.

        The substitution is ``${.:/spec-tree:<level-change>:<root>}``.  Each
        item gets the section of its documenter.  The sections nest in the
        order of the validation.  A link to a presented item references its
        section.
        """
        with self.section_content(ctx) as (content, root_uid):
            assert root_uid
            root = self.item.cache[root_uid]
            order = root.view["order"]
            prefix = order[:-1]
            items = [root] + [
                item for item in sorted(self.spec.related_items,
                                        key=lambda item: item.view["order"])
                if len(item.view["order"]) > len(order)
                and item.view["order"][:len(prefix)] == prefix
            ]
            self.mapper.presented_items.update(items)
            levels: list[int] = []
            for item in items:
                level = len(item.view["order"]) - len(order)
                while levels and levels[-1] >= level:
                    content.close_section()
                    levels.pop()
                content.open_section(item.spec, label=spec_label(item))
                levels.append(level)
                self._add_item_body(content, item)
            for _ in levels:
                content.close_section()
            return content.join()
