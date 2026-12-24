"""api.yaml と FastAPI が生成する OpenAPI 定義の静的な差分を検証する.

schemathesis の契約テストはレスポンスの準拠を確認するが、operationId や
レスポンス定義などの公開契約の記述そのものは比較しないため、ここで補う。
"""

from pathlib import Path
from typing import Any

import pytest
import yaml

from loadtest_api.main import app

API_YAML_PATH = Path(__file__).resolve().parent.parent / "api.yaml"
PARAMETER_SCHEMA_KEYS = ("type", "format", "minimum", "maximum", "minLength", "default")


def _spec_operations() -> list[tuple[str, str, dict[str, Any]]]:
    spec: dict[str, Any] = yaml.safe_load(API_YAML_PATH.read_text())
    return [
        (path, method, operation)
        for path, operations in spec["paths"].items()
        for method, operation in operations.items()
    ]


def _impl_operation(path: str, method: str) -> dict[str, Any]:
    return app.openapi()["paths"][path][method]


SPEC_OPERATIONS = _spec_operations()
OPERATION_IDS = [f"{method.upper()} {path}" for path, method, _ in SPEC_OPERATIONS]


def test_公開パス一覧がapi_yamlと一致する() -> None:
    spec_paths = {path for path, _, _ in SPEC_OPERATIONS}
    impl_paths = set(app.openapi()["paths"])
    assert impl_paths == spec_paths


@pytest.mark.parametrize(("path", "method", "spec_op"), SPEC_OPERATIONS, ids=OPERATION_IDS)
def test_operationIdとsummaryとtagsがapi_yamlと一致する(
    path: str, method: str, spec_op: dict[str, Any]
) -> None:
    impl_op = _impl_operation(path, method)
    assert impl_op["operationId"] == spec_op["operationId"]
    assert impl_op["summary"] == spec_op["summary"]
    assert impl_op["tags"] == spec_op["tags"]


@pytest.mark.parametrize(("path", "method", "spec_op"), SPEC_OPERATIONS, ids=OPERATION_IDS)
def test_レスポンスのステータスコード定義がapi_yamlと一致する(
    path: str, method: str, spec_op: dict[str, Any]
) -> None:
    impl_op = _impl_operation(path, method)
    assert sorted(impl_op["responses"]) == sorted(spec_op["responses"])


@pytest.mark.parametrize(("path", "method", "spec_op"), SPEC_OPERATIONS, ids=OPERATION_IDS)
def test_パラメータの型定義がapi_yamlと一致する(
    path: str, method: str, spec_op: dict[str, Any]
) -> None:
    impl_params = {p["name"]: p for p in _impl_operation(path, method).get("parameters", [])}
    spec_params = {p["name"]: p for p in spec_op.get("parameters", [])}
    assert impl_params.keys() == spec_params.keys()

    for name, spec_param in spec_params.items():
        impl_param = impl_params[name]
        assert impl_param["in"] == spec_param["in"]
        assert impl_param["required"] == spec_param["required"]
        for key in PARAMETER_SCHEMA_KEYS:
            assert impl_param["schema"].get(key) == spec_param["schema"].get(key), (name, key)
