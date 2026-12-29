"""Regression tests for Python evaluation and binding boundaries in real reports."""

from __future__ import annotations

import ast
import sys
import textwrap
from collections import Counter
from collections.abc import Sequence

import pytest

from slopscope import composition, composition_semantics
from slopscope.composition_semantics import ImportMap, _ScopedImports


def analyze(source: str, *, test_file: bool = False) -> composition.FileAnalysis:
    return composition.analyze_source(textwrap.dedent(source).lstrip("\n"), test_file=test_file)


def test_each_scope_body_is_collected_once(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies: list[Sequence[ast.AST]] = []
    collect = composition_semantics._scope_nodes

    def counted(body: Sequence[ast.AST], *, function_scope: bool = False) -> list[ast.AST]:
        bodies.append(body)
        return collect(body, function_scope=function_scope)

    monkeypatch.setattr(composition_semantics, "_scope_nodes", counted)
    analyze(
        """
        import logging

        class Service:
            def __init__(self):
                self.log = logging.getLogger("service")

            def run(self):
                def nested():
                    self.log.info("run")
                nested()
        """
    )

    # Module, class, two methods, and the nested function.
    assert len(bodies) == 5
    assert len({id(body) for body in bodies}) == 5


def test_overload_spelled_with_compatibility_characters_is_recognized() -> None:
    result = analyze(
        """
        from typing import \uff4fverload

        @\uff4fverload
        def stub(): ...
        """
    )
    assert next(f for f in result.functions if f.name == "stub").overload


@pytest.mark.parametrize(
    "default",
    [
        "lambda logging: None",
        "lambda x=(lambda logging: None): x",
        "[lambda logging: None for item in ()]",
        "{item: (lambda logging: None) for item in ()}",
    ],
)
def test_signature_inventory_excludes_default_child_parameters(default: str) -> None:
    result = analyze(f'import logging\ndef f(x={default}):\n    logging.info("yes")\n')
    assert result.counts.tag("logging") == 2
    result = analyze(
        "from typing import overload\n"
        f"def f(x={default.replace('logging', 'overload')}):\n"
        "    @overload\n    def stub(): ...\n"
    )
    assert next(f for f in result.functions if f.name == "f.stub").overload


@pytest.mark.parametrize(
    "parameter", ["logging, /", "logging", "*logging", "*, logging", "**logging"]
)
def test_direct_signature_parameters_still_shadow(parameter: str) -> None:
    result = analyze(f'import logging\ndef f({parameter}):\n    logging.info("no")\n')
    assert result.counts.tag("logging") == 1


def test_child_default_parameters_do_not_invalidate_logger_assignment() -> None:
    result = analyze("""
        import logging
        def f(x=lambda logger: None):
            logger = logging.getLogger()
            logger.info("yes")
    """)
    assert result.counts.tag("logging") == 3


@pytest.mark.parametrize(
    "definition",
    [
        "def child(x=(ALIAS := object())): pass",
        "async def child(*, x=(ALIAS := object())): pass",
        "@(ALIAS := ordinary)\ndef child(): pass",
        "class Child((ALIAS := object())): pass",
        "class Child(metaclass=(ALIAS := object())): pass",
        "def child(x=lambda y=(ALIAS := object()): y): pass",
        "value = lambda x=(ALIAS := object()): x",
    ],
)
@pytest.mark.parametrize("nested", [False, True])
def test_definition_headers_invalidate_enclosing_aliases(definition: str, nested: bool) -> None:
    body = definition.replace("ALIAS", "logging") + '\nlogging.info("no")\n'
    if nested:
        body = "def enclosing():\n" + textwrap.indent(body, "    ")
    assert analyze("import logging\n" + body).counts.tag("logging") == 1
    body = definition.replace("ALIAS", "overload") + "\n@overload\ndef stub(): ...\n"
    if nested:
        body = "def enclosing():\n" + textwrap.indent(body, "    ")
    result = analyze("from typing import overload\n" + body)
    assert not next(f for f in result.functions if f.name.endswith("stub")).overload


def test_definition_body_writes_do_not_invalidate_enclosing_aliases() -> None:
    result = analyze("""
        import logging
        from typing import overload
        def child():
            logging = overload = object()
        class Child:
            logging = overload = object()
        logging.info("yes")
        @overload
        def stub(): ...
    """)
    assert result.counts.tag("logging") == 2
    assert next(f for f in result.functions if f.name == "stub").overload


@pytest.mark.parametrize(
    "expression",
    [
        '(logging.info("no"), (logging := object()))',
        '[logging.info("no") for item in () if (logging := object())]',
        '(lambda x=(logging := object()): x, logging.info("no"))',
    ],
)
def test_lambda_body_writes_are_local_throughout_body(expression: str) -> None:
    result = analyze(f'import logging\nf = lambda: {expression}\nlogging.info("yes")\n')
    assert result.counts.tag("logging") == 2


def test_lambda_nested_body_writes_do_not_shadow_outer_lambda() -> None:
    result = analyze("""
        import logging
        f = lambda: (
            logging.info("yes"),
            lambda: (logging := object()),
            [logging for logging in ()],
        )
        logging.info("yes")
    """)
    # The lambda assignment's full physical span is tagged by its one real call.
    assert result.counts.tag("logging") == 7


def test_lambda_defaults_use_the_enclosing_environment() -> None:
    result = analyze("""
        import logging
        f = lambda x=logging.info("default"): (logging := object())
        logging.info("outer")
    """)
    assert result.counts.tag("logging") == 3


@pytest.mark.parametrize(
    "expression",
    [
        '[a for x in () for a in logging.info("no") for logging in ()]',
        '{a for x in () if logging.info("no") for logging in () for a in ()}',
        '{x: a for x in () if logging.info("no") for logging in () for a in ()}',
        '(a for x in () for a in logging.info("no") for logging in ())',
        '[x for x in () if logging.info("no") for (logging, other) in ()]',
    ],
)
def test_all_comprehension_targets_are_lexically_local(expression: str) -> None:
    result = analyze(f'import logging\nvalues = {expression}\nlogging.info("yes")\n')
    assert result.counts.tag("logging") == 2


@pytest.mark.parametrize(
    "expression",
    [
        '[logging for logging in logging.info("yes")]',
        '{logging for logging in logging.info("yes")}',
        '{logging: logging for logging in logging.info("yes")}',
        '(logging for logging in logging.info("yes"))',
    ],
)
def test_comprehension_first_iterable_keeps_enclosing_binding(expression: str) -> None:
    result = analyze(f'import logging\nvalues = {expression}\nlogging.info("outer")\n')
    assert result.counts.tag("logging") == 3


@pytest.mark.skipif(sys.version_info < (3, 12), reason="type parameter syntax needs Python 3.12")
@pytest.mark.parametrize(
    "definition,expected",
    [
        ('def f[logging]():\n    logging.info("no")', 2),
        ('async def f[logging]():\n    logging.info("no")', 2),
        ('def f[*logging]():\n    logging.info("no")', 2),
        ('def f[**logging]():\n    logging.info("no")', 2),
        ('class C[logging]:\n    logging.info("no")', 2),
        ('class C[logging]:\n    def run(self):\n        logging.info("no")', 2),
        ('class C[logging](logging.info("no")): pass', 2),
        ('class C[logging](metaclass=logging.info("no")): pass', 2),
        ('type Alias[logging] = logging.info("no")', 2),
        ('def f[logging, T: logging.info("no")](): pass', 2),
        ('type Alias[logging, T: logging.info("no")] = T', 2),
        ('def f[logging](x: logging.info("no")) -> logging.info("no"): pass', 2),
        ('def f[logging](x=logging.info("yes")):\n    logging.info("no")', 3),
        ('@logging.getLogger()\ndef f[logging]():\n    logging.info("no")', 4),
        ('@logging.getLogger()\nclass C[logging]:\n    logging.info("no")', 4),
        ("def f[T: logging.getLogger()](): pass", 3),
        ("type Alias[T] = logging.getLogger()", 3),
    ],
)
def test_type_parameters_shadow_only_their_lexical_environments(
    definition: str, expected: int
) -> None:
    result = analyze(f'import logging\n{definition}\nlogging.info("outer")\n')
    assert result.counts.tag("logging") == expected


@pytest.mark.skipif(sys.version_info < (3, 13), reason="type parameter defaults need Python 3.13")
@pytest.mark.parametrize("kind", ["def f", "class C", "type Alias"])
def test_type_parameter_defaults_use_type_environment(kind: str) -> None:
    tail = (
        "(): pass" if kind.startswith("def") else ": pass" if kind.startswith("class") else " = T"
    )
    result = analyze(
        f'import logging\n{kind}[logging, T = logging.info("no")]{tail}\nlogging.info("yes")\n'
    )
    assert result.counts.tag("logging") == 2


@pytest.mark.skipif(sys.version_info < (3, 12), reason="type parameter syntax needs Python 3.12")
def test_generic_bases_and_fixture_annotations_do_not_resolve_imports() -> None:
    result = analyze(
        """
        from pydantic import BaseModel
        from pytest import fixture
        @fixture
        def resource[fixture](x: fixture): pass
        class Model[BaseModel](BaseModel): pass
    """,
        test_file=True,
    )
    assert result.counts.construct("data_shape_classes") == 0
    assert result.counts.placement("fixture") == 2


@pytest.mark.skipif(sys.version_info < (3, 12), reason="type parameter syntax needs Python 3.12")
def test_generic_parameters_shadow_nested_overloads_but_not_own_decorators() -> None:
    result = analyze("""
        from typing import overload
        @overload
        def genuine[overload]():
            @overload
            def fake(): ...
        class C[overload]:
            @overload
            def fake(self): ...
            def run(self):
                @overload
                def fake(): ...
        @overload
        def outside(): ...
    """)
    assert {f.name for f in result.functions if f.overload} == {"genuine", "outside"}


@pytest.mark.skipif(sys.version_info < (3, 12), reason="type parameter syntax needs Python 3.12")
def test_generic_annotation_scope_can_use_class_imports_without_leaking_to_methods() -> None:
    result = analyze("""
        class C:
            import logging
            def run[T: logging.getLogger()](self):
                logging.info("no")
            type Alias[T] = logging.getLogger()
    """)
    assert result.counts.tag("logging") == 3


@pytest.mark.parametrize("class_scope", [False, True])
@pytest.mark.parametrize("annotation_first", [False, True])
def test_annotation_only_keeps_module_and_class_runtime_imports(
    class_scope: bool, annotation_first: bool
) -> None:
    statements = ["import logging", "logging: object"]
    if annotation_first:
        statements.reverse()
    body = "\n".join(statements) + '\nlogging.info("yes")\n'
    if class_scope:
        body = "class C:\n" + textwrap.indent(body, "    ")
    assert analyze(body).counts.tag("logging") == 2
    statements = ["from typing import overload", "overload: object"]
    if annotation_first:
        statements.reverse()
    body = "\n".join(statements) + "\n@overload\ndef stub(): ...\n"
    if class_scope:
        body = "class C:\n" + textwrap.indent(body, "    ")
    assert next(f for f in analyze(body).functions if f.name.endswith("stub")).overload


@pytest.mark.parametrize("class_scope", [False, True])
def test_annotation_only_keeps_inferred_logger_alias(class_scope: bool) -> None:
    body = 'logger = logging.getLogger()\nlogger: object\nlogger.info("yes")\n'
    if class_scope:
        body = "class C:\n" + textwrap.indent(body, "    ")
    assert analyze("import logging\n" + body).counts.tag("logging") == 3


@pytest.mark.parametrize("scope", ["module", "class", "function"])
@pytest.mark.parametrize("value", ["", " = ordinary"])
def test_annotation_shadowing_depends_on_runtime_write_and_function_scope(
    scope: str, value: str
) -> None:
    body = f'logging: object{value}\nlogging.info("call")\n'
    if scope != "module":
        header = "class C:" if scope == "class" else "def f():"
        body = header + "\n" + textwrap.indent(body, "    ")
    expected = 2 if not value and scope != "function" else 1
    assert analyze("import logging\n" + body).counts.tag("logging") == expected


def test_function_annotation_still_shadows_overload() -> None:
    result = analyze("""
        from typing import overload
        def f():
            overload: object
            @overload
            def stub(): ...
    """)
    assert not next(f for f in result.functions if f.name == "f.stub").overload


def test_annotation_only_keeps_fixture_binding() -> None:
    result = analyze(
        """
        from pytest import fixture
        fixture: object
        @fixture
        def resource(): pass
    """,
        test_file=True,
    )
    assert result.counts.placement("fixture") == 2


@pytest.mark.parametrize("writer,reader", [("this", "self"), ("self", "this"), ("obj", "instance")])
@pytest.mark.parametrize(
    "writer_posonly,reader_posonly", [(False, False), (True, False), (False, True), (True, True)]
)
def test_logger_fields_follow_instance_receiver_identity(
    writer: str, reader: str, writer_posonly: bool, reader_posonly: bool
) -> None:
    writer_args = writer + (", /" if writer_posonly else "")
    reader_args = reader + (", /" if reader_posonly else "")
    result = analyze(f"""
        import logging
        class Service:
            def __init__({writer_args}):
                {writer}.log = logging.getLogger()
            def run({reader_args}):
                {reader}.log.info("yes")
        class Other:
            def run({reader_args}):
                {reader}.log.info("no")
    """)
    assert result.counts.tag("logging") == 3


@pytest.mark.parametrize(
    "method",
    [
        "def reset(instance):\n    instance.log = ordinary",
        "def reset(instance, /):\n    del instance.log",
        "@property\ndef reset(instance):\n    instance.log = ordinary",
        "@staticmethod\ndef reset(instance):\n    instance.log = ordinary",
        "@classmethod\ndef reset(instance):\n    instance.log = ordinary",
        "def reset(instance):\n    instance = ordinary\n    instance.log = logging.getLogger()",
    ],
)
def test_logger_field_conflicts_use_normalized_receiver(method: str) -> None:
    source = """\
import logging
class Service:
    def __init__(this):
        this.log = logging.getLogger()
    def run(self):
        self.log.info("no")
"""
    result = analyze(source + textwrap.indent(method, "    ") + "\n")
    assert result.counts.tag("logging") == (3 if "getLogger" in method else 2)


@pytest.mark.parametrize("decorator", ["staticmethod", "classmethod", "ordinary"])
def test_decorated_methods_cannot_consume_shared_logger_fields(decorator: str) -> None:
    result = analyze(f"""
        import logging
        class Service:
            def __init__(this):
                this.log = logging.getLogger()
            @{decorator}
            def run(self, /):
                self.log.info("no")
    """)
    assert result.counts.tag("logging") == 2


def test_rebound_and_unrelated_receivers_cannot_consume_shared_logger_fields() -> None:
    result = analyze("""
        import logging
        class Service:
            def __init__(this):
                this.log = logging.getLogger()
            def run(self, /):
                self = ordinary
                self.log.info("no")
            def other(self, obj):
                obj.log.info("no")
                alias = self
                alias.log.info("no")
    """)
    assert result.counts.tag("logging") == 2


@pytest.mark.parametrize(
    "expression",
    [
        'values = [logging.info("no") for _ in ()]',
        'values = {item: logging.info("no") for item in ()}',
        'values = (item for item in () if logging.info("no"))',
        'values = [item for _ in () for item in logging.getLogger("no").handlers]',
        'handler = lambda: logging.info("no")',
        'def method(self, x=lambda: logging.info("no")): pass',
        'values = [lambda: logging.info("no") for _ in ()]',
    ],
)
def test_class_local_imports_do_not_bind_lambda_or_comprehension_bodies(expression: str) -> None:
    result = analyze("class C:\n    import logging\n    " + expression + "\n")
    assert result.counts.tag("logging") == 1


@pytest.mark.parametrize(
    "expression",
    [
        'values = [item for item in logging.getLogger("yes").handlers]',
        'handler = lambda x=logging.getLogger("yes"): x',
    ],
)
def test_class_local_imports_still_bind_class_evaluated_parts(expression: str) -> None:
    result = analyze("class C:\n    import logging\n    " + expression + "\n")
    assert result.counts.tag("logging") == 2


def test_module_imports_still_bind_lambda_and_comprehension_bodies_in_class() -> None:
    result = analyze("""
        import logging
        class C:
            values = [logging.info("yes") for _ in ()]
            handler = lambda: logging.info("yes")
    """)
    assert result.counts.tag("logging") == 3


@pytest.mark.parametrize("owner", ["assignment", "function", "method", "class_base"])
def test_nested_default_expressions_have_linear_resolver_visits(
    monkeypatch: pytest.MonkeyPatch, owner: str
) -> None:
    original = _ScopedImports._expression
    visits = 0
    expressions: Counter[int] = Counter()

    def counted(
        self: _ScopedImports, node: ast.AST, bindings: ImportMap, enclosing: ImportMap | None = None
    ) -> None:
        nonlocal visits
        visits += 1
        if isinstance(node, ast.expr):
            expressions[id(node)] += 1
        original(self, node, bindings, enclosing)

    monkeypatch.setattr(_ScopedImports, "_expression", counted)
    totals = []
    for depth in (20, 40, 80, 160):
        expression = 'logging.info("default")'
        for level in range(depth):
            expression = f'(lambda x{level}={expression}: logging.info("body"))'
        if owner == "function":
            body = f'def f(logging, x={expression}):\n    logging.info("no")\n'
        elif owner == "method":
            body = f"class C:\n    def f(self, logging, *, x={expression}): pass\n"
        elif owner == "class_base":
            body = f"class C({expression}): pass\n"
        else:
            body = f"value = {expression}\n"
        visits = 0
        expressions.clear()
        result = analyze("import logging\n" + body + 'logging.info("outer")\n')
        # Import, one header/assignment with real calls, and the final outer call.
        assert result.counts.tag("logging") == 3
        totals.append(visits)
        assert max(expressions.values()) == 1
    # A fixed number of resolver visits per syntax node, not per containing header.
    assert all(
        larger <= 2 * smaller + 20 for smaller, larger in zip(totals, totals[1:], strict=False)
    )


@pytest.mark.parametrize(
    "expression,expected",
    [
        ('lambda logging=(lambda logging: logging.info("no")): logging.info("no")', 2),
        ('lambda logging=(lambda x=logging.info("yes"): x): logging.info("no")', 3),
        ("lambda x=(lambda y=(logging := object()): y): x", 0),
    ],
)
def test_nested_default_reports_keep_lexical_and_walrus_boundaries(
    expression: str, expected: int
) -> None:
    result = analyze(
        f'import logging\ndef f(x=({expression})):\n    logging.info("body")\n'
        'logging.info("outer")\n'
    )
    # Expected counts exclude the import, which always tags its own unit.
    assert result.counts.tag("logging") == expected + 1
