# SPDX-License-Identifier: BSD-2-Clause
""" Tests for the pkgitems module. """

# Copyright (C) 2023, 2026 embedded brains GmbH & Co. KG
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

import graphlib
import logging
import pytest
from pathlib import Path

import specitems
from specitems import EmptyItem, EmptyItemCache, Item, ItemGetValueContext

import specmake
from specmake import (BuildItem, BuildItemFactory, BuildItemMapper,
                      BuildItemTypeProvider, build_item_input,
                      create_build_item_factory, PackageBuildDirector,
                      PackageComponent)
from specmake.rtems import RTEMSPackageComponent

from .util import create_package, create_test_director, get_and_clear_log


class _TestItem(BuildItem):

    def __init__(self, director: PackageBuildDirector, item: Item):
        super().__init__(director, item, BuildItemMapper(item, self))
        my_type = self.item.type
        self.mapper.add_get_value(f"{my_type}:/input", self._get_input)
        self.mapper.add_get_value(f"{my_type}:/inputs", self._get_inputs)
        self.mapper.add_get_value(f"{my_type}:/input-links",
                                  self._get_input_links)
        self.mapper.add_get_value(f"{my_type}:/output", self._get_output)

    def run(self):
        try:
            value = self.mapper.substitute("${.:/make-params/value}")
        except ValueError:
            pass
        else:
            logging.info("%s: substitute: %s", self.uid, value)
            self.item.cache["/pkg/output/test-make"]["links"][1]["params"][
                "result"] = self.mapper.substitute(value)

    def _get_input(self, ctx: ItemGetValueContext):
        name = ctx.mapper[".:/make-params/name"]
        logging.info("%s: get input for: %s", self.uid, name)
        return self.input(name).uid

    def _get_inputs(self, ctx: ItemGetValueContext):
        name = ctx.mapper[".:/make-params/name"]
        logging.info("%s: get inputs for: %s", self.uid, name)
        return " ".join(item.uid for item in self.inputs(name))

    def _get_input_links(self, ctx: ItemGetValueContext):
        name = ctx.mapper[".:/make-params/name"]
        logging.info("%s: get input links for: %s", self.uid, name)
        return " ".join(link.item.uid for link, _ in self.input_links(name))

    def _get_output(self, ctx: ItemGetValueContext):
        name = ctx.mapper.substitute("${.:/make-params/name}")
        logging.info("%s: get output for: %s", self.uid, name)
        return self.output(name).uid


def test_package_build_cycle(caplog, tmpdir):
    with pytest.raises(graphlib.CycleError, match="nodes are in a cycle"):
        package = create_package(caplog, Path(tmpdir), Path("spec-cycle"), [])


def test_packagebuild(caplog, tmpdir, monkeypatch):
    command = []
    staged_files = []

    def _run_command(args, cwd, stdout=None):
        command.append(cwd)
        command.extend(args)
        if "--name-only" in args:
            stdout.extend(staged_files)
        return 0

    def _subprocess_run(args, check, input, cwd):
        command.append(cwd)
        command.extend(args)
        return 0

    monkeypatch.setattr(specmake.pkgitems, "run_command", _run_command)
    monkeypatch.setattr(specmake.pkgitems.subprocess, "run", _subprocess_run)
    tmp_dir = Path(tmpdir)
    package = create_package(caplog, tmp_dir, Path("spec-packagebuild"), [])
    director = package.director
    director.factory.add_constructor("pkg/test-mapper", _TestItem)

    mapper = BuildItemMapper(package.item, package)
    with pytest.raises(NotImplementedError):
        mapper.get_link(mapper.item)

    director.build_package()
    log = get_and_clear_log(caplog)
    assert "INFO /pkg/steps/a: create build item" in log
    assert "INFO /pkg/steps/b: create build item" not in log
    assert "INFO /pkg/steps/c: input is disabled: /pkg/steps/b" in log
    assert "INFO /pkg/steps/c: output is disabled: /pkg/output/b" in log

    director.build_package(force=["/pkg/steps/a"])
    log = get_and_clear_log(caplog)
    assert "INFO /pkg/steps/a: build is forced" in log
    assert "INFO /pkg/steps/c: input has not changed: /pkg/steps/a" in log

    director.build_package(only=["/pkg/steps/a"])
    log = get_and_clear_log(caplog)
    assert "INFO /pkg/steps/c" not in log

    director.build_package(skip=["/pkg/steps/a"])
    log = get_and_clear_log(caplog)
    assert "INFO /pkg/steps/a: build is skipped" in log

    director.build_package()
    log = get_and_clear_log(caplog)
    assert "INFO /pkg/steps/a: build is unnecessary" in log
    assert "INFO /pkg/steps/c: build is unnecessary" in log

    # Test PackageComponent
    subcomponent = director["/pkg/sub/component"]
    assert isinstance(subcomponent, PackageComponent)
    assert subcomponent["arch"] == "sub-arch"
    assert subcomponent["bsp"] == "gr712rc"
    assert subcomponent.enabled_set == set()
    assert subcomponent.selection.enabled_set == {"four", "five"}
    with pytest.raises(KeyError):
        subcomponent["does-not-exist"]
    with pytest.raises(ValueError):
        subcomponent.substitute("${.:/component/does-not-exist}")
    assert package.substitute("${.:/component/arch}") == "sparc"
    assert subcomponent.substitute("${.:/component/arch}") == "sub-arch"
    with pytest.raises(KeyError, match="there is no resource"):
        subcomponent.get_resource("foo")
    doc = director["/pkg/source/empty"]
    assert director.package.get_resource("blub") == (
        doc,
        f"{tmpdir}/path/to/blub",
        None,
        None,
    )
    assert subcomponent.get_resource("bar") == (
        doc,
        f"{tmpdir}/path/to/bar",
        "Label",
        "Name",
    )
    assert subcomponent.get_resource("blub") == (
        doc,
        f"{tmpdir}/path/to/blub",
        None,
        None,
    )
    assert director["/pkg/source/a"].get_resource("blub") == (
        doc,
        f"{tmpdir}/other/path/to/blub",
        None,
        None,
    )
    assert director["/pkg/source/b"].get_resource("blub") == (
        doc,
        f"{tmpdir}/path/to/blub",
        None,
        None,
    )

    # Test BuildItem methods
    c = director["/pkg/steps/c"]
    assert isinstance(c, _TestItem)
    assert c.is_present()
    data = director.factory.export_data(c.item, True, len(c.item.cache))
    assert data == director.factory.export_data(c.item, False,
                                                len(c.item.cache))
    assert data == {
        "SPDX-License-Identifier":
        "CC-BY-SA-4.0 OR BSD-2-Clause",
        "copyrights": [
            "Copyright (C) 2023 embedded brains GmbH & Co. KG",
        ],
        "enabled-by":
        True,
        "links": [
            {
                "hash": c["links"][0]["hash"],
                "name": "component",
                "role": "input",
                "uid": "../component",
            },
            {
                "hash": c["links"][1]["hash"],
                "name": "foo",
                "role": "input",
                "uid": "a",
            },
            {
                "name": "blub",
                "role": "output",
                "uid": "../output/a",
            },
            {
                "name": "moo",
                "role": "output",
                "uid": "../output/b",
            },
        ],
        "pkg-type":
        "test-mapper",
        "type":
        "pkg",
        "values": {
            "a":
            "a",
            "b": [
                "b1",
                "b2",
            ],
            "c":
            "c",
            "list": [
                "${.:/values/a}",
                "${.:/values/b}",
                [
                    "d",
                    "e",
                ],
                "${.:/values/c}",
            ],
        },
    }
    data = director.factory.export_data(c.item, True, 0)
    assert data == director.factory.export_data(c.item, False, 0)
    assert data == {
        "SPDX-License-Identifier":
        "CC-BY-SA-4.0 OR BSD-2-Clause",
        "copyrights": [
            "Copyright (C) 2023 embedded brains GmbH & Co. KG",
        ],
        "enabled-by":
        True,
        "links": [
            {
                "hash": None,
                "name": "component",
                "role": "input",
                "uid": "../component",
            },
            {
                "hash": None,
                "name": "foo",
                "role": "input",
                "uid": "a",
            },
            {
                "name": "blub",
                "role": "output",
                "uid": "../output/a",
            },
            {
                "name": "moo",
                "role": "output",
                "uid": "../output/b",
            },
        ],
        "pkg-type":
        "test-mapper",
        "type":
        "pkg",
        "values": {
            "a":
            "a",
            "b": [
                "b1",
                "b2",
            ],
            "c":
            "c",
            "list": [
                "${.:/values/a}",
                "${.:/values/b}",
                [
                    "d",
                    "e",
                ],
                "${.:/values/c}",
            ],
        },
    }
    assert c.lazy_verify()
    assert str(c.description) == ""
    c.commit("no description")
    assert c != 123
    with pytest.raises(TypeError):
        assert c < 123

    # Test build item substitution
    c["foo"] = "bar"
    c["blub"] = "${.:/foo}"
    assert c["foo"] == "bar"
    assert "foo" in c
    assert "nil" not in c
    assert c["blub"] == "bar"
    assert c.get("does-not-exist", "${.:/foo}") == "bar"
    assert c.substitute(c.item["blub"], c.item) == "bar"
    assert c.substitute(
        "${.:/component/deployment-directory:relpath %(.:/component/prefix-directory)}"
    ) == "pkg"
    c["absolute"] = "/a/b/c"
    assert c.substitute("${.:/absolute:relpath}") == "/a/b/c"
    c.mapper.base_path = "/a"
    assert c.substitute("${.:/absolute:relpath}") == "b/c"
    c.mapper.base_path = "/"
    assert c.substitute("${/pkg/component:/spec}") == "spec:/pkg/component"
    assert c.substitute(
        "${/pkg/issue/rtems/2189:/name}"
    ) == "`RTEMS Ticket #2189 <https://devel.rtems.org/ticket/2189>`__"
    assert c.substitute("${/pkg/component:/component/whoami}") == "pkg"
    assert c.substitute("${/pkg/sub/component:/component/whoami}") == "sub"
    assert c.substitute(
        "${/pkg/sub/s/component:/component/whoami}") == "sub-sub-s"
    assert c.substitute(
        "${/pkg/sub/s/link-hub:/component/whoami}") == "sub-sub-s"
    licenses = director["/pkg/sub/s/link-hub"].content_context.licenses
    assert licenses.primary == "CC-BY-SA-4.0"
    assert licenses.accepted == ["BSD-2-Clause"]
    root = director["/pkg/component"].item
    accepted = root.data.pop("accepted-licenses")
    licenses = director["/pkg/sub/t/link-hub"].content_context.licenses
    root["accepted-licenses"] = accepted
    assert licenses.accepted == []
    assert c.substitute(
        "${/pkg/sub/t/link-hub:/component/whoami}") == "sub-sub-t"
    with c.component_scope(subcomponent):
        assert c.component["arch"] == "sub-arch"
    assert c.component.uid == "/pkg/component"
    variant_config = c.component["config"]
    c.component["config"] = ""
    assert c.component["name"] == "sparc-gr712rc-4"
    assert c.component["ident"] == "sparc/gr712rc/4"
    c.component["config"] = variant_config
    assert c.component["name"] == "sparc-gr712rc-smp-4"
    assert c.component["ident"] == "sparc/gr712rc/smp/4"
    assert c.component["arch"] == "sparc"
    assert c.enabled_set == set()
    c.item.view["foo"] = "bar"
    with subcomponent.scope():
        assert sorted(c.enabled_set) == ["five", "four"]
        assert c.item.view["foo"] == "bar"
        c.item.view["foo"] = "blub"
        assert c.item.view["foo"] == "blub"
    assert c.item.view["foo"] == "bar"
    assert c.enabled
    assert build_item_input(c.item, "foo").uid == "/pkg/steps/a"
    assert build_item_input(c.item, "bar").uid == "/pkg/steps/a"
    with pytest.raises(KeyError):
        build_item_input(c.item, "blub")
    assert c.input("foo").uid == "/pkg/steps/a"
    assert list(item.uid
                for _, item in c.input_links("foo")) == ["/pkg/steps/a"]
    with pytest.raises(KeyError):
        c.input("nix")
    with pytest.raises(KeyError):
        c.input_link("nix")
    assert [item.uid for item in c.inputs()
            ] == ["/pkg/component", "/pkg/steps/a", "/pkg/steps/a"]
    assert [item.uid for item in c.inputs("foo")] == ["/pkg/steps/a"]
    assert c.output("blub").uid == "/pkg/output/a"
    with pytest.raises(KeyError):
        c.output("nix")
    with pytest.raises(KeyError):
        c.output("moo")
    assert c["values"]["list"] == ["a", "b1", "b2", ["d", "e"], "c"]
    c.clear()

    # Test Git support

    director.git_directory = None

    command = []
    c.git_commit("reason")
    assert command == []

    command = []
    c.git_add(["modules/foobar"])
    assert command == []

    command = []
    c.git_remove(["modules/foobar"])
    assert command == []

    assert c.git_is_clean()
    assert command == []

    director.git_directory = str(tmp_dir / "pkg")
    director.submodules = tuple()

    staged_files = []
    command = []
    c.git_commit("reason")
    assert command == [
        str(tmp_dir / "pkg"), "git", "diff", "--name-only", "--cached"
    ]

    staged_files = ["x"]
    command = []
    c.git_commit("reason")
    assert command == [
        str(tmp_dir / "pkg"), "git", "diff", "--name-only", "--cached",
        str(tmp_dir / "pkg"), "git", "commit", "-m", "/pkg/steps/c: reason"
    ]

    command = []
    assert c.git_is_clean()
    assert command == [str(tmp_dir / "pkg"), "git", "status", "--short"]

    command = []
    c.git_add("modules/foobar")
    assert command == [
        str(tmp_dir / "pkg"), "git", "add", "--force",
        "--pathspec-from-file=-", "--pathspec-file-nul"
    ]

    command = []
    c.git_add(["modules/foobar"])
    assert command == [
        str(tmp_dir / "pkg"), "git", "add", "--force",
        "--pathspec-from-file=-", "--pathspec-file-nul"
    ]

    command = []
    c.git_remove(["modules/foobar"])
    assert command == [
        str(tmp_dir / "pkg"), "git", "rm", "--cached", "--ignore-unmatch",
        "--quiet", "--pathspec-from-file=-", "--pathspec-file-nul"
    ]

    command = []
    director.add_submodule("modules")
    c.git_add(["modules/foobar"])
    assert command == []

    command = []
    c.git_remove(["modules/foobar"])
    assert command == []


def test_build_item_run(caplog, tmp_path):
    package = create_package(caplog, tmp_path, Path("spec-packagebuild"),
                             ["test-make"])
    director = package.director
    director.factory.add_constructor("pkg/test-mapper", _TestItem)
    test_make = director["/pkg/output/test-make"]
    make_link = test_make.item["links"][1]

    make_link["params"]["name"] = "source"
    make_link["params"]["value"] = "$${.:/inputs}"
    make_link["hash"] = None
    director.build_package()
    assert make_link["params"]["result"] == "/pkg/source/a /pkg/source/e"

    make_link["params"]["name"] = "source"
    make_link["params"]["value"] = "$${.:/input-links}"
    make_link["hash"] = None
    director.build_package()
    assert make_link["params"]["result"] == "/pkg/source/a /pkg/source/e"

    make_link["params"]["name"] = None
    make_link["params"]["value"] = "$${.:/input-links}"
    make_link["hash"] = None
    director.build_package()
    assert make_link["params"][
        "result"] == "/pkg/component /pkg/source/a /pkg/source/e"

    make_link["params"]["name"] = "does-not-exist"
    make_link["params"]["value"] = "$${.:/input}"
    make_link["hash"] = None
    with pytest.raises(ValueError):
        director.build_package()

    make_link["params"]["name"] = "does-not-exist"
    make_link["params"]["value"] = "$${.:/output}"
    make_link["hash"] = None
    with pytest.raises(ValueError):
        director.build_package()


def test_builditemmapper():
    director = create_test_director()
    data = {
        "SPDX-License-Identifier": "CC-BY-SA-4.0 OR BSD-2-Clause",
        "copyrights": ["Copyright (C) 2026 embedded brains GmbH & Co. KG"],
        "license-info": [],
        "directory": "",
        "directory-state-type": "explicit",
        "enabled-by": True,
        "files": [],
        "hash": None,
        "links": [],
        "pkg-type": "directory-state",
        "type": "pkg",
    }
    item = director.item_cache.add_item("/item", data)
    build_item = director["/item"]
    mapper = build_item.mapper

    assert mapper.base_path == "/"
    assert mapper.format == ".rst"
    assert mapper.format_code("code") == "``code``"
    assert mapper.format_link("name", "target") == "`name <target>`__"
    assert mapper.relpath("/foo/bar") == "/foo/bar"
    mapper.base_path = "/foo"
    assert mapper.relpath("/foo/bar") == "bar"
    assert mapper.relpath("foo/bar") == "foo/bar"
    assert mapper.format_link("name", "/foo/bar") == "`name <bar>`__"
    assert mapper.format_link("name",
                              "https://x.y") == "`name <https://x.y>`__"
    mapper.base_path = "/"
    assert mapper.format_reference("name", "label") == ":ref:`name <label>`"
    assert mapper.format_reference("a<b>c",
                                   "label") == ":ref:`a\\<b>c <label>`"
    assert mapper.format_link("a<b>c", "target") == "`a<b>c <target>`__"

    mapper.set_format("foobar.md")
    assert mapper.base_path == "/"
    assert mapper.format == ".md"
    assert mapper.format_code("code") == "`code`"
    assert mapper.format_link("name", "target") == "[name](target)"
    mapper.base_path = "/foo"
    assert mapper.format_link("name", "/foo/bar") == "[name](bar)"
    assert mapper.format_link("name", "https://x.y") == "[name](https://x.y)"
    mapper.base_path = "/"
    assert mapper.format_reference("name", "label") == "{ref}`name <label>`"
    assert mapper.format_reference("a<b>c", "label") == "[a<b>c](label)"
    assert mapper.format_link("a<b>c", "target") == "[a<b>c](target)"

    mapper.set_format("foobar.rst")
    assert mapper.base_path == "/"
    assert mapper.format == ".rst"
    assert mapper.format_code("code") == "``code``"
    assert mapper.format_link("name", "target") == "`name <target>`__"
    mapper.base_path = "/foo"
    assert mapper.format_link("name", "/foo/bar") == "`name <bar>`__"
    assert mapper.format_link("name",
                              "https://x.y") == "`name <https://x.y>`__"
    mapper.base_path = "/"
    assert mapper.format_reference("name", "label") == ":ref:`name <label>`"


def test_builditem_transformer():
    director = create_test_director()
    director.package["list"] = [
        {
            "enabled-by": True,
            "value": "A"
        },
        {
            "enabled-by": False,
            "value": "B"
        },
        "${.:/x}",
    ]
    director.package["x"] = "C"
    data = {
        "SPDX-License-Identifier": "CC-BY-SA-4.0 OR BSD-2-Clause",
        "copyrights": ["Copyright (C) 2026 embedded brains GmbH & Co. KG"],
        "license-info": [],
        "directory": "",
        "directory-state-type": "explicit",
        "enabled-by": True,
        "files": [],
        "hash": None,
        "links": [],
        "params": {
            "list": [
                {
                    "enabled-by": True,
                    "value": "a"
                },
                {
                    "enabled-by": False,
                    "value": "b"
                },
                "${.:/params/x}",
            ],
            "x":
            "c"
        },
        "pkg-type": "directory-state",
        "type": "pkg",
    }
    item = director.item_cache.add_item("/item", data)
    build_item = director["/item"]
    assert build_item.substitute("${.:/params/list:join}") == "a,c"
    assert build_item.substitute("${.:/params/list:join separator=+}") == "a+c"
    assert build_item.substitute("${.:/component/list:join}") == "A,C"


def test_export_clearance():
    item_cache = EmptyItemCache()
    item_cache.add_items({
        "/c": {
            "enabled-by": True,
            "a": {
                "b": "x",
                "n": 1
            },
            "d": {
                "e": "f"
            },
            "export-clearance": ["/l", "/d", "/a/b", "/a/z/y", "/m"],
            "l": [1, 2],
            "links": [{
                "role": "use-package-component-template",
                "uid": "/t1"
            }],
            "s": "t"
        },
        "/o": {
            "enabled-by":
            True,
            "links": [{
                "role": "use-package-component-template",
                "uid": "/t0"
            }, {
                "role": "use-package-component-template",
                "uid": "/t1"
            }]
        },
        "/t0": {
            "enabled-by":
            True,
            "attribute-actions": [{
                "action": "set-default",
                "path": "/l",
                "value": [1]
            }, {
                "action": "substitute",
                "path": "/d"
            }],
            "links": []
        },
        "/t1": {
            "enabled-by":
            True,
            "attribute-actions": [{
                "action": "set-default",
                "path": "/d",
                "value": {
                    "e": "f"
                }
            }, {
                "action": "set-default",
                "path": "/s",
                "value": "t"
            }],
            "links": [{
                "role": "use-package-component-template",
                "uid": "/t0"
            }, {
                "role": "use-package-template",
                "uid": "/t4"
            }]
        },
        "/t2": {
            "enabled-by":
            True,
            "attribute-actions": [{
                "action": "set-default",
                "path": "/a/b",
                "value": "x"
            }],
            "links": [{
                "role": "add-package-component-template",
                "uid": "/c"
            }]
        },
        "/t3": {
            "enabled-by": True,
            "links": []
        },
        "/t4": {
            "enabled-by":
            True,
            "attribute-actions": [{
                "action": "set-default",
                "path": "/l",
                "value": [3]
            }],
            "links": []
        },
        "/t5": {
            "enabled-by":
            True,
            "attribute-actions": [{
                "action": "set-default",
                "path": "/m",
                "value": "n"
            }],
            "links": [{
                "role": "add-package-template",
                "uid": "/c"
            }]
        }
    })
    for uid in ("/c", "/o"):
        item_cache[uid].type = "pkg/component/generic"
    for uid in ("/t0", "/t1", "/t2", "/t3", "/t4", "/t5"):
        item_cache[uid].type = "pkg/template/component"
    factory = create_build_item_factory()
    order = len(item_cache)
    data = factory.export_data(item_cache["/c"], True, order)
    assert data["l"] == []
    assert data["d"] == {}
    assert data["a"] == {"b": "", "n": 1}
    assert data["s"] == "t"
    assert item_cache["/c"]["l"] == [1, 2]
    assert [
        action.get("value") for action in factory.export_data(
            item_cache["/t0"], True, order)["attribute-actions"]
    ] == [[], None]
    assert [
        action["value"] for action in factory.export_data(
            item_cache["/t1"], True, order)["attribute-actions"]
    ] == [{}, "t"]
    assert factory.export_data(item_cache["/t2"], True,
                               order)["attribute-actions"][0]["value"] == ""
    assert "attribute-actions" not in factory.export_data(
        item_cache["/t3"], True, order)
    assert factory.export_data(item_cache["/t4"], True,
                               order)["attribute-actions"][0]["value"] == []
    assert factory.export_data(item_cache["/t5"], True,
                               order)["attribute-actions"][0]["value"] == ""
    assert "export-clearance" not in factory.export_data(
        item_cache["/o"], True, order)
    item_cache["/c"]["export-clearance"] = ["/a/n"]
    with pytest.raises(ValueError,
                       match=r"/c: the export clearance path "
                       r"/a/n names a value of the type int"):
        factory.export_data(item_cache["/c"], True, order)


def test_export_clearance_attribute_path():
    item_cache = EmptyItemCache()
    item_cache.add_items({
        "/c": {
            "enabled-by":
            True,
            "export-clearance":
            ["/q[1]/r", "/q[-1]", "/s/u", "/s/v", "/w", "/x[0]/y", "/z[9]"],
            "links": [{
                "role": "use-package-component-template",
                "uid": "/t"
            }],
            "q": [{
                "r": "a"
            }, {
                "r": "b"
            }, ["c"]],
            "s":
            "t",
            "w":
            "x",
            "z": []
        },
        "/t": {
            "enabled-by":
            True,
            "attribute-actions": [{
                "action": "set-default",
                "path": "/s",
                "value": {
                    "u": "v",
                    "k": "l"
                }
            }, {
                "action": "set-default",
                "path": "/w/a",
                "value": "b"
            }, {
                "action": "set-default",
                "path": ["/n", "/x"],
                "value": [{
                    "y": "z"
                }]
            }, {
                "action": "set-default",
                "path": "/q[0]",
                "value": {
                    "r": "s"
                }
            }, {
                "action": "set-default",
                "path": "/n",
                "value": "m"
            }, {
                "action": "remove",
                "path": "/s/u"
            }],
            "links": []
        }
    })
    item_cache["/c"].type = "pkg/component/generic"
    item_cache["/t"].type = "pkg/template/component"
    factory = create_build_item_factory()
    order = len(item_cache)
    data = factory.export_data(item_cache["/c"], True, order)
    assert data["q"] == [{"r": "a"}, {"r": ""}, []]
    assert data["s"] == "t"
    assert data["w"] == ""
    assert data["z"] == []
    actions = factory.export_data(item_cache["/t"], True,
                                  order)["attribute-actions"]
    assert [action.get("value") for action in actions] == [{
        "u": "",
        "k": "l"
    }, "", [{
        "y": ""
    }], {
        "r": "s"
    }, "m", None]
    for path, message in (("/a//b", r"/c: invalid segment '' in attribute "
                           r"path '/a//b'"),
                          ("/", r"/c: the attribute path / denotes the root")):
        item_cache["/c"]["export-clearance"] = [path]
        with pytest.raises(ValueError, match=message):
            factory.export_data(item_cache["/c"], True, order)
        with pytest.raises(ValueError, match=message):
            factory.export_data(item_cache["/t"], True, order)


def test_component_scope_hides_unrelated_components(caplog, tmpdir):
    package = create_package(caplog, Path(tmpdir), Path("spec-packagebuild"),
                             [])
    director = package.director
    root = director["/pkg/component"]
    sub = director["/pkg/sub/component"]
    sub_s = director["/pkg/sub/s/component"]
    sub_t = director["/pkg/sub/t/component"]
    assert sub_s.is_related(sub_s)
    assert sub_s.is_related(sub)
    assert sub_s.is_related(root)
    assert root.is_related(sub_s)
    assert not sub_s.is_related(sub_t)
    assert not sub_t.is_related(sub_s)

    # The item of a component is enabled with the enabled set of its own
    # component, but only in the scope of a related component.
    item = director.item_cache["/pkg/sub/t/link-hub"]
    item["enabled-by"] = "sub-sub-t"
    assert sub_t.selection.is_enabled(item)
    assert sub.selection.is_enabled(item)
    assert root.selection.is_enabled(item)
    assert not sub_s.selection.is_enabled(item)
    item["enabled-by"] = "sub-sub-s"
    assert not sub_t.selection.is_enabled(item)

    # An RTEMS component hides unrelated components in the same way
    item["enabled-by"] = "sub-sub-t"
    rtems_s = RTEMSPackageComponent(director, sub_s.item)
    assert not rtems_s.selection.is_enabled(item)
